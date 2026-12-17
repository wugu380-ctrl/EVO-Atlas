"""EVO Eifel directed lane navigation. Local data only, no game input.

The traffic cache does not indicate live road closures or the playable boundary.
map_lines(False) marks the neighbourhood of the towns named on EVO's map;
it is an approximate geographic overlay, never proof that a road is open.
"""
from __future__ import annotations
from functools import lru_cache
import heapq
import math
from collections import Counter
from dataclasses import dataclass

import numpy as np
from scipy.spatial import cKDTree
from scipy.sparse import csr_matrix
from scipy.sparse.csgraph import connected_components, breadth_first_order

import eifel
import trackdata
from pilot import Path,ROAD_MAX_KMH


def _length(points):
    return float(np.linalg.norm(np.diff(points,axis=0),axis=1).sum())


def _towns(a):
    return getattr(a, 'towns', ())


def _direction(a,b):
    # AC EVO positive yaw points toward -x.
    signed=math.atan2(float(a[0]*b[2]-a[2]*b[0]),float(a[0]*b[0]+a[2]*b[2]))
    delta=abs(math.degrees(signed))
    if delta<18:
        return '直行',36.
    if delta<39:
        return ('向右' if signed>0 else '向左'),30.
    if delta<75:
        return ('右转' if signed>0 else '左转'),24.
    return ('右转' if signed>0 else '左转'),18.


@dataclass(frozen=True,eq=False)
class RouteOverview:
    """Full map geometry only. Deliberately lacks Path's tracking and speed APIs."""
    xyz: np.ndarray
    s: np.ndarray
    length: float
    lanes: tuple
    destination: tuple | None
    junctions: tuple
    junction_spans: tuple
    handover_zones: tuple
    turnout: bool
    arrives=False
    limited=True
    display_only=True

    @classmethod
    def capture(cls,route):
        def readonly(values):
            return np.frombuffer(values.tobytes(),dtype=values.dtype).reshape(values.shape)
        return cls(readonly(route.xyz),readonly(route.s),route.length,route.lanes,
                   route.destination,tuple(route.junctions),tuple(route.junction_spans),
                   route.handover_zones,route.turnout)


class Route(Path):
    """A Path with turn information and a bounded junction speed envelope."""
    def __init__(self,points,events,lanes,destination,arrives,limited=False):
        super().__init__(points,closed=False,track='Eifel',layout='Freeroam')
        self.lanes=tuple(lanes)
        self.destination=destination
        self.arrives=bool(arrives)
        self.limited=bool(limited)
        self.overview=None
        self.extendable=not self.limited and destination is None
        self.junctions=[]
        self.junction_spans=[]
        self.limits_kmh=np.full(self.n,ROAD_MAX_KMH,dtype=float)
        for start,end,label,cap in events:
            if start>self.length:
                continue
            self.junctions.append((float(start),label))
            self.junction_spans.append((float(start),float(end),label))
            mask=(self.s>=start-8.) & (self.s<=end+5.)
            self.limits_kmh[mask]=np.minimum(self.limits_kmh[mask],cap)

    def plan(self,p,pace=.86,wet=False):
        v=super().plan(p,pace,wet)
        grip=.68 if wet else 1.
        # Path.plan already scales open road speeds. Keep the original pace
        # and grip reductions for the lower, junction-specific limits.
        limit=np.where(self.limits_kmh<ROAD_MAX_KMH,
                       self.limits_kmh*min(1.,pace)*math.sqrt(grip),ROAD_MAX_KMH)/3.6
        # Keep reserve for a changing turn radius inside a connector.
        lateral=np.sqrt(3.5*grip/np.maximum(.0001,self.curve_abs))
        cap=np.minimum(np.minimum(v,limit),lateral)**2
        # Leave a small buffer before the last usable road sample. A vanishing
        # lead vehicle must not trigger a sprint followed by a hard last stop.
        approach=2.*(1.35 if wet else 1.55)*np.maximum(0.,self.length-self.s-2.8)
        cap=np.minimum(cap,approach)
        decel=np.maximum(1.,min(3.5,p.braking*pace*grip)+9.81*self.grade)
        accel=np.maximum(.7,min(2.4,p.power*pace*grip)-9.81*self.grade)
        # Min-plus propagation of v² along arc length in both directions.
        def envelope(values,available):
            total=np.r_[0.,np.cumsum(2.*self.ds*available)]
            return np.minimum.accumulate(values-total)+total
        cap=envelope(cap[::-1],decel[:-1][::-1])[::-1]
        cap=envelope(cap,accel[:-1])
        cap[-2:]=0.
        return np.sqrt(np.maximum(0.,cap))


