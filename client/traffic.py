"""Single-player EVO AI traffic planner. No input device access.

All coordinates use the active Path's 3D arc length and its right-positive
normal, including across the timing line. Opponent slots must be identified
upstream. No passing on a route with unknown edges or an uncertain identity.
"""
from copy import copy
from dataclasses import dataclass
import math


def _clip(x, a, b):
    return max(a, min(x, b))


LENGTH = 5.45       # combined half-lengths, plus a small reserve
SIDE = 2.55         # conservative centre-to-centre spacing in metres
EDGE = 1.65         # car centre to nominal pavement edge


def preflight(f, pose, now, driver):
    """Recheck this road frame without advancing the live driver's traffic history."""
    if not f.get('traffic'):
        return ''
    if driver is None or pose is None or f.get('front_guard') is None:
        return '车道或前视数据未就绪，请稍候'
    try:
        speed = f['speed']
        if not math.isfinite(now) or not math.isfinite(speed) or speed < 0:
            return '车速或时间异常，请重新定位'
        if any(not 0 <= car['age'] <= .25 for car in f['opponents']):
            return '周边车辆定位已过期，请稍候'
        # Share the immutable route and its spatial index. The only mutable
        # histories contain scalar station hints and immutable motion tuples.
        preview = copy(driver.traffic)
        preview.hints = preview.hints.copy()
        preview.motion = preview.motion.copy()
        traffic = preview.plan(f, pose, now, driver.speed_at(pose.s),
                               driver.car.braking, driver.wet)
        front = f['front_guard']
        if not all(math.isfinite(p.cap) and p.cap >= 0 and 0 <= p.brake <= 1
                   for p in (front, traffic)):
            return '前视或周车数据异常，请手动驾驶'
        cap = min(front.cap, traffic.cap) * 3.6
        if max(front.brake, traffic.brake) >= .85:
            return '前方需要紧急制动，请手动驾驶'
        if cap < 3.:
            return '前方需要停车等待，请手动驾驶'
        if speed > cap + 2.:
            return f'前方车距受限，请先减速到 {cap:.0f} km/h 以内'
    except (KeyError, TypeError, ValueError, OverflowError, IndexError, AttributeError):
        return '周边车辆定位不完整，请手动驾驶'
    return ''


@dataclass(frozen=True)
class Plan:
    offset: float    # metres relative to the reference, positive right
    cap: float       # m/s, may only lower the base driver's target
    brake: float     # immediate minimum pedal fraction
    mode: str
    gap: float | None
    count: int
    reason: str = ""                  # short explanation for a HUD or replay
    ttc: float | None = None          # seconds, bumper gap / closing speed
    rear_gap: float | None = None     # m, approaching rear car only


@dataclass(frozen=True)
class _Car:
    uid: int
    s: float         # signed centre gap
    d: float
    v: float | None  # forward speed, m/s
    vd: float
    age: float
    acc: float = 0.

    def at(self, t):
        # Do not extrapolate a single lateral velocity indefinitely.
        return self.d + _clip(self.vd * min(1.15, t), -4.5, 4.5)

    def crosses(self, lo, hi, time=1.1):
        a, b = self.d, self.at(time)
        return min(a,b) < hi+SIDE and max(a,b) > lo-SIDE

    def transverse(self):
        return self.v is not None and abs(self.vd)>4. and abs(self.v)<.45*abs(self.vd)

    def window(self, v, back, front, duration):
        """Exact time interval of longitudinal overlap at constant speed.

        Short encounters at high relative speed can fall entirely between
        discrete samples. Unknown velocities cannot prove a gap is clear.
        """
        rel = self.v - v if self.v is not None else 0.
        if abs(rel) < .01:
            return (0., duration) if -back <= self.s <= front else None
        a, b = (-back-self.s)/rel, (front-self.s)/rel
        start, end = max(0., min(a,b)), min(duration,max(a,b))
        return (start,end) if start <= end else None


