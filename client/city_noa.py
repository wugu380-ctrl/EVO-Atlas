"""Conservative operating limits for EVO solo Free Roam. No device or file I/O."""
from __future__ import annotations
from collections import deque
import math
import numpy as np

class Connector(ValueError):
    """A junction sample can never be used to initiate assistance."""

def road_sample(f):
    """Only a real, directed road sample can qualify. No snapped start poses."""
    import navigation
    g=navigation._graph()
    at=np.asarray((f['x'],f['y'],f['z']),float)
    lane,k,prefix=g.source(at,f['yaw'])
    if prefix is not None:
        raise Connector(lane)
    if not 0<=lane<g.n:
        raise ValueError('请手动通过路口并驶入同向车道')
    p=g.paths[lane]
    a=p[max(0,k-2)]
    b=p[min(k+2,len(p)-1)]
    delta=b-a
    norm=math.hypot(delta[0],delta[2])
    if norm<.1:
        raise ValueError('车道方向不明确')
    lateral=abs((at[0]-p[k,0])*delta[2]-(at[2]-p[k,2])*delta[0])/norm
    angle=abs(math.remainder(f['yaw']-math.atan2(-delta[0],delta[2]),math.tau))
    return lane,float(lateral),float(angle),abs(float(p[k,1]-at[1]))


def handover_zones(path):
    zones=getattr(path,'handover_zones',getattr(path,'junction_spans',None))
    return zones if zones is not None else tuple((a,a,name) for a,name in getattr(path,'junctions',()))


def junction_distance(path,s):
    return min((a-s for a,b,_ in handover_zones(path) if b+4.>=s),default=math.inf)


def empty_trip(path,car):
    """Validate a newly planned directed trip for offline Free Roam without traffic.

    The graph joins both ends to an actual sampled connector in 3-D. Every
    transition in this route must have that evidence. Preserve all turn caps.
    No endpoint shortcuts or flag changes on shortened or display-only lines.
    """
    if (not path or not getattr(path,'arrives',False) or getattr(path,'limited',False)
            or getattr(path,'turnout',False) or getattr(path,'display_only',False)
            or not getattr(path,'lanes',()) or not getattr(path,'destination',None)
            or path.closed or path.pit or not path.road or not car.valid()):
        raise ValueError('路线未完整匹配')
    links=getattr(path,'connections',())
    if tuple((i,j) for _,_,i,j in links)!=tuple(zip(path.lanes,path.lanes[1:])):
        raise ValueError('路口连接缺失')
    if (not np.isfinite(path.xyz).all() or not np.isfinite(path.grade).all()
            or not np.isfinite(path.heading).all() or not np.isfinite(path.curve_abs).all()
            or np.max(np.abs(path.grade))>.16 or np.max(np.abs(np.diff(np.unwrap(path.heading))))>.24):
        raise ValueError('路线坡度或方向变化过大')
    # At a hairpin use the car's low speed steering range. Stay well below
    # full lock and back-propagate the lower speed through Route.plan.
    tight=path.curve_abs>.095
    available=math.tan(.78*min(car.gain(0.),car.gain(6.))*car.axis_limit)/car.base
    if np.any(path.curve_abs>min(.14,available)):
        raise ValueError('转弯超出车型余量')
    last=0.
    caps=path.limits_kmh.copy()
    for a,b,src,dst in links:
        if not last<=a<b<=path.length+.05 or src==dst:
            raise ValueError('路口连接异常')
        last=b
        mask=(path.s>=a-6.) & (path.s<=b+5.)
        caps[mask]=np.minimum(caps[mask],55.)
    if any(not any(abs(a-c)<.1 and abs(b-d)<.1 for c,d,_,_ in links)
           for a,b,_ in handover_zones(path)):
        raise ValueError('路口无对应连接线')
    if tight.any():
        caps[np.convolve(tight.astype(int),np.ones(min(11,len(tight))),mode='same')>0]=14.
    path.limits_kmh=np.minimum(path.limits_kmh,caps)
    path.continuations=tuple(links)
    path.handover_zones=()
    path.empty_only=True
    return path


def empty_section(path,f,car):
    """Replan to a verified lane before an impassable turn on an empty road.

    The preview and the shortened geometry never become a driveable path.
    Build a separate, complete route, with its own directed joins and stop.
    """
    import navigation
    if (not getattr(path,'limited',False) or path.arrives or not path.destination
            or not getattr(path,'overview',None) or not path.lanes
            or getattr(path,'display_only',False) or getattr(path,'turnout',False)):
        return None
    start=tuple(f[k] for k in ('x','y','z','yaw'))
    pose=path.locate(*start)
    if pose.dist>2. or abs(pose.yaw_error)>.28:
        return None
    finish=path.length-10.
    for a,b,_ in reversed(sorted(handover_zones(path))):
        if a-12.<=finish<=b+12.:
            finish=a-12.
    if finish-pose.s<64.:
        return None
    stop=tuple(float(np.interp(finish,path.s,x)) for x in (path.xyz[:,0],path.xyz[:,2]))
    section=navigation.plan(*start,destination=stop)
    if (not section.destination or math.dist(stop,section.destination)>2. or
            section.lanes!=path.lanes[:len(section.lanes)] or abs(section.length-finish)>3. or
            any(b+8.>section.length for _,b,_,_ in getattr(section,'connections',()))):
        return None
    section=empty_trip(section,car)
    section.section_only=True
    section.overview=path.overview
    return section