class _Graph:
    def __init__(self,net,towns=()):
        self.net=net
        self.towns=list(towns)
        self.n=net.nroads
        self.paths=net.paths[:self.n]
        self.offsets=np.cumsum([0]+[len(x) for x in self.paths])
        self.length=np.array([ds[-1] for ds in net.ds[:self.n]])
        self.tree=cKDTree(np.vstack(self.paths)[:,[0,2]])
        self.edges=[{} for _ in range(self.n)]
        self.links=0
        self.intersections=[]
        for i,choices in net.nav_adj.items():
            for score,j,c in choices:
                if i==j or np.linalg.norm(c[0]-self.paths[i][-1])>.05:
                    continue
                if np.linalg.norm(c[-1]-self.paths[j][0])>.05:
                    continue
                length=_length(c)
                if length<.5 or not np.isfinite(length):
                    continue
                if j not in self.edges[i] or self.edges[i][j][0]>length:
                    self.edges[i][j]=(length,c,score)
        for i,choices in enumerate(self.edges):
            for j,(_,c,_) in choices.items():
                self.intersections.append((i,j,c))
        self.links=len(self.intersections)
        self.incoming=np.bincount([j for _,j,_ in self.intersections],minlength=self.n)
        self.continuous={}
        # A cached junction can be the starting position when the car is
        # already turning. Resolve only an unambiguous onward lane.
        if self.links:
            self.join_offsets=np.cumsum([0]+[len(c) for _,_,c in self.intersections])
            self.join_tree=cKDTree(np.vstack([c for _,_,c in self.intersections]))
            self.join_tangents=np.vstack([eifel._tangents(c) for _,_,c in self.intersections])
        self.map=[]
        self.zone=[]
        labels=cKDTree([(x,z) for name,x,z in towns]) if towns else None
        for p in self.paths+[c for i,j,c in self.intersections]:
            # Keep the final samples at junctions when thinning map data.
            ix=np.unique(np.r_[np.arange(0,len(p),10),len(p)-1])
            line=p[ix][:,[0,2]].copy()
            line.setflags(write=False)
            self.map.append(line)
            if labels is not None and labels.query(line)[0].max()<2400.:
                self.zone.append(line)

    def unbranched(self,i,j):
        """Straight continuation with no other road in the swept map corridor."""
        if len(self.edges[i])!=1 or self.incoming[j]!=1:
            return False
        if (i,j) not in self.continuous:
            length,c,_=self.edges[i][j]
            def alone(tree,offsets,points,allowed):
                nearby=tree.query_ball_point(points,2.6,return_sorted=False)
                matches=np.searchsorted(offsets,[k for row in nearby for k in row],side='right')-1
                return all(allowed(k) for k in np.unique(matches))
            # Exclude merges, branching exits, nearby crossings and looping connectors.
            self.continuous[i,j]=bool(length<=32 and np.linalg.norm(c[-1]-c[0])>.975*length
                and alone(self.tree,self.offsets,c[:,[0,2]],lambda k:k==i or k==j)
                and alone(self.join_tree,self.join_offsets,c,lambda k:self.intersections[k][:2]==(i,j)))
        return self.continuous[i,j]

    def endpoint(self,point):
        xy=np.asarray(point,float)
        if xy.shape!=(2,) or not np.isfinite(xy).all():
            raise ValueError('请选择有效的地图位置')
        distance,key=self.tree.query(xy)
        if distance>100:
            raise ValueError('选点离可识别道路超过 100 米')
        lane=int(np.searchsorted(self.offsets,key,side='right'))-1
        k=int(key-self.offsets[lane])
        return lane,k,self.paths[lane][k]

    def targets(self,point):
        lane,k,position=self.endpoint(point)
        # The other carriageway is valid only on the same physical road.
        # Never substitute a different nearby road, including a bridge.
        choices={lane:(0.,k)}
        for idx in self.tree.query_ball_point(position[[0,2]],r=10.):
            i=int(np.searchsorted(self.offsets,idx,side='right'))-1
            if self.net.ids[i]!=self.net.ids[lane]:
                continue
            j=int(idx-self.offsets[i])
            delta=self.paths[i][j]-position
            err=float(np.linalg.norm(delta))
            if abs(delta[1])<1.5 and err<choices.get(i,(math.inf,0))[0]:
                choices[i]=(err,j)
        return {i:k for i,(_,k) in choices.items()}

    def source(self,pos,yaw):
        try:
            i,k=self.net.match(pos,yaw)
            if i<self.n:
                return i,k,None
            dst=self.net.links[i]
            return dst,0,self.net.paths[i][k:]
        except ValueError as err:
            if not self.links or '不明确' in str(err):
                raise
            near=self.join_tree.query_ball_point(pos,r=1.5)
            fwd=np.array([-math.sin(yaw),0.,math.cos(yaw)])
            candidates={}
            for ix in near:
                dot=float(self.join_tangents[ix]@fwd)
                if dot<.90:
                    continue
                i=int(np.searchsorted(self.join_offsets,ix,side='right'))-1
                _,dst,points=self.intersections[i]
                k=int(ix-self.join_offsets[i])
                cost=np.linalg.norm(points[k]-pos)+4.*(1.-dot)
                if cost<candidates.get(dst,(math.inf,None))[0]:
                    candidates[dst]=(cost,points[k:])
            if not candidates:
                raise
            best=sorted(candidates,key=lambda j:candidates[j][0])
            if len(best)>1 and candidates[best[1]][0]-candidates[best[0]][0]<.4:
                raise ValueError('路口有多条候选车道，请驶过岔口再定位')
            return best[0],0,candidates[best[0]][1]

    def search(self,source,targets,blocked,cruise_distance,avoid=()):
        """Dijkstra, with a virtual starting vertex inside the first lane.

        Re-entering that lane is allowed only via an actual road loop.
        """
        src,k,prefix=source
        if src in blocked:
            raise ValueError('当前位置位于已排除车道')
        initial=float(self.net.ds[src][k])
        lead=_length(prefix) if prefix is not None else 0.
        if targets is not None and src in targets and targets[src]>=k:
            return [src],targets[src],lead+self.net.ds[src][targets[src]]-initial
        dist={-1:lead-initial}
        turns={-1:0.}
        pred={}
        queue=[(lead-initial,-1)]
        end=None
        best=math.inf
        cruise=[]
        while queue:
            cost,u=heapq.heappop(queue)
            if cost!=dist[u]:
                continue
            if cost>=best:
                break
            lane=src if u==-1 else u
            if targets is not None and lane in targets and u!=-1:
                value=cost+float(self.net.ds[lane][targets[lane]])
                if value<best:
                    best,end=value,u
            leave=cost+self.length[lane]
            if targets is None:
                # Pick a reachable path with sufficient room to continue.
                # Never extend through a disconnected endpoint.
                if u==src:
                    continue
                onward=any(j not in blocked and (lane,j) not in avoid for j in self.edges[lane])
                cruise.append((min(cruise_distance,leave),onward or leave>cruise_distance+100,
                               -turns[u],-abs(leave-cruise_distance),u))
                if leave>=cruise_distance+500:
                    continue
            for j,(length,_,score) in self.edges[lane].items():
                if j in blocked or (lane,j) in avoid:
                    continue
                arrival=leave+length
                if arrival<dist.get(j,math.inf):
                    dist[j]=arrival
                    turns[j]=turns[u]+max(0.,1.-score)
                    pred[j]=u
                    heapq.heappush(queue,(arrival,j))
        if targets is None:
            if not cruise:
                raise ValueError('当前方向缺少连续道路')
            best,_,_,_,end=max(cruise)
            goal=len(self.paths[src if end==-1 else end])-1
        elif end is None:
            raise ValueError('没有连通的有向路线，请调整目的地或行驶方向')
        else:
            goal=targets[end]
        order=[]
        while end!=-1:
            order.append(end)
            end=pred[end]
        return [src]+order[::-1],goal,float(best)

    def build(self,source,result,destination,profile=None):
        order,goal,remaining=result
        if remaining<45:
            raise ValueError('前方不足 45 米，请选择更远的目的地或手动驶入')
        src,k,prefix=source
        ds=self.net.ds[src]
        first=int(np.searchsorted(ds,ds[k]-12.)) if prefix is None else k
        before=float(ds[k]-ds[first])
        parts=[]
        events=[]
        lane_starts=[]
        decisions=[]
        length=0.

        def append(points):
            nonlocal length
            if len(points)==0:
                return
            if parts:
                gap=np.linalg.norm(parts[-1][-1]-points[0])
                if gap>.05:
                    raise ValueError('路口未连续衔接')
                points=np.vstack([parts[-1][-1],points[1:]])
                if len(points)<2:
                    return
                parts.append(points[1:])
            else:
                parts.append(points)
            length+=_length(points)

        joins=[]
        continuations=[]
        connections=[]
        if prefix is not None:
            append(prefix)
            events.append((0.,length,'左转驶入公路',13.) if k else (0.,length,'驶出路口',18.))
        for index,lane in enumerate(order):
            if index:
                prev=order[index-1]
                _,c,_=self.edges[prev][lane]
                label,cap=_direction(self.paths[prev][-1]-self.paths[prev][-2],
                                     self.paths[lane][1]-self.paths[lane][0])
                start=length
                decisions.append((start,prev,lane))
                append(c)
                connections.append((start,length,prev,lane))
                if label=='直行' and self.unbranched(prev,lane):
                    continuations.append((start,length,prev,lane))
                else:
                    joins.append((start,length,label))
                if len(self.edges[prev])>1 or label!='直行':
                    events.append((start,length,label,cap))
            lane_starts.append((length,lane))
            append(self.paths[lane][first if not index else 0:goal+1 if index==len(order)-1 else None])
        points=np.vstack(parts)
        distances=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(points,axis=0),axis=1))]
        if not np.isfinite(points).all() or np.diff(distances).max()>2.6:
            raise ValueError('路线采样中断')
        if destination is None:
            points=points[:np.searchsorted(distances,remaining+before)+1]
        else:
            destination=tuple(float(v) for v in points[-1,[0,2]])
        kept=[j for s,j in lane_starts if s<=remaining+before+.01]
        route=Route(points,events,kept,destination,destination is not None)
        route.turnout=prefix is not None and k>0
        route.decisions=decisions
        route.connections=tuple(link for link in connections if link[1]<=route.length+.05)
        route.continuations=tuple(t for t in continuations if t[1]<=route.length)
        # Even a straight lane connector can break a directed lane lock.
        # Keep these distinct from the turn list shown by the navigator.
        route.handover_zones=tuple(sorted(set(route.junction_spans).union(
            (a,b,label) for a,b,label in joins if a<=route.length)))
        if profile is not None:
            check=eifel.trial_path(route,profile)
            if check is not route:
                end=int(np.searchsorted(distances,check.length,side='right'))
                kept=[j for s,j in lane_starts if s<=check.length]
                full_route=route
                route=Route(points[:end],events,kept,destination,False,True)
                route.handover_zones=tuple(t for t in full_route.handover_zones if t[0]<=route.length)
                route.turnout=prefix is not None and k>0
                if eifel.trial_path(route,profile) is not route:
                    raise ValueError('前方路段过急，请手动通过')
                route.overview=RouteOverview.capture(full_route)
        return route

    def resolve(self,sources,destination,profile,blocked,distance):
        """Try alternate turns before falling back to a shortened safe prefix."""
        targets=self.targets(destination) if destination is not None else None
        closed=set(blocked)
        avoid=set()
        fallback=None
        failure=None
        for _ in range(5):
            options=[]
            for source in sources:
                try:
                    result=self.search(source,targets,closed,distance,avoid)
                except ValueError as exc:
                    failure=exc
                    continue
                options.append((result[2],source,result))
            if not options:
                break
            _,source,result=min(options,key=lambda r:r[0])
            route=self.build(source,result,destination)
            route.extendable=destination is None and result[2]>=distance-1.
            hazard=eifel.trial_hazard(route,profile) if profile is not None else None
            if not hazard:
                return route
            if not fallback or fallback[0]<hazard[0]:
                fallback=(hazard[0],source,result)
            # The smoothed curvature envelope can begin several metres
            # before the sampled turn. Exclude only its incoming transition.
            choices=[(i,j) for s,i,j in route.decisions if s<=hazard[0]+8.]
            if not choices:
                break
            avoid.add(choices[-1])
        if fallback:
            _,source,result=fallback
            return self.build(source,result,destination,profile)
        raise failure or ValueError('起点与终点无可用的有向连接')


