"""Local single-car EVO planner. SI units internally. Positive yaw and steering turn towards -X."""
from __future__ import annotations
from dataclasses import dataclass, field, asdict
from collections import deque
from math import atan2, atan, tan, sin, cos, remainder, tau, sqrt, hypot, isfinite
import numpy as np
from scipy.ndimage import gaussian_filter1d, maximum_filter1d
from scipy.spatial import cKDTree

ROAD_MIN_KMH=45.
ROAD_DEFAULT_KMH=65.
ROAD_MAX_KMH=75.
ROAD_NOMINAL_PACE=.90


def clamp(x, low, high):
    return min(high, max(low, x))


def wrap(x):
    return remainder(x, tau)


@dataclass
class Profile:
    car: str
    base: float = 2.65                 # metres
    steer_angle: float = .427          # effective road-wheel radians per axis
    lateral: float = 6.5              # planning limits, m/s²
    braking: float = 5.15
    power: float = 3.2
    vmax: float = 182.0               # km/h
    redline: int = 0
    gears: int = 0
    ratios: dict = field(default_factory=dict)
    samples: int = 0
    observations: int = 0
    axis_limit: float = 1.
    low_speed_gain: float = 0.
    knee: float = 46.

    def gain(self, speed):
        if self.low_speed_gain:
            return self.low_speed_gain*max(.34,1/(1+(speed/self.knee)**2))
        return self.steer_angle

    def valid(self):
        return (1.3 < self.base < 4.5 and .18 <= self.steer_angle <= .9 and
                3 <= self.lateral <= 15 and 2 <= self.braking <= 14 and
                1 <= self.power <= 12 and 45 <= self.vmax <= 430 and
                0 <= self.redline <= 30000 and 0 <= self.gears <= 12 and .15 <= self.axis_limit <= 1 and
                0<=self.low_speed_gain<=1.45 and 25<=self.knee<=100 and
                all(1 < r < 800 for r in self.ratios.values()))


class Calibrator:
    """Estimate only from moving samples. No test inputs are sent to calibrate a car."""
    def __init__(self, profile):
        self.car = profile
        self.window = deque(maxlen=40)
        self.steer = deque(maxlen=240)
        self.ax = deque(maxlen=800)
        self.ay = deque(maxlen=1600)
        self.drive = deque(maxlen=800)
        self.next_fit = 0.

    def update(self, f, now):
        p = self.car
        if f.get('wheelbase') and 1.45 < f['wheelbase'] < 4.3:
            p.base = .94*p.base + .06*f['wheelbase']
        if 1000 < (f.get('max_rpm') or 0) <= 30000:
            p.redline = int(f['max_rpm'])
        if 1 <= (f.get('max_gear') or 0) <= 12:
            p.gears = int(f['max_gear'])
        gear, speed, rpm = f['gear'], f['speed'], f['rpm']
        if speed < 18 or gear < 1 or f.get('tyres_out',0) > 1 or f.get('pit'):
            self.window.clear()
            return
        if self.window and now - self.window[-1][0] > .18:
            self.window.clear()
        self.window.append((now, f))
        while len(self.window)>2 and now-self.window[1][0] >= .18:
            self.window.popleft()
        then, prev = self.window[0]
        dt = now-then
        if dt < .14 or dt > .35 or prev['gear'] != gear:
            return
        v = (speed+prev['speed'])/7.2
        ax = (speed-prev['speed'])/(3.6*dt)
        k = wrap(f['yaw']-prev['yaw'])/(v*dt)
        ay = abs(v*v*k)
        if ay > 26 or abs(ax)>25 or (f.get('slip') or 0) > .28:
            return
        r = rpm/speed
        if 5 < r < 680 and rpm>1250 and abs(prev['rpm']/prev['speed']-r) < r*.055:
            g = str(gear)
            p.ratios[g] = p.ratios.get(g,r)*.95 + .05*r
        st = .5*(prev['steer']+f['steer'])
        if .036 < abs(st) < .72 and abs(st-prev['steer']) < .018 and 6 < v < 33 and ay < 9:
            estimate = atan(p.base*k)/st * (1+(v/p.knee)**2)
            if .18 < estimate < 1.3 and abs(st)<p.axis_limit*.90:
                self.steer.append(estimate)
        if f['brake']>.52 and prev['brake']>.48 and ax < -3:
            self.ax.append(-ax)
        if f['gas']>.80 and prev['gas']>.75 and ax > 1 and v < 43:
            self.drive.append(ax)
        self.ay.append(ay)
        p.observations += 1
        if now < self.next_fit:
            return
        self.next_fit = now+1
        if len(self.steer)>=20:
            base=p.low_speed_gain or p.steer_angle
            obs=clamp(float(np.median(self.steer)),base*.82,base*1.18)
            p.low_speed_gain = clamp(.93*base+.07*obs,.24,1.3)
            p.samples += len(self.steer)
            self.steer.clear()
        # A slow lap never raises the grip estimate. Do not learn higher limits in rain.
        if f.get('wiper') or f.get('rain'):
            return
        for seq, key, bound, frac, quant in [(self.ax,'braking',10,.74,75),
                (self.ay,'lateral',10.6,.70,93), (self.drive,'power',9,.85,80)]:
            if len(seq)>=75:
                old = getattr(p,key)
                value = clamp(float(np.percentile(seq,quant))*frac, old, bound)
                setattr(p,key,.95*old+.05*value)
                if seq is not self.ay or len(seq)>800:
                    seq.clear()
        p.vmax = min(345,max(p.vmax,speed*.98))


