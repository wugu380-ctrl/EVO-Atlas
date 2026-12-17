"""Eifel offline route previews for EVO. This module never sends game inputs.

The traffic paths describe a network, not occupancy, right of way or closures.
Nothing is joined across open space. A turn must have its own sampled connector.
"""
from __future__ import annotations
from collections import defaultdict
from functools import lru_cache
import math

import numpy as np
from scipy.spatial import cKDTree

from trackdata import _archive


def _clean(xyz):
    xyz = np.asarray(xyz, dtype=float)
    if xyz.ndim != 2 or xyz.shape[1] != 3 or len(xyz)<2 or not np.isfinite(xyz).all():
        return None
    ds = np.linalg.norm(np.diff(xyz,axis=0),axis=1)
    if ds.max()>2.5 or ds.sum()<.5:
        return None
    xyz = xyz[np.r_[True,ds>.005]]
    if len(xyz)<2:
        return None
    return np.ascontiguousarray(xyz, dtype=float)


def _unit(a):
    return a/np.maximum(np.linalg.norm(a,axis=-1,keepdims=True),1.e-8)


def _tangents(x):
    return _unit(np.gradient(x,axis=0))


def _connect(paths, ids, connectors, *, navigation=False):
    """Match both ends in 3D. Junction samples may be stored in either order."""
    incoming = np.array([p[-1] for p in paths])
    outgoing = np.array([p[0] for p in paths])
    end = _unit(np.array([p[-1]-p[-2] for p in paths]))
    start = _unit(np.array([p[1]-p[0] for p in paths]))
    ends = cKDTree(incoming)
    starts = cKDTree(outgoing)
    adj = defaultdict(list)
    tolerance = .55 if navigation else .05
    for points in connectors:
        for c in (points,points[::-1]):
            for src in ends.query_ball_point(c[0],r=tolerance):
                for dst in starts.query_ball_point(c[-1],r=tolerance):
                    if ids[src]==ids[dst]:
                        continue
                    fd,ld = _unit(np.array([c[1]-c[0], c[-1]-c[-2]]))
                    if float(end[src]@fd)<.92 or float(ld@start[dst])<.92:
                        continue
                    score = float(end[src]@start[dst])
                    if score < (-.92 if navigation else -.35):
                        continue
                    chosen = c
                    if navigation:
                        # Some lane widths change at intersections. A candidate
                        # must already span the entire manoeuvre in the road
                        # cache. Align small residuals over its own samples,
                        # never interpolate across a missing intersection.
                        a = incoming[src]-c[0]
                        b = outgoing[dst]-c[-1]
                        arc = np.r_[0.,np.cumsum(np.linalg.norm(np.diff(c,axis=0),axis=1))]
                        if max(abs(a[1]),abs(b[1]))>.18 or arc[-1]<.5:
                            continue
                        if max(np.linalg.norm(a),np.linalg.norm(b))>.05:
                            if arc[-1] < 6. or min(np.linalg.norm(a),np.linalg.norm(b))>.05:
                                continue
                            if min(float(end[src]@fd),float(ld@start[dst]))<.975:
                                continue
                        u = (arc/arc[-1])[:,None]
                        u = (3.-2.*u)*u*u
                        chosen = c+(1.-u)*a+u*b
                        if np.linalg.norm(np.diff(chosen,axis=0),axis=1).max()>2.5:
                            continue
                    adj[src].append((score,dst,chosen))
    for choices in adj.values():
        choices.sort(key=lambda q:-q[0])
    return adj