@lru_cache(maxsize=1)
def _cached(a):
    return _Graph(eifel._load(a),_towns(a))


def _graph():
    return _cached(trackdata._archive())


def status():
    try:
        g=_graph()
        return dict(available=True,reason='',lanes=g.n,links=g.links)
    except (OSError,ValueError,LookupError) as exc:
        return dict(available=False,reason=str(exc),lanes=0,links=0)


def map_lines(all_roads=True):
    g=_graph()
    return list(g.map if all_roads else g.zone)


def labels():
    return list(_graph().towns)


def snap(x,z):
    return tuple(float(v) for v in _graph().endpoint((x,z))[2][[0,2]])


def plan(x,y,z,yaw,destination=None,profile=None,blocked=(),cruise_distance=3000.):
    if not all(map(math.isfinite,(x,y,z,yaw,cruise_distance))) or not 50<=cruise_distance<=50000:
        raise ValueError('位置、方向或巡航距离无效')
    g=_graph()
    source=g.source(np.asarray([x,y,z]),yaw)
    return g.resolve([source],destination,profile,blocked,cruise_distance)


def plan_from_map(origin_xz,destination_xz,profile=None,blocked=()):
    g=_graph()
    sources=[(lane,k,None) for lane,k in g.targets(origin_xz).items()]
    return g.resolve(sources,destination_xz,profile,blocked,0.)