def road_section(path,f,car):
    """Plan a distinct, complete drive to a point before the first manual crossing."""
    import navigation
    if getattr(path,'display_only',False):
        return None
    if not (getattr(path,'limited',False) and not path.arrives and path.destination is not None
            and not getattr(path,'turnout',False) and path.lanes):
        return None
    start=tuple(f[key] for key in ('x','y','z','yaw'))
    pose=path.locate(*start)
    if pose.dist>2 or abs(pose.yaw_error)>.28:
        return None
    gap=junction_distance(path,pose.s)
    if not 76<=gap<math.inf:
        return None
    finish=pose.s+gap-12.
    stop=tuple(float(np.interp(finish,path.s,x)) for x in (path.xyz[:,0],path.xyz[:,2]))
    section=navigation.plan(*start,destination=stop,profile=car)
    if (section.limited or not section.arrives or section.turnout or not section.lanes
            or handover_zones(section) or section.lanes!=path.lanes[:len(section.lanes)]
            or not section.destination or math.dist(stop,section.destination)>2.
            or abs(section.length-finish)>3.):
        return None
    section.section_only=True
    section.overview=getattr(path,'overview',None)
    return section


def route_check(path,pose,kmh,*,engaged=False):
    if not path or not pose or getattr(path,'turnout',False) or not getattr(path,'arrives',False) or getattr(path,'limited',False):
        return '路线尚未完整匹配'
    if not all(math.isfinite(n) for n in (pose.error,pose.dist,pose.yaw_error,pose.s,kmh)):
        return '路线定位无效'
    if abs(pose.error)>(1.48 if engaged else 1.15) or pose.dist>2.0 or abs(pose.yaw_error)>(.37 if engaged else .28):
        return '请沿同向车道回正'
    left=junction_distance(path,pose.s)
    if left<=(6. if engaged else 14.+(kmh/3.6)**2/5.6):
        return '接近路口，请手动通过并在驶出后重新确认'
    return ''