@dataclass
class Pose:
    s: float
    error: float
    dist: float
    heading: float
    yaw_error: float
    index: int


class Path:
    """Uniform arc length coordinates, 3D localisation and heading-aware branch choice."""
    def __init__(self, xyz, closed=True, track='', layout='', pit=False, left=None, right=None, **extra):
        a = np.asarray(xyz, dtype=float)
        if a.ndim!=2 or a.shape[1]!=3 or len(a)<12 or not np.isfinite(a).all():
            raise ValueError('路线缺少连续三维坐标')
        self.track, self.layout, self.pit, self.closed = track, layout, bool(pit), bool(closed)
        self.road='eifel' in track.lower()
        include = np.r_[True,np.linalg.norm(np.diff(a,axis=0),axis=1)>.025]
        a=a[include]
        if closed:
            a=np.vstack([a,a[0]])
        steps=np.linalg.norm(np.diff(a,axis=0),axis=1)
        if len(a)<10 or steps.max()>38 or steps.sum()<35 or steps.sum()>250000:
            raise ValueError('路段太短、断裂或未闭合')
        cumulative=np.r_[0.,np.cumsum(steps)]
        self.length=float(cumulative[-1])
        self.n=int(np.ceil(self.length/1.65))+(not closed)
        s,self.ds=np.linspace(0.,self.length,self.n,endpoint=not closed,retstep=True)
        self.ds=float(self.ds)
        self.s=s
        self.mode=mode='wrap' if closed else 'nearest'
        pos=np.column_stack([np.interp(s,cumulative,col) for col in a.T])
        self.width=None
        if left is not None and right is not None:
            w=np.column_stack([left,right])[include]
            if closed:
                w=np.vstack([w,w[0]])
            w=np.column_stack([np.interp(s,cumulative,col) for col in w.T])
            if np.isfinite(w).all() and np.median(w.sum(axis=1))>3:
                # Translate the racing line away from nominal edges. The bounded,
                # smoothed offset leaves room for the simulated car on both sides.
                axis=pos[(np.arange(self.n)+1)%self.n]-pos[np.arange(self.n)-1]
                if not closed:
                    axis[0]=pos[1]-pos[0]
                    axis[-1]=pos[-1]-pos[-2]
                normal=np.column_stack([-axis[:,2],np.zeros(self.n),axis[:,0]])
                normal/=np.maximum(.01,np.linalg.norm(normal,axis=1,keepdims=True))
                a,b=w.T
                credible=(a+b>4)&(a+b<35)
                lo=np.where(credible,2.12-a,-6.)
                hi=np.where(credible,b-2.12,6.)
                bias=.05*(b-a)
                shift=np.clip(bias,lo,hi)
                for _ in range(6):
                    shift=np.clip(gaussian_filter1d(shift,5.5/self.ds,mode=mode),lo,hi)
                shift=gaussian_filter1d(shift,2.9/self.ds,mode=mode)
                delta=normal*shift[:,None]
                pos+=delta
                edges=np.column_stack([a+shift,b-shift])
                if closed:
                    pos=np.vstack([pos,pos[0]])
                    edges=np.vstack([edges,edges[0]])
                distances=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(pos,axis=0),axis=1))]
                self.length=float(distances[-1])
                self.s,self.ds=np.linspace(0.,self.length,self.n,endpoint=not closed,retstep=True)
                self.ds=float(self.ds)
                pos=np.column_stack([np.interp(self.s,distances,col) for col in pos.T])
                self.width=np.column_stack([np.interp(self.s,distances,col) for col in edges.T])
        self.xyz=gaussian_filter1d(pos,1.85/self.ds,axis=0,mode=mode)
        if not closed:
            self.xyz[[0,-1]]=pos[[0,-1]]
        def adjacent(arr,k):
            r=np.roll(arr,-k,axis=0)
            if not closed:
                if k>0: r[-k:]=arr[-1]
                else: r[:-k]=arr[0]
            return r
        self.vec=adjacent(self.xyz,1)-self.xyz
        self.sq=np.einsum('ij,ij->i',self.vec,self.vec)
        if self.sq[:self.n if closed else -1].min() < .01:
            raise ValueError('路径局部折返或退化')
        self.tree=cKDTree(self.xyz)
        v=adjacent(self.xyz,2)-adjacent(self.xyz,-2)
        self.heading=np.arctan2(-v[:,0],v[:,2])
        self.grade=np.clip(v[:,1]/np.maximum(.1,np.linalg.norm(v,axis=1)),-.26,.26)
        def gradient(a):
            delta=adjacent(a,1)-adjacent(a,-1)
            return np.arctan2(np.sin(delta),np.cos(delta))/(2*self.ds)
        self.curve=gaussian_filter1d(gradient(self.heading),1.25/self.ds,mode=mode)
        self.crest=np.maximum(0,-gaussian_filter1d(gradient(self.grade),4/self.ds,mode=mode))
        self.curve_abs=maximum_filter1d(np.abs(self.curve),size=5,mode=mode)
        self._coords=self.xyz.tolist()
        self._dirs=self.vec.tolist()
        self._head=self.heading.tolist()
        self._sq=self.sq.tolist()
        self._normals=[(-cos(h),-sin(h)) for h in self._head]

    def ij(self,s):
        q=(s%self.length if self.closed else clamp(s,0,self.length))/self.ds
        i=min(int(q), self.n-1)
        return i,(i+1)%self.n if self.closed else min(i+1,self.n-1),q-i

    def at(self,s):
        i,j,t=self.ij(s)
        return self.xyz[i]+t*(self.xyz[j]-self.xyz[i])

    def distance(self,s0,s1):
        return remainder(s1-s0,self.length) if self.closed else s1-s0

    def locate(self,x,y,z,yaw,hint=None):
        if hint is None:
            near = self.tree.query((x,y,z),k=min(12,self.n))[1]
            cand=set(int(i) for i in near)
            cand.update((i-1)%self.n for i in list(cand))
        else:
            mid=int(hint/self.ds)
            cand=range(mid-5,mid+10)
        best=1e30
        pose=None
        for i in cand:
            if self.closed:
                i%=self.n
            elif i<0 or i>=self.n-1:
                continue
            px,py,pz=self._coords[i]
            dx,dy,dz=self._dirs[i]
            rx,ry,rz=x-px,y-py,z-pz
            t=clamp((rx*dx+ry*dy+rz*dz)/self._sq[i],0,1)
            rx-=dx*t
            ry-=dy*t
            rz-=dz*t
            dsq=rx*rx+ry*ry+rz*rz
            h=self._head[i]
            angle=wrap(h-yaw)
            s=(i+t)*self.ds
            score=dsq+4*angle*angle
            if hint is not None:
                score+=.006*self.distance(hint,s)**2
            if score<best:
                a,b=self._normals[i]
                pose=Pose(s,rx*a+rz*b,sqrt(dsq),h,angle,i)
                best=score
        if pose is None or (pose.dist>7 and hint is not None):
            return self.locate(x,y,z,yaw)
        return pose

    def plan(self,p:Profile,pace=0.86,wet=False):
        """Backward reachable braking speeds, forward traction limit and vertical load."""
        if not p.valid() or not .45 <= pace <= 1.05:
            raise ValueError('车型参数或配速无效')
        grip=.68 if wet else 1.
        lat=p.lateral*grip*pace**2
        brake=p.braking*grip*pace
        if self.road and not self.pit:
            # A nominal dry-road run can use the entire cruise slider. Lower
            # pace and wet grip still reduce the available straight-line speed.
            ceiling=ROAD_MAX_KMH*min(1.,pace/ROAD_NOMINAL_PACE)*sqrt(grip)
            top=min(p.vmax*pace,ceiling)/3.6
        else:
            top=min(p.vmax,47 if self.pit else 430)*pace/3.6
        cap=np.minimum(top**2,lat/np.maximum(self.curve_abs+.55*self.crest,.00008))
        cap=np.minimum(cap,4.1/np.maximum(self.crest,.0001))
        cap=np.maximum(cap,3.1**2)
        if not self.closed:
            cap[-2:]=0.
        available=np.maximum(1.3,brake + 9.81*self.grade)
        # Extra longitudinal reserve for combined braking and turning.
        decel=2*self.ds*available*np.clip(1.-11*self.curve_abs,.65,1.)
        accel=2*self.ds*np.maximum(.8,p.power*pace*grip-9.81*self.grade)
        # A duplicated lap propagates the constraint at the seam in each direction.
        def limit(a,b):
            if self.closed:
                a,b=np.tile(a,2),np.tile(b,2)
            off=np.r_[0.,np.cumsum(b[:-1])]
            return (np.minimum.accumulate(a-off)+off)[-self.n:]
        u=limit(cap[::-1],np.roll(decel,1)[::-1])[::-1]
        u=limit(u,accel)
        if not self.closed:
            u[-2:]=0.
        return np.sqrt(np.maximum(0,u))