def _starts(g,origin_xz,pose):
    if pose is not None:
        x,y,z,yaw=pose
        if not all(map(math.isfinite,pose)):
            raise ValueError('当前车位无效')
        return [g.source(np.array([x,y,z]),yaw)]
    if origin_xz is None:
        raise ValueError('请先选起点，或驶入可识别车道')
    return [(i,k,None) for i,k in g.targets(origin_xz).items()]


def _access(g,sources,blocked):
    """Earliest reachable sample per directed lane, including a real return loop."""
    entry={}
    queue=[(i,k) for i,k,_ in sources]
    while queue:
        i,k=queue.pop()
        if i in blocked or entry.get(i,math.inf)<=k:
            continue
        entry[i]=k
        queue.extend((j,0) for j in g.edges[i] if j not in blocked)
    if not entry:
        raise ValueError('当前车道不可用')
    return entry


def reachable(origin_xz=None,*,pose=None,blocked=()):
    """Return map x/z polylines. Topology only; vehicle checks occur when planning."""
    g=_graph()
    sources=_starts(g,origin_xz,pose)
    entry=_access(g,sources,set(blocked))
    lines=[]
    for i,k in entry.items():
        if k==0:
            lines.append(g.map[i])
        elif k<len(g.paths[i])-1:
            ix=np.unique(np.r_[np.arange(k,len(g.paths[i]),10),len(g.paths[i])-1])
            lines.append(g.paths[i][ix][:,[0,2]])
    for m,(i,j,_) in enumerate(g.intersections):
        if i in entry and j in entry:
            lines.append(g.map[g.n+m])
    for _,_,prefix in sources:
        if prefix is not None and len(prefix)>1:
            lines.append(prefix[:,[0,2]])
    return lines