class Traffic:
    """Compute a speed bound, a brake override and a rate-limited passing line."""
    def __init__(self, path):
        self.path = path
        self.time = None
        self.offset = 0.
        self.passing = None
        self.side = 0
        self.until = 0.
        self.hints = {}
        self.motion = {}
        self.recover = -math.inf

    def _acceleration(self, uid, speed, stamp, current):
        """Estimate a sustained slowdown without differentiating held samples."""
        if speed is None:
            return 0.
        prev = self.motion.get(uid)
        accel = 0.
        if prev:
            before, v0, a0 = prev
            dt = stamp-before
            if 0 <= dt < .035:
                current[uid] = prev
                return a0
            # A velocity discontinuity after re-identification is not braking.
            if .035 <= dt <= .24 and abs(speed-v0) < 15*dt+.25:
                rate = _clip((speed-v0)/dt,-12.,10.)
                accel = a0 + (rate-a0)*dt/(.15+dt)
        current[uid] = stamp, speed, accel
        return accel

    def _project(self, f, pose, ego):
        path = self.path
        observed = f.get('opponents')
        if not observed or f.get('online') or not f.get('traffic'):
            raise ValueError('缺少本地 AI 对手的可靠车位')
        if f.get('active_cars', len(observed)+1) != len(observed)+1:
            raise ValueError('AI 车位不完整')
        result, hints, ids, motion = [], {}, set(), {}
        for o in observed:
            uid = o['id']
            if uid is None or uid in ids:
                raise ValueError('AI 车辆标识重复或缺失')
            ids.add(uid)
            pos = o['x'], o['y'], o['z']
            age = o.get('age', 0.)
            if not all(map(math.isfinite,pos)) or not 0 <= age <= .32:
                raise ValueError('AI 车位未更新')
            radius = max(210., 55.+ego*ego/5.)
            if math.dist(pos,(f['x'],f['y'],f['z'])) > radius:
                continue
            hint = self.hints.get(uid)
            if hint is None:
                _,i = path.tree.query(pos)
                hint = path.s[i]
            reference = path._head[path.ij(hint)[0]]
            yaw = o.get('yaw')
            if yaw is None:
                yaw = reference
            elif not math.isfinite(yaw):
                raise ValueError('AI 车头方向异常')
            # An oncoming car follows the same road tangent in reverse. A
            # nearly pi-radian heading penalty biases its nearest station
            # towards a bend and can make it look as if it is cutting in.
            # Reverse the lookup direction only, never the measured velocity.
            lookup = yaw+math.pi if path.road and math.cos(yaw-reference)<0. else yaw
            other = path.locate(*pos,lookup,hint)
            hints[uid] = other.s
            # Ignore other levels at a bridge and unrelated track sections.
            if abs(path._coords[other.index][1]-pos[1]) > 3.3 or other.dist > 17:
                continue
            ds = path.distance(pose.s,other.s)
            if ds < -155 or ds > radius:
                continue
            heading = other.heading
            if path.road:
                # Interpolate through each sample and the +/-pi seam. At a
                # tight junction a whole sample's heading error is enough to
                # create a fictitious lateral velocity for an adjacent car.
                i,j,t = path.ij(other.s)
                heading = path._head[i]+t*math.remainder(path._head[j]-path._head[i],math.tau)
            vel = o.get('velocity')
            speed, lateral = None, 0.
            if vel is not None:
                vx,vy,vz = vel
                if not all(map(math.isfinite,vel)) or math.hypot(*vel)>170:
                    raise ValueError('AI 车速数据异常')
                nx,nz = (-math.cos(heading),-math.sin(heading)) if path.road else path._normals[other.index]
                speed, lateral = vx*nz-vz*nx, vx*nx+vz*nz
                if path.road:
                    # Path progress is distance along a 3D curve. Project
                    # velocity onto its inclined tangent, including climb.
                    slope = float(path.grade[other.index])
                    speed = speed*math.sqrt(max(0.,1.-slope*slope)) + vy*slope
            elif o.get('speed') is not None and 0 <= o['speed'] < 600:
                speed = o['speed']/3.6
                if o.get('yaw') is not None:
                    lateral = speed*math.sin(yaw-heading)
                    speed *= math.cos(yaw-heading)
            acc = self._acceleration(uid, speed, self.time-age, motion)
            result.append(_Car(uid,float(ds),float(other.error),speed,lateral,age,acc))
        self.hints,self.motion = hints,motion
        return result

    def _available_decel(self, pose, speed, braking, wet):
        """Use the current and upcoming downhill grade over a stopping distance."""
        base = _clip(braking*(.66 if wet else .9),2.,9.)
        if not self.path.road:
            return base
        p = self.path
        span = min(105., max(8., speed*1.2 + speed*speed/(2.*base)))
        local = float(p.grade[pose.index])
        ahead = [float(p.grade[p.ij(pose.s + span*t)[0]]) for t in (.2,.4,.6,.8,1.)]
        # Do not count on extra deceleration uphill. A crest can conceal
        # a descent within the distance needed to stop on the current grade.
        downhill = min(0., sum(ahead)/5., .75*local+.25*ahead[0])
        return max(1.35,base+9.81*downhill)

    @staticmethod
    def _lane_conflict(c, lo, hi, ego):
        """Return (conflict, transverse crossing) in the current road lane."""
        if c.v is None:
            return c.crosses(lo,hi),False
        if c.transverse():
            # Cross traffic may traverse more than the normal 4.5 m lateral
            # prediction limit. Intersect its lane occupancy with our arrival.
            # The crossing vehicle presents its length across our lane.
            span = .5*(LENGTH+SIDE)
            entry,exit = sorted(((lo-span-c.d)/c.vd,(hi+span-c.d)/c.vd))
            if exit < 0. or entry > 2.2:
                return False,True
            closing = ego-c.v
            if closing > .5:
                earliest = max(0.,(c.s-LENGTH)/closing)
                latest = (c.s+LENGTH)/closing
                return exit+.55+c.age >= earliest and entry < latest+.35+c.age,True
            return c.s < LENGTH+3. and entry < 1.2,True
        if c.v < -1.:
            # End the projection at the encounter. A neighbour drifting
            # slightly on a bend may enter our line after it has passed.
            encounter = (c.s+LENGTH)/max(1.,ego-c.v)
            return c.crosses(lo,hi,min(1.1,encounter+c.age)),False
        return c.crosses(lo,hi),False

    def _clearance(self, pose, v):
        """Intersect the usable road envelope over the proposed passing distance."""
        p = self.path
        tangent = 0.
        horizon = max(48., 3.6*v)
        if p.width is None or p.road or p.pit or (not p.closed and p.length-pose.s < horizon+12.):
            return None
        lo,hi = -5.6,5.6
        for dist in range(0,int(horizon)+4,4):
            i = p.ij(pose.s+dist)[0]
            left,right = p.width[i]
            if not 4. < left+right < 34.:
                return None
            lo,hi = max(lo,EDGE-left),min(hi,right-EDGE)
            tangent = max(tangent,p.curve_abs[i])
            if tangent > .009 or tangent*v*v > 3.3 or lo >= hi:
                return None
        return float(lo),float(hi)

    @staticmethod
    def _free(cars, lead, v, d, target):
        # Check the swept approach, the overtaking lane and rear closing cars.
        for car in cars:
            if car.uid == lead.uid:
                continue
            if car.v is None:
                if abs(car.s) < 45.+v:
                    return False
                continue
            rel = car.v-v
            overlap = car.window(v, 8.+max(0.,rel)*(.40+car.age),
                                 9.+max(0.,-rel)*(.60+car.age), 4.2 if car.v < -1. else 3.2)
            if overlap:
                start,end = overlap
                # Conservative intersection of the two swept lateral intervals.
                begin = d+(target-d)*min(1.,start/1.5)
                lo,hi = sorted((begin,target))
                a,b = sorted((car.at(start),car.at(end)))
                if a < hi+SIDE+.35 and b > lo-SIDE-.35:
                    return False
            if 0 < car.s < lead.s+10 and abs(car.d-target)<SIDE+.35:
                return False
        return True

    @staticmethod
    def _rear(cars,v,d,target):
        """Rear approach is a merge constraint, never a reason to slam the brakes."""
        rear = None
        hold = False
        horizon = _clip(abs(target-d)/_clip(.12*v,.65,2.35)+1.05,1.3,3.6)
        for c in cars:
            if c.s >= 0 or c.v is None or c.v-v < 1.2:
                continue
            if c.window(v, LENGTH+1., LENGTH, 3.6+c.age) is None:
                continue
            if abs(c.d-d) > 6. or c.v < 0:
                continue
            gap = max(0.,-c.s-LENGTH)
            rear = gap if rear is None else min(rear,gap)
            # If already in the same line, stay predictable. Do not move the
            # ego car out of the way based only on a following car's speed.
            if abs(c.d-d) < 1.2 or abs(c.d-target) >= abs(c.d-d):
                continue
            overlap = c.window(v, LENGTH+2., LENGTH+2., horizon+c.age)
            if overlap and c.crosses(min(d,target),max(d,target),overlap[1]):
                hold = True
        return rear,hold

    def _choose(self, cars, lead, pose, v, desired, bounds):
        if bounds is None or lead is None or lead.v is None:
            return None
        if (lead.v < -1 or desired < lead.v+2.3 or v < max(6.,lead.v+.65)
                or abs(lead.vd)>1.25 or lead.acc < -2.
                or abs(pose.yaw_error)>.22 or abs(pose.error)>4.9
                or lead.s < max(12.,LENGTH+2.15*max(0.,v-lead.v))
                or lead.s > max(13.+1.45*v,LENGTH+3.25*max(0.,v-lead.v))):
            return None
        options = []
        for side in (-1,1):
            target = lead.d + side*(SIDE+.62) + side*max(0.,side*lead.vd)
            if not bounds[0] <= target <= bounds[1]:
                continue
            if not self._free(cars,lead,v,pose.error,target):
                continue
            margin = min(target-bounds[0],bounds[1]-target)
            options.append((abs(target-pose.error)-.2*margin,side,target))
        return min(options) if options else None

    def plan(self, f, pose, now, desired, braking, wet=False):
        v,d = max(0.,f['speed']/3.6),pose.error
        if self.time is None or now-self.time>.45 or now<self.time:
            self.passing,self.side,self.until = None,0,0.
            self.hints = {}
            self.motion = {}
            self.recover = -math.inf
            self.offset = d
            self.time = now-.02
        dt = _clip(now-self.time,0.,.1)
        self.time = now
        cars = self._project(f,pose,v)
        count = len(f['opponents'])
        lead = min((c for c in cars if c.s>0 and c.crosses(d,d)),key=lambda c:c.s,default=None)
        cap,brake,mode = desired,0.,'道路畅通' if self.path.road else '赛道畅通'
        gap = ttc_min = None
        reason = ""
        bounds = self._clearance(pose,v) if cars else None
        caution = (wet or f.get('pit') or f.get('limiter') or f.get('tyres_out')
                   or f.get('yellow_flag') or f.get('flag') or f.get('global_flag'))
        oncoming = any(c.v is not None and c.v < -1. and c.s>0
                       and abs(c.d-d)<6 and c.window(v,0.,LENGTH,4.2) for c in cars)
        active = next((c for c in cars if c.uid==self.passing),None)
        if self.passing is not None:
            if active is None or active.s < -max(10.,6.+v*.34) or active.s>max(25.+2*v,18.+3.7*v):
                self.passing,self.side,self.until = None,0,now+.75
                active = None
            elif (bounds is None or caution or active.v is None or abs(active.vd)>1.5
                    or not self._free(cars,active,v,d,self.aim)) and active.s>8:
                self.passing,self.side,self.until = None,0,now+1.3
                active = None
        if active is None and now >= self.until and not caution and not oncoming:
            chosen = self._choose(cars,lead,pose,v,desired,bounds)
            if chosen:
                _,self.side,self.aim = chosen
                self.passing,active = lead.uid,lead
        target = 0.
        if active is not None:
            target = self.aim
            mode = '右侧超车' if self.side>0 else '左侧超车'
            if bounds:
                target = _clip(target,*bounds)
            if bounds is None:
                # Retain separation when already abreast at the next bend.
                cap = min(cap,.82*desired)
        rear,hold = self._rear(cars,v,d,target)
        if hold and active is None:
            target = d
            mode = '让后车先过'
            reason = '后车将进入回线区，保持当前横向位置'
        elif rear is not None and active is None:
            mode = '后车接近'
        if oncoming and active is None:
            mode = '对向会车'
            reason = '保持本车道，不借道超车'

        # A car alongside has priority over a return to the normal racing line.
        # The same check protects a launch from a staggered grid.
        low,high = -6.,6.
        path=self.path
        if path.road:
            # This route is one directed lane, not the whole paved width.
            low,high = -.28,.28
        if path.width is not None:
            for ahead in (0.,4.+.4*v):
                a,b=path.width[path.ij(pose.s+ahead)[0]]
                if 4.<a+b<34.:
                    low,high=max(low,EDGE-a),min(high,b-EDGE)
        for c in cars:
            # A transverse vehicle is handled by timing the crossing below.
            # Steering for its current side can turn toward a moving hazard
            # or cause a swerve even after it has cleared the intersection.
            if path.road and c.transverse():
                continue
            rel=(c.v-v) if c.v is not None else 0.
            projected = c.s+.85*rel
            if min(c.s,projected)>8. or max(c.s,projected)<-9.:
                continue
            # A same-lane queue is a longitudinal constraint. A following car
            # must never push this car out of its lane just by closing the gap.
            if abs(d-c.d)<1. or (path.road and abs(c.d)<SIDE):
                continue
            if c.v is not None and c.v < -1 and (c.s < -LENGTH or abs(c.d-d) > SIDE+.3):
                continue
            # A steering servo tends to overshoot a return request. Do not
            # target the exact boundary used for rear-end collision checks.
            reserve=SIDE+.24
            if c.d>d:
                high=min(high,min(c.d,c.at(.65))-reserve)
            else:
                low=max(low,max(c.d,c.at(.65))+reserve)
        if low>high and low-.22 <= d <= high+.22:
            target=d
            mode='并排行驶'
            reason='两侧均有车辆，保持横向位置'
        elif low>high:
            target=d
            cap=min(cap,.85*v)
            mode='双侧受阻'
        else:
            before = target
            target = _clip(target,low,high)
            if abs(target-before)>.05 and not hold and not oncoming:
                mode='并排行驶'
                reason='相邻车占据回线区'
            elif active is None and not hold and not oncoming and any(
                    abs(c.s)<LENGTH and 1.2 < abs(c.d-d) < 4.5 for c in cars):
                mode='并排行驶'
        step = dt*_clip(.12*v,.65,2.35)
        self.offset += _clip(target-self.offset,-step,step)
        # Allow braking to begin before the planned lateral movement actually
        # happens. Never accelerate through a lead vehicle during a lane change.
        lo,hi = min(d,self.offset),max(d,self.offset)
        decel = self._available_decel(pose,v,braking,wet)
        for c in cars:
            if c.s<=0:
                continue
            conflict,crossing = self._lane_conflict(c,lo,hi,v) if path.road else (c.crosses(lo,hi),False)
            if not conflict:
                continue
            # A parallel car already abreast is constrained by the lateral
            # corridor. A centimetre of projection jitter at the spacing
            # threshold must not be treated as a stopped vehicle ahead.
            if (c.v is not None and c.s<LENGTH and abs(c.d-d)>SIDE-.20 and abs(c.at(.55)-d)>SIDE-.20
                    and abs(c.v-v)<3. and not path.road):
                continue
            room = c.s-LENGTH
            gap = max(0.,room if gap is None else min(gap,room))
            if c.v is None:
                # Unknown motion during initial ID tracking is not zero speed.
                allowance=room-1.8-v*(.25+c.age)
                if path.road and v>2. and 2.*decel*allowance<v*v:
                    # Hold a braking reserve during the first few samples.
                    # Waiting for an estimate can use up the entire margin.
                    need=v*v/(2.*max(.1,allowance))
                    brake=max(brake,_clip(.55*need/decel,.35,1.))
                    cap=min(cap,max(0.,v-1.5))
                    mode='确认前车速度'
                    reason='坡度与当前间距不足以等待估速，提前制动'
                elif room < 3.+v*1.7:
                    cap=min(cap,max(0.,v-.8))
                    brake=max(brake,.45 if room<2.+v*.38 else .10)
                    mode='确认前车速度'
                continue
            speed=max(0.,c.v)
            closing=max(0.,v-c.v)
            headway=(1.08 if wet else .72)+c.age
            if path.road or path.pit:
                headway += .45
            usable=room-1.8-closing*c.age
            b=decel*headway
            predicted=max(0.,speed+.36*min(0.,c.acc+1.15))
            safe=max(0.,math.sqrt(max(0.,predicted**2+2.*decel*usable+b*b))-b)
            if safe<cap:
                cap=safe
                if active is None and mode in ('赛道畅通','道路畅通','后车接近','对向会车'):
                    if c.v < -1.:
                        mode='对向避让'
                        reason='对向车辆占用本车道'
                    elif abs(c.d-d)>SIDE and c.crosses(d,d):
                        mode='前车切入'
                        reason='预计前车将横穿本车走线'
                    elif c.acc < -2.:
                        mode='前车减速'
                        reason='依据前车持续减速度提前收油'
                    else:
                        mode='公路跟车' if path.road else '跟车'
                        reason='湿滑路面增加跟车间距' if wet else '根据车速和可用间距调整车速'
            if speed<.6 and (usable<.35 or (v<1.5 and room<3.45)):
                cap=0.
                brake=max(brake,.5)
                reason='前车静止，保留起步间距'
            if closing>.35:
                ttc=usable/closing
                time_to_contact=max(0.,room/closing-c.age)
                ttc_min=time_to_contact if ttc_min is None else min(ttc_min,time_to_contact)
                required=closing**2/(2.*max(.2,usable-.24*closing))
                if (ttc<.95 and closing>5.5) or required>decel*1.15:
                    brake=1.
                    cap=min(cap,speed)
                elif ttc<1.7 or required>.54*decel:
                    brake=max(brake,_clip(required/(1.25*decel),.22,.9))
            if path.road and brake>0 and mode=='道路畅通':
                mode='公路跟车'
                reason='按当前坡度和相对速度提前制动'
            if c.v < -1. and brake > 0:
                mode='对向避让'
                reason='对向车辆占用本车道'
            if brake>=.85:
                mode='紧急制动'
                reason='对向车辆占道' if c.v < -1. else '可用制动距离不足'
            elif cap==0.:
                mode='停车等待'
            if crossing and (brake>0 or safe<desired):
                mode='横向来车' if brake<.85 else '紧急制动'
                reason='横向车辆与本车预计同时占用交叉口'
        if gap is not None and (brake>=.85 or cap<v-3.8 or f.get('brake',0.)>.75):
            self.recover = now+.85
            self.until = max(self.until, now+1.35)
        elif now < self.recover:
            # Briefly ease back onto the throttle after a cut-in. Never raise
            # the limit or weaken a brake demand if the hazard is still present.
            limited = v+.35+1.2*(now-self.recover+.85)
            if limited < cap:
                cap=limited
                if not brake:
                    mode='平稳恢复'
                    reason='危险解除，逐步恢复给油'
        if not reason and active is not None:
            reason='直线前方有余量，侧方及后方未发现冲突'
        return Plan(float(self.offset),float(cap),float(brake),mode,gap,count,
                    reason,ttc_min,rear)