@dataclass
class Demand:
    steer: float
    gas: float
    brake: float
    clutch: float = 0.
    up: bool = False
    down: bool = False
    target: float = 0.                 # km/h
    look: float = 0.                   # m
    beta: float = 0.


class Driver:
    """One controller, same feedback loop for recorded segments and installed circuits."""
    def __init__(self,path,profile,pace=.86,wet=False):
        from traffic import Traffic
        self.traffic=Traffic(path)
        self.race=None
        self.cruise_limit=ROAD_DEFAULT_KMH
        self.path=path
        self.car=profile
        self.pace,self.wet=pace,wet
        self.v=path.plan(profile,pace,wet)
        self.last=None
        self.demand=None
        self.reset_launch()
        self.pose=None
        self.since_plan=None
        self.slip_factor=1.
        self.tight=[]
        if path.pit:
            # If the nominal hairpin is tighter than the steering geometry,
            # begin rotating earlier. Integrate heading over the entire bend.
            limit=tan(profile.gain(6.)*profile.axis_limit)/profile.base
            for sign in [-1,1]:
                k=path.curve*sign
                mask=np.r_[False,k>.015,False]
                for a,b in np.flatnonzero(np.diff(mask)).reshape(-1,2):
                    sweep=float(k[a:b].sum()*path.ds)
                    if k[a:b].max()<limit*1.025 or sweep<1.55:
                        continue
                    mid=float(np.average(path.s[a:b],weights=k[a:b]))
                    early=clamp((k[a:b].max()/limit-1.3)*3.6,-.72,1.45)
                    self.tight.append((mid-.5*sweep/limit-early,mid+.18*sweep/limit,sign))

    def reset_launch(self,armed=False):
        """Start a new takeover without carrying pedal or paddle timers over."""
        self.armed=armed
        self.shift=-10.
        self.down=False
        self.launch=None
        self.neutral_tries=0
        self.neutral_time=None
        self.neutral_pulse=False
        self.neutral_packet=None
        self.neutral_start=None

    def speed_at(self,s):
        i,j,t=self.path.ij(s)
        return float(self.v[i]+t*(self.v[j]-self.v[i]))

    def step(self,f,now,pose=None):
        path,p=self.path,self.car
        x,y,z,yaw=f['x'],f['y'],f['z'],f['yaw']
        speed=max(0.,f['speed']/3.6)
        dt=clamp(now-self.last,.001,.09) if self.last is not None else .025
        self.last=now
        if pose is None:
            hint=None if self.pose is None else self.pose.s+speed*dt
            pose=path.locate(x,y,z,yaw,hint)
        self.pose=pose
        s=pose.s
        self.race=r=self.traffic.plan(f,pose,now,self.speed_at(s),p.braking,self.wet) if f.get('traffic') else None
        if path.road and f.get('front_guard') is not None:
            from lookout import junction_guard
            front=junction_guard(path,pose,f['front_guard'],f['speed'])
            if r is not None:
                from dataclasses import replace
                front=replace(r,offset=0.,cap=min(r.cap,front.cap),brake=max(r.brake,front.brake),
                              mode=front.mode if front.cap<=r.cap or front.brake>r.brake else r.mode)
            self.race=r=front
        shift=r.offset if r else 0.
        k=path.curve_abs[pose.index]
        # Aim along the tangent in fast bends, shorten preview for hairpins.
        look=clamp(4.5+.415*speed,5.2,clamp(.46/max(.001,k),5.2,37))
        # EVO reports the body position. Pure pursuit from there cuts the
        # inside of a tight turn. Move the reference toward the rear axle,
        # retaining the same preview distance and tapering into straights.
        back=0.
        if getattr(path,'empty_only',False) and not shift:
            a,b,u=path.ij(s)
            bend=path.curve_abs[a]*(1.-u)+path.curve_abs[b]*u
            back=.42*p.base*clamp((bend-.02)/.05,0.,1.)
        i,j,t=path.ij(s+look-back)
        ax,_,az=path._coords[i]
        bx,_,bz=path._coords[j]
        dx,dz=ax+t*(bx-ax)-x,az+t*(bz-az)-z
        if back:
            dx-=back*sin(yaw)
            dz+=back*cos(yaw)
        if shift:
            nx,nz=path._normals[i]
            dx+=shift*nx
            dz+=shift*nz
        e=wrap(atan2(-dx,dz)-yaw)
        beta=0.
        if f.get('velocity') is not None and speed>6:
            vx,vy,vz=f['velocity']
            if .7*speed < hypot(vx,vz) < 1.3*speed:
                beta=clamp(wrap(atan2(-vx,vz)-yaw),-.55,.55)
        steer=atan(2*p.base*sin(e)/max(3,hypot(dx,dz)))/p.gain(speed)
        for start,end,sign in self.tight:
            if start<=s<=end:
                steer=sign*p.axis_limit
        if abs(beta)>.055:
            steer=steer*clamp(1.15-2.5*abs(beta),.30,1.) + beta*.88
        prev=self.demand
        last_steer=prev.steer if prev else f.get('steer',0.)
        step=dt*(1.52 if path.road and abs(pose.error)<.5 else clamp(4.8-.055*speed,1.5,4.6))
        steer=clamp(clamp(steer,last_steer-step,last_steer+step),-p.axis_limit,p.axis_limit)
        v0=self.speed_at(s)
        v1=self.speed_at(s+max(.5,.26*speed))
        target=min(v0,v1)
        # Ease back while converging on a path, preserve capacity to correct the line.
        target*=clamp(1.025-.053*abs(pose.error-shift)-.42*abs(pose.yaw_error),.56,1.)
        if f.get('pit') or f.get('limiter'):
            target=min(target,11.)
        if f.get('tyres_out',0)>=2:
            target=min(target,12.)
        if path.road:
            target=min(target,self.cruise_limit/3.6)
        if r:
            target=min(target,r.cap)
        err=target-speed
        dv=clamp((v1-v0)/.26,-p.braking,p.power)
        if path.road:
            # Use one capped speed envelope for feedback AND feed-forward.
            # Suppress short accelerations between two nearby low speed zones.
            cap=self.cruise_limit/3.6
            if r:
                cap=min(cap,r.cap)
            if not r or r.cap>speed:
                for seconds in (.72,1.15):
                    ahead=self.speed_at(s+max(.5,seconds*speed))
                    if path.length-s>22.:
                        target=min(target,ahead+1.15*seconds)
            err=target-speed
            dv=clamp((min(v1,cap)-min(v0,cap))/.26,-p.braking,1.20)
            if dv>0:
                dv*=clamp((cap-speed)/1.1,0.,1.)
        acc=1.65*err+min(dv,0.)*.55+max(0,dv)*.64
        load=.19+.00035*speed*speed+9.81*path.grade[pose.index]
        if path.road and load>0:
            load*=clamp(.74+err*.48,.18,1.)
        acc+=load
        if f.get('tc_active') or (f.get('slip') or 0)>.15 or abs(beta)>.08:
            self.slip_factor=max(.13,self.slip_factor-3.2*dt)
        else:
            self.slip_factor=min(1.,self.slip_factor+.65*dt)
        gasmax=self.slip_factor*(.68 if self.wet else 1.)
        pedal=clamp(acc/(max(2,.91*p.power) if acc>0 else max(6,p.braking*1.29)),-1.,gasmax)
        if abs(beta)>.18:
            pedal=clamp(pedal,-.2,.0)
        last_pedal=prev.gas-prev.brake if prev else f.get('gas',0)-f.get('brake',0)
        if path.road and err>-2.5:
            # Smooth speed corrections in touring mode, preserving emergency braking.
            pedal=clamp(pedal,last_pedal-1.55*dt,last_pedal+.73*dt)
            pedal=min(pedal,max(.26,1.98/max(p.power,2.)))
        pedal=clamp(pedal,last_pedal-7*dt,last_pedal+3*dt)
        gas,brake=max(pedal,0.),max(-pedal,0.)
        if r and r.brake>0:
            gas=0.
            brake=max(brake,r.brake)
        gear,rpm=f.get('gear',1),f.get('rpm',0)
        clutch=0.
        manual=not f.get('auto_gear',True)
        locked=(f.get('control_lock_time',0.)>.01 or f.get('in_box') or
                (r and (r.cap<.65 or r.brake>0.)) or target<.65 or
                (not path.closed and path.length-s<4.))
        packet=f.get('packet')
        # For N -> first the automatic shifter and one-speed drivetrains
        # may also need a paddle edge. A write is never proof of engagement.
        neutral_up=False
        pending=(self.neutral_start is not None and packet is not None and
                 packet==self.neutral_packet and gear>=1)
        if gear==0 or pending:
            self.launch=None
            if self.neutral_start is None:
                self.neutral_start=now
                self.neutral_packet=packet
            fresh=packet is None or packet!=self.neutral_packet
            if locked or speed>=1. or pending:
                self.neutral_pulse=False
                if not pending:
                    self.neutral_packet=packet
            elif self.neutral_pulse and now-self.neutral_time<.105:
                neutral_up=True
            elif fresh and (self.neutral_time is None or now-self.neutral_time>.7):
                if self.neutral_tries>=3:
                    if self.armed:
                        raise ValueError('三次请求后仍为空挡，请手动挂前进挡')
                else:
                    self.neutral_tries+=1
                    self.neutral_time=now
                    self.neutral_packet=packet
                    self.neutral_pulse=True
                    neutral_up=True
        elif self.neutral_start is not None:
            if self.neutral_tries:
                self.shift=now-.11  # paddle released, retain a shift cooldown
            self.neutral_start=self.neutral_time=self.neutral_packet=None
            self.neutral_pulse=False
            self.neutral_tries=0
        if manual and gear>=1 and not pending and p.gears!=1 and now-self.shift>.7:
            red=p.redline
            up=False
            down=False
            if gear>=1 and (not p.gears or gear<p.gears) and gas>.09:
                up=bool(f.get('rpm_limiter') or f.get('shift_up') or (red and rpm>.938*red))
            if gear>1 and not up:
                ratio=p.ratios.get(str(gear-1))
                safe=ratio and red and speed*3.6*ratio<.83*red
                down=bool((safe and (brake>.12 or rpm<.38*red)) or
                          (f.get('shift_down') and (not ratio or not red or safe)) or
                          (not ratio and red and rpm<.27*red and speed>1))
            if up or down:
                self.shift=now
                self.down=down
        shifting=manual and gear>=1 and not pending and now-self.shift<.105
        # A moving automatic gearbox briefly reports N between forward gears.
        # Keep the planned deceleration and leave clutch control with EVO.
        if (gear==0 and not manual and f.get('auto_clutch') and speed>2.2 and
                self.neutral_start is not None and now-self.neutral_start<=.36):
            gas,clutch=0.,0.
        elif gear<=0 or pending:
            gas,brake,clutch=0.,max(brake,.24,f.get('brake',0.)),1.
        elif gear==1 and speed<1.2 and locked:
            gas,brake,clutch=0.,max(brake,.3),1.
            self.launch=None
        elif gear==1 and speed<5 and not f.get('auto_clutch',True) and p.gears!=1:
            if self.launch is None and not shifting and gas>.01:
                self.launch=now
            clutch=1. if self.launch is None else clamp(.88-(now-self.launch)*.65,0.,.88)
            gas=min(gas,.34)
        else:
            self.launch=None
        if shifting and gear>0 and not f.get('auto_clutch',True):
            clutch=1.
            gas=0.
        if r and r.cap<.65 and speed<1.2:
            gas,brake,clutch=0.,max(brake,.45),1.
        if not path.closed and path.length-s<4.0:
            if path.road:
                stopping=max(.45,path.length-s-1.6)
                decel=speed**2/(2*stopping)-9.81*path.grade[pose.index]
                gas,brake,clutch=0.,max(brake,clamp(decel/max(6,p.braking*1.29),.16,1.)),1.
                target=0.
            else:
                gas,brake,clutch=0.,.85,1.
        if r and r.brake>0:
            brake=max(brake,r.brake)
        self.demand=Demand(float(steer),float(gas),float(brake),clutch,
                           neutral_up or (shifting and not self.down),shifting and self.down,
                           float(3.6*target),float(look),float(beta))
        return self.demand