@dataclass(frozen=True)
class Suggestion:
    path: Route
    gap_m: float
    reason: str


def _stops(g,entry):
    """Interior samples only: don't recommend a stop on top of an intersection."""
    for i,k in entry.items():
        ds=g.net.ds[i]
        a=max(k,int(np.searchsorted(ds,14.)))
        b=int(np.searchsorted(ds,ds[-1]-14.,side='right'))
        if b<=a:
            continue
        yield i,a,b


def _arrival_costs(g,sources,blocked):
    """Directed travel to lane entrances, retaining the partial starting lane."""
    costs={}
    initial={}
    queue=[]
    for lane,k,prefix in sources:
        if lane in blocked:
            continue
        cost=(_length(prefix) if prefix is not None else 0.)-float(g.net.ds[lane][k])
        initial[lane]=(k,cost)
        heapq.heappush(queue,(cost,lane,True))
    while queue:
        cost,i,first=heapq.heappop(queue)
        if not first and cost!=costs[i]:
            continue
        for j,(length,_,_) in g.edges[i].items():
            if j in blocked:
                continue
            arrival=cost+g.length[i]+length
            if arrival<costs.get(j,math.inf):
                costs[j]=arrival
                heapq.heappush(queue,(arrival,j,False))
    return costs,initial