class RoadLock:
    """Require both fresh map matches and visual evidence from distinct images."""
    def __init__(self,locate=road_sample):
        self.locate=locate
        self.reset()

    def reset(self,reason='等待驶入有标线的公路'):
        self.lane=None
        self.reason=reason
        self.since=None
        self.last=None
        self.last_packet=None
        self.packet_at=None
        self.frames=0
        self.last_image=-math.inf
        self.painted=deque(maxlen=12)
        self.last_paint_xyz=None
        self.marked=False
        self.map_lock=False
        self.telemetry_lock=False
        # Keep the time window intact even above 30 presented frames/s.
        # A 12-frame buffer can never span 400 ms at a steady 30 Hz.
        self.map_images=deque(maxlen=256)
        self.aligned=False
        self.progress=0.

    @property
    def ready(self):
        return self.lane is not None and not self.reason and self.aligned and (self.marked or self.map_lock)

    def observe(self,f,now,sample,engaged=False,path=None,hint=None,*,empty_road=False):
        def fail(text):
            self.reset(text)
            return text
        if (not f or not f.get('live') or f.get('online') is not False or f.get('ai') is not False
                or f.get('status')!=2 or f.get('control_lock_time',0)>.01):
            return fail('当前场次不可用')
        if f.get('in_box') or f.get('pit'):
            return fail('已在停车区，请手动驶上有标线的公路')
        if f.get('gear',-1)<0 or f.get('wrong_way') or (f.get('tyres_out') or 0)>=2:
            return fail('倒挡、逆向或驶出道路，请手动驾驶')
        xyz=tuple(f.get(k) for k in ('x','y','z'))
        if not all(isinstance(t,(int,float)) and math.isfinite(t) for t in (*xyz,f.get('yaw'),f.get('speed'),now)):
            return fail('道路定位无效')
        packet=f.get('packet')
        if packet is None or (self.last is not None and not 0<now-self.last<=.28):
            return fail('遥测间隔异常，请重新对正车道')
        if self.last_packet is not None and (packet<self.last_packet or
                (packet==self.last_packet and now-self.packet_at>.20)):
            return fail('车辆遥测已中断')
        def crossing(target):
            if not engaged or hint is None or not path or self.lane is None:
                return None
            for a,b,src,dst in getattr(path,'continuations',()):
                if dst!=target or self.lane not in (src,dst) or not a-6<=hint<=b+5:
                    continue
                pose=path.locate(*xyz,f['yaw'],hint)
                if pose and a-1.5<=pose.s<=b+4 and pose.dist<=1.45 and abs(pose.yaw_error)<=.28:
                    return pose
            return None
        if getattr(path,'empty_only',False) and not empty_road:
            return fail('车流状态变化')
        def directed_join():
            # Near a fork the nearest sampled point can belong to either
            # connector. Use the approved path's progress, not a new target.
            if not (empty_road and engaged and getattr(path,'empty_only',False)
                    and hint is not None and self.lane is not None):
                return None
            for a,b,src,dst in path.continuations:
                if self.lane!=src or not a-4<=hint<=b+2:
                    continue
                at=path.locate(*xyz,f['yaw'],hint)
                if (a-1.5<=at.s<=b+1. and abs(at.error)<1.10 and at.dist<1.4
                        and abs(at.yaw_error)<.26 and abs(at.s-hint)<=5.):
                    return at
            return None
        try:
            lane,error,angle,height=self.locate(f)
        except Connector as link:
            pose=crossing(link.args[0]) or directed_join()
            if pose is None:
                return fail('请手动通过路口并驶入同向车道')
            lane,error,angle,height=self.lane,abs(pose.error),abs(pose.yaw_error),pose.dist
        except ValueError:
            pose=directed_join()
            if pose is None:
                return fail('尚未匹配公路，请手动驶入同向车道')
            lane,error,angle,height=self.lane,abs(pose.error),abs(pose.yaw_error),pose.dist
        except (LookupError,OSError):
            return fail('尚未匹配公路，请手动驶入同向车道')
        if not (0<=error<=(1.48 if engaged else 1.15) and 0<=angle<=(.37 if engaged else .28) and 0<=height<=1.45):
            return fail('请靠近同向车道中心并摆正车头')
        if self.lane!=lane:
            if engaged:
                if crossing(lane) is None:
                    return fail('原车道已改变，请手动确认下一路段')
            else:
                self.reset()
                self.since=now
            self.lane=lane
        self.last=now
        if self.last_packet!=packet:
            self.frames+=1
            self.last_packet=packet
            self.packet_at=now
        self.progress=min(1.,(now-self.since)/.7,self.frames/6.)
        self.aligned=self.progress>=1.
        self.telemetry_lock=False
        if (empty_road and sample is None and f.get('solo') is True and f.get('traffic') is False
                and f.get('active_cars')==1 and not f.get('opponents')):
            # Empty-road mode uses the real map and physics counters, never a
            # fabricated camera sample. Reset visual history on a source change.
            self.painted.clear()
            self.map_images.clear()
            self.last_paint_xyz=None
            self.marked=False
            self.last_image=-math.inf
            self.map_lock=self.telemetry_lock=bool(self.aligned and path
                and self.lane in getattr(path,'lanes',()) and getattr(path,'arrives',False)
                and not getattr(path,'limited',False) and not getattr(path,'turnout',False)
                and error<=(1.40 if engaged else 1.15)
                and angle<=(.34 if engaged else .22) and height<=1.25)
            self.reason='' if self.map_lock else ('等待车道定位' if not self.aligned else '车道与路线不符')
            return self.reason
        problem='请开启「前视感知」核对标线和车流' if sample is None else sample.issue(now)
        if problem or sample.at<self.last_image:
            self.map_images.clear()
            self.map_lock=False
            self.painted.clear()
            self.last_paint_xyz=None
            self.last_image=-math.inf
            self.marked=False
            self.reason=problem or '画面时间异常'
            return self.reason
        # WGC provides independent, time-stamped window frames even at a standstill.
        # Only use the mapped lane on an unambiguous, directed road away from a junction.
        mapped=(getattr(sample,'presented',False) and path and self.lane in getattr(path,'lanes',())
                and not getattr(path,'turnout',False) and not getattr(path,'limited',False)
                and getattr(path,'arrives',False) and error<=(1.15 if engaged else .85)
                and angle<=(.28 if engaged else .17) and height<=1.25)
        if not mapped:
            self.map_images.clear()
        if sample.at>self.last_image:
            if mapped:
                self.map_images.append(sample.at)
            self.last_image=sample.at
            if sample.paint:
                self.painted.append(sample.at)
                self.last_paint_xyz=xyz
        # A short gap tolerates dashed lines. A stationary old image never qualifies.
        window=1.2 if engaged else .85
        while self.painted and self.painted[0]<now-window:
            self.painted.popleft()
        self.marked=bool(self.painted and self.last_paint_xyz and math.dist(xyz,self.last_paint_xyz)<18. and
                         (engaged or (len(self.painted)>=3 and now-self.painted[-1]<=.40)))
        while self.map_images and self.map_images[0]<now-1.4:
            self.map_images.popleft()
        self.map_lock=bool(mapped and self.aligned and len(self.map_images)>=6
                           and self.map_images[-1]-self.map_images[0]>=.40 and now-self.map_images[-1]<=.30)
        if not self.aligned:
            self.reason='正在核对车道方向和位置'
        elif engaged and not self.marked and not self.map_lock:
            if not getattr(sample,'presented',False):
                self.reason='前视帧未确认'
            elif error>1.15 or angle>.28 or height>1.25:
                self.reason='偏离车道'
            elif now-sample.at>.30:
                self.reason='前视延迟'
            elif not mapped:
                self.reason='地图车道不符'
            else:
                self.reason='前视帧不足'
        elif not self.marked and not self.map_lock:
            self.reason='正在核对地图车道与标线，请沿同向车道行驶'
        else:
            self.reason=''
        return self.reason
