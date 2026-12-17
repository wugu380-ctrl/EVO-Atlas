"""Interactive virtual vehicle. No wheel, game or OS input.
A 20 Hz kinematic bicycle with bounded combined grip, pedal and steering lag.
Optional traffic is synthetic and receives no information from the game.
"""
from math import sin, cos, tan, sqrt
from collections import deque
from pilot import Driver,clamp
import runlog


class Trial:
    dt=.05

    def __init__(self,driver,fraction=0.,traffic=False,record=True):
        self.path=p=driver.path
        self.d=Driver(p,driver.car,driver.pace,driver.wet)
        self.d.cruise_limit=driver.cruise_limit
        self.s0=s=clamp(fraction,0,.999)*p.length
        if not p.closed and p.length-s<12:
            self.s0=s=0.
        self.x,self.y,self.z=map(float,p.at(s))
        self.yaw=p._head[p.ij(s)[0]]
        self.v=min(3. if p.road else 14.,self.d.speed_at(s))
        self.pedal=self.steer=self.t=self.distance=0.
        self.last=s
        self.frame=self.command=None
        self.finished=''
        self.cars=[]
        self.modes=set()
        self.overlaps=0
        self.closest=None
        self.cross=0.
        self.max_speed=0.
        self.history=deque(maxlen=36000) if record else None
        if traffic and not p.pit:
            ahead=[(30.,.65)] if p.road else [(48.,.74),(130.,.87),(-60.,.97)]
            for gap,scale in ahead:
                if p.closed or 0<s+gap<p.length-30:
                    self.cars.append([s+gap,scale,min(self.v,self.d.speed_at(s+gap)*scale)])

    def _actors(self):
        p=self.path
        actors=[]
        prev=tuple(tuple(car) for car in self.cars)
        for i,car in enumerate(self.cars):
            s,pace,old=car
            if not p.closed and s>p.length-18:
                continue
            x,y,z=p.at(s)
            h=p._head[p.ij(s)[0]]
            v=max(2.,self.d.speed_at(s)*pace)
            if p.road:
                v=min(v,30/3.6)
            else:
                # Scripted opponents follow the next car instead of driving
                # through a slower car from behind on the reference line.
                ahead=[(p.distance(s,a),b) for a,_,b in prev]
                if not self.d.pose or abs(self.d.pose.error)<2.45:
                    ahead.append((p.distance(s,self.last),self.v))
                gap,leader=min(((gap,u) for gap,u in ahead if gap>0),default=(1e6,0.))
                safe=max(0.,leader+.8*(gap-8.-.8*old))
                v=clamp(min(v,safe),max(0.,old-10.*self.dt),old+4.*self.dt)
                car[2]=v
            actors.append(dict(id=i+1,x=float(x),y=float(y),z=float(z),yaw=h,
                               velocity=(-v*sin(h),0.,v*cos(h)),age=0.,s=s))
            car[0]+=v*self.dt
        return actors

    def tick(self):
        if self.finished:
            return
        d,p,dt=self.d,self.path,self.dt
        model=d.car
        traffic=self._actors()
        f=self.frame=dict(x=self.x,y=self.y,z=self.z,yaw=self.yaw,speed=self.v*3.6,gear=2,
                   auto_gear=True,gas=max(0.,self.pedal),brake=max(0.,-self.pedal),steer=self.steer,
                   packet=round(self.t/dt),pit=p.pit,traffic=bool(traffic),opponents=traffic,
                   active_cars=1+len(traffic),online=False)
        cmd=self.command=d.step(f,self.t)
        pose=d.pose
        self.y=p._coords[pose.index][1]
        self.distance+=p.distance(self.last,pose.s)
        self.last=pose.s
        if d.race:
            self.modes.add(d.race.mode)
        for car in traffic:
            gap=abs(p.distance(pose.s,car['s']))-4.7
            if abs(pose.error)<2.:
                self.closest=gap if self.closest is None else min(self.closest,gap)
                if gap<0:
                    self.overlaps+=1
        self.max_speed=max(self.max_speed,self.v*3.6)
        self.cross=max(self.cross,abs(pose.error-(d.race.offset if d.race else 0.)))
        if self.history is not None:
            self.history.append(runlog.row(f,d,pose,cmd,self.t))
        if pose.dist>(2.5 if p.road else 6.5) or abs(pose.yaw_error)>.85:
            self.finished='模拟偏离路线'
        elif self.overlaps:
            self.finished='模拟车身间距不足'
        elif p.closed and self.distance>=p.length:
            self.finished='模拟完成一圈'
        elif not p.closed and p.length-pose.s<5. and self.v<.2:
            self.finished='模拟到达终点'
        elif self.t>max(120.,p.length/1.65):
            self.finished='模拟超时'
        if self.finished:
            return
        self.steer+=(cmd.steer-self.steer)*min(1,dt/.08)
        self.pedal+=(cmd.gas-cmd.brake-self.pedal)*min(1,dt/.105)
        a=max(0,self.pedal)*model.power*1.18+min(0,self.pedal)*max(8.,model.braking*1.5)
        grip=max(8.8,model.lateral*1.15)*(.7 if d.wet else 1.)
        limit=sqrt(max(.15,1-(a/(grip*1.3))**2))*grip/max(2.,self.v**2)
        k=clamp(tan(self.steer*model.gain(self.v))/model.base,-limit,limit)
        turn=k*self.v*dt
        self.x-=self.v*dt*sin(self.yaw+.5*turn)
        self.z+=self.v*dt*cos(self.yaw+.5*turn)
        self.yaw+=turn
        self.v=clamp(self.v+dt*(a-.20-.00033*self.v**2-9.81*p.grade[pose.index]),0,115)
        self.t+=dt

    def save(self,file):
        if not self.history:
            raise ValueError('没有可复盘的模拟帧')
        file.parent.mkdir(parents=True,exist_ok=True)
        tmp=file.with_suffix('.tmp')
        with tmp.open('w',encoding='utf-8',newline='') as stream:
            stream.write(runlog.HEADER)
            stream.writelines(self.history)
        tmp.replace(file)
        return file