class _Network:
    def __init__(self, paths, ids, connectors=()):
        """Build a directed graph from oriented XYZ lane and junction samples.

        Each lane needs a road ID. Lanes that share a road ID are never
        connected to each other. Reject bad samples before building edges.
        """
        paths = [_clean(p) for p in paths]
        connectors = [_clean(c) for c in connectors]
        ids = list(ids)
        if not paths or len(paths) != len(ids):
            raise ValueError('每条车道都需要一个道路编号')
        if any(p is None for p in paths) or any(c is None for c in connectors):
            raise ValueError('车道或连接线需要间隔不超过 2.5 米的连续三维坐标')
        self._prepare(paths, ids, connectors)

    def _prepare(self,paths,ids,connectors):
        self.connectors=connectors
        self.ids,self.paths,self.nroads=ids,paths,len(paths)
        self.adj = _connect(paths,ids,connectors)
        self.nav_adj = _connect(paths,ids,connectors,navigation=True)
        self.links = {}
        for choices in self.adj.values():
            for _,dst,c in choices:
                self.links[len(paths)] = dst
                paths.append(c)
        self.tangent = np.vstack([_tangents(p) for p in paths])
        self.offsets = np.cumsum([0]+[len(p) for p in paths])
        self.tree = cKDTree(np.vstack(paths))
        self.ds = [np.r_[0.,np.cumsum(np.linalg.norm(np.diff(p,axis=0),axis=1))] for p in paths]

    def match(self,pos,yaw):
        fwd = np.array([-math.sin(yaw),0,math.cos(yaw)])
        candidates = self.tree.query_ball_point(pos, r=2.5)
        if candidates:
            delta = self.tree.data[candidates]-pos
            score = self.tangent[candidates] @ fwd
            horiz = np.hypot(delta[:,0],delta[:,2])
            ok = (score>.83) & (horiz<1.75) & (abs(delta[:,1])<2.)
            if np.any(ok):
                cost = horiz + .5*abs(delta[:,1]) + 5.*(1.-score)
                choice = int(np.argmin(np.where(ok,cost,np.inf)))
                # Nearby branches can have the same heading. Reject ambiguous
                # matches and a car facing against its own, closer, lane.
                separation = np.linalg.norm(delta-delta[choice],axis=1)
                tie = ok & (cost < cost[choice]+.25) & (separation>1.25)
                opposite = (score<-.83) & (abs(delta[:,1])<1.6) & (horiz+.25<horiz[choice])
                if np.any(tie|opposite):
                    raise ValueError('同向车道不明确，请靠近本车道中心')
                best = candidates[choice]
                i = int(np.searchsorted(self.offsets,best,side='right'))-1
                return i, int(best-self.offsets[i])
        raise ValueError('未找到同方向的 Eifel 车道，请在道路上摆正车头')

    def route(self,idx,k,distance):
        if not math.isfinite(distance) or not 50 <= distance <= 100000:
            raise ValueError('路线预览长度应在 50 至 100000 米内')
        i = int(np.searchsorted(self.ds[idx], self.ds[idx][k]-12.))
        behind = self.ds[idx][k]-self.ds[idx][i]
        parts = [self.paths[idx][i:]]
        ahead = self.ds[idx][-1]-self.ds[idx][k]
        if idx in self.links:
            idx = self.links[idx]
            parts.append(self.paths[idx][1:])
            ahead += self.ds[idx][-1]
        visited = {self.ids[idx]}
        while ahead<distance:
            option = next((q for q in self.adj.get(idx,()) if self.ids[q[1]] not in visited),None)
            if option is None:
                break
            _,idx,link = option
            parts.extend((link[1:],self.paths[idx][1:]))
            visited.add(self.ids[idx])
            ahead += self.ds[idx][-1]+np.linalg.norm(np.diff(link,axis=0),axis=1).sum()
        p = np.vstack(parts)
        arc = np.r_[0.,np.cumsum(np.linalg.norm(np.diff(p,axis=0),axis=1))]
        end = int(np.searchsorted(arc,distance+behind))+1
        if arc[-1]-behind < 50:
            raise ValueError('前方缺少可确认的连续路段')
        return dict(xyz=p[:end],closed=False,track='Eifel',layout='Freeroam',pit=False)


@lru_cache(maxsize=1)
def _load(a):
    return a.network()


def find_route(x,y,z,yaw,distance=3000):
    """Open route with up to 12 m of history. EVO yaw in radians."""
    if not all(map(math.isfinite,(x,y,z,yaw))):
        raise ValueError('缺少有效车位和朝向')
    net = _load(_archive())
    return net.route(*net.match(np.array([x,y,z]),yaw),distance)


def trial_hazard(path,profile):
    """Distance and reason for the first turn/slope outside this car's envelope."""
    if (path.track!='Eifel' or path.layout!='Freeroam' or path.closed or path.pit
            or not profile.valid()):
        raise ValueError('需要已匹配的 Eifel 开放道路和有效车辆配置')
    # Use the smaller available angle across the whole 0–61 km/h range.
    angle = min(profile.gain(0),profile.gain(17))*profile.axis_limit
    curvature = min(.105, math.tan(.78*angle)/profile.base)

    def first_hazard(p):
        if not (np.isfinite(p.xyz).all() and np.isfinite(p.grade).all()
                and np.isfinite(p.heading).all() and np.isfinite(p.curve_abs).all()):
            raise ValueError('路段几何数据异常')
        turn = np.abs(np.diff(np.unwrap(p.heading),prepend=p.heading[0]))
        flags = ((p.curve_abs>curvature) | (np.abs(p.grade)>.16) | (turn>.24))
        bad = np.flatnonzero(flags)
        if len(bad):
            i = bad[0]
            why = '坡度过大' if abs(p.grade[i])>.16 else '超出转向余量或方向突变'
            return float(p.s[i]),why
        return None

    return first_hazard(path)


def trial_path(path,profile):
    """Return a geometrically feasible prefix for the low-speed trial.

    This checks only static geometry and a steering estimate. It says nothing
    about other road users, signals or closures. Never switch on by default.
    """
    from pilot import Path
    hazard = trial_hazard(path,profile)
    if hazard is None:
        return path
    before,reason = hazard
    # Stop on a known section before the first unsupported turn or slope.
    end = int(np.searchsorted(path.s,before-22.))
    if end<2 or path.s[end-1]<65:
        raise ValueError('前方'+reason+'，连续可用距离不足')
    shortened = Path(path.xyz[:end],closed=False,track=path.track,layout=path.layout)
    if trial_hazard(shortened,profile):
        raise ValueError('截短路线仍超出车型几何范围')
    return shortened


def stats():
    net = _load(_archive())
    return dict(roads=len(set(net.ids)),lanes=net.nroads,links=len(net.links),
                lane_km=round(float(sum(d[-1] for d in net.ds[:net.nroads]))/1000.,2))


def demo():
    """A connected preview with multiple sampled junctions, chosen locally."""
    net = _load(_archive())
    for i,d in enumerate(net.ds[:net.nroads]):
        if not 150<d[-1]<500 or i not in net.adj:
            continue
        route = net.route(i,0,3000)
        if np.linalg.norm(np.diff(route['xyz'],axis=0),axis=1).sum()>=2980:
            return route
    raise ValueError('当前 Eifel 版本找不到连续的 3 公里预览路线')