def _drive_choices(g,sources,blocked,goal):
    """Rank stops by along-road distance, with shorter fallback horizons."""
    costs,initial=_arrival_costs(g,sources,blocked)
    entry={i:0 for i in costs}
    for i,(k,_) in initial.items():
        entry.setdefault(i,k)
    stops=list(_stops(g,entry))
    if not stops:
        return
    start=g.paths[sources[0][0]][sources[0][1]]
    seen=[]
    for fraction in (1.,.68,.37,.16,.065,.025):
        want=max(100.,fraction*goal)
        options=[]
        for i,a,b in stops:
            ds=g.net.ds[i]
            spans=[]
            if i in costs:
                spans.append((a,b,costs[i]))
            if i in initial:
                k,base=initial[i]
                spans.append((max(a,k),b,base))
            for left,right,base in spans:
                if left>=right:
                    continue
                j=max(left,min(right-1,int(np.searchsorted(ds,want-base))))
                length=base+ds[j]
                if not max(85.,.42*want)<=length<=1.48*want:
                    continue
                q=g.paths[i][j]
                relief=min(abs(q[1]-start[1]),.045*want)
                score=abs(length-want)-3.2*relief
                options.append((score,i,j))
        taken=0
        for _,i,j in sorted(options):
            q=g.paths[i][j]
            if any(np.linalg.norm(q-prev)<min(.08*want,350.) for prev in seen):
                continue
            seen.append(q)
            yield i,j
            taken+=1
            if taken>=4:
                break


def suggest(origin_xz,destination_xz,profile=None,*,pose=None,blocked=(),reason='',partial=None):
    """One explicit fallback proposal. Never changes the requested endpoint."""
    g=_graph()
    sources=_starts(g,origin_xz,pose)
    blocked=set(blocked)
    entry=_access(g,sources,blocked)
    target=np.asarray(destination_xz,float)
    if target.shape!=(2,) or not np.isfinite(target).all():
        raise ValueError('目的地坐标无效')
    choices=[]
    for i,a,b in _stops(g,entry):
        p=g.paths[i][a:b]
        d=np.hypot(p[:,0]-target[0],p[:,2]-target[1])
        j=int(np.argmin(d))
        # Include earlier stops to avoid a sharp bend or unsupported grade.
        for k in {j,0,len(d)-1,j//2}:
            if d[k]>=2.:
                choices.append((float(d[k]),i,k+a))
    def before_hazard(path):
        if path is None or not path.limited:
            return ()
        for margin in (16.,45.,95.):
            if path.length-margin<65:
                continue
            q=path.at(path.length-margin)
            i,k,_=g.endpoint(q[[0,2]])
            if i in entry and k>=entry[i] and 10.<g.net.ds[i][k]<g.length[i]-10.:
                return [(math.dist(target,g.paths[i][k,[0,2]]),i,k)]
        return ()
    best=None
    stops=sorted(choices)[:8]
    stops.extend(before_hazard(partial))
    for i,k in _drive_choices(g,sources,blocked,1800.):
        stops.append((math.dist(target,g.paths[i][k,[0,2]]),i,k))
    queue=list(set(stops))
    heapq.heapify(queue)
    seen=set()
    while queue and len(seen)<18:
        score,i,k=heapq.heappop(queue)
        if (i,k) in seen:
            continue
        if best is not None and score>best.gap_m+10.:
            break
        seen.add((i,k))
        pt=g.paths[i][k,[0,2]]
        try:
            path=g.resolve(sources,pt,profile,blocked,0.)
        except ValueError:
            continue
        if path.limited:
            for candidate in before_hazard(path):
                heapq.heappush(queue,candidate)
        if path.arrives and not path.limited:
            gap=math.dist(target,path.destination)
            if gap>=2. and (best is None or gap<best.gap_m):
                best=Suggestion(path,float(gap),reason or '原选点不在可确认的行驶方向上')
    return best


def scenic(origin_xz=None,profile=None,*,pose=None,blocked=(),distance=6500.):
    """Rank connected drives by elevation range, bends and requested length.

    Recommendations are derived solely from geometry, not scenic photographs or
    unknown road conditions. A live pose always takes precedence over a map origin.
    """
    if not math.isfinite(distance) or not 100<=distance<=50000:
        raise ValueError('推荐里程应在 100 米到 50 公里之间')
    g=_graph()
    sources=_starts(g,origin_xz,pose)
    blocked=set(blocked)
    best=None
    checked=0
    limited=False
    for i,k in _drive_choices(g,sources,blocked,distance):
        try:
            route=g.resolve(sources,g.paths[i][k,[0,2]],profile,blocked,0.)
        except ValueError:
            limited=True
            continue
        if not route.arrives or route.limited or not min(.4*distance,350.)<=route.length<=2.*distance:
            limited=True
            continue
        checked+=1
        climbing=float(np.maximum(0.,np.diff(route.xyz[:,1])).sum())
        relief=float(np.ptp(route.xyz[:,1]))
        bends=float(np.minimum(np.abs(route.curve),.035).sum()*route.ds)
        score=(min(2.,relief/100.)+min(2.,bends/10.)-3.*abs(route.length/distance-1.)
               -.02*len(route.junctions))
        if best is None or score>best[0]:
            route.ascent_m=climbing
            route.relief_m=relief
            best=(score,route)
        if checked>=3:
            break
    if best is None:
        if limited:
            raise ValueError('当前方向缺少足够长且能通过的推荐路段，请过弯后再试')
        raise ValueError('当前方向附近没有合适的推荐路线，请另选起点')
    return best[1]


def demo():
    data=eifel.demo()['xyz']
    v=data[1]-data[0]
    return tuple(map(float,data[0]))+(math.atan2(-v[0],v[2]),)


def coverage():
    g=_graph()
    pairs=[(i,j) for i,choices in enumerate(g.edges) for j in choices]
    m=csr_matrix((np.ones(len(pairs)),([i for i,j in pairs],[j for i,j in pairs])),shape=(g.n,g.n))
    count,cc=connected_components(m,connection='strong')
    _,weak=connected_components(m,connection='weak')
    n=sum(len(breadth_first_order(m,i,return_predecessors=False))-1 for i in range(g.n))
    total=g.n*(g.n-1)
    return dict(lanes=g.n,links=g.links,ordered_pairs=total,reachable=n,
                reachable_percent=round(n*100./max(1,total),3),strong_components=int(count),
                largest_strong=max(Counter(cc).values()),largest_weak=max(Counter(weak).values()))
