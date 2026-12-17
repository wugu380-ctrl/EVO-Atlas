"""Bounded racing-line search in the supplied Path's own coordinate frame.

Times are estimates from the speed planner, never lap results. This module
only consumes in-memory geometry and does not access the game or controls.
"""
from __future__ import annotations

import numpy as np
from scipy.ndimage import gaussian_filter1d, minimum_filter1d, maximum_filter1d

from pilot import Path


def _time(path, speed):
    if not path.closed or not np.isfinite(speed).all() or speed.min() <= 0.:
        return None
    return float(np.sum(2.*path.ds/(speed+np.roll(speed,-1))))


def _smooth(values, length, step):
    return gaussian_filter1d(values, length/step, axis=0, mode='wrap')


def _shapes(path, vel, lo, hi, max_shift):
    """Periodic curvature smoothing at several corner lengths.

    First solve a linear, unconstrained problem for the two ground-plane
    coordinates. Its frequency response minimises displacement plus the
    squared second derivative. Project back onto each local normal, bound
    that displacement, smooth and test against the nonlinear speed planner.
    """
    xy = path.xyz[:,(0,2)]
    normals = np.asarray(path._normals)
    spectrum = np.fft.rfft(xy,axis=0)
    frequency = 2.*np.sin(np.pi*np.fft.rfftfreq(path.n))/path.ds
    for length in (9.,18.,32.):
        lowpass = 1./(1.+(length*frequency)**4)
        q = np.fft.irfft(spectrum*lowpass[:,None],n=path.n,axis=0)
        shape = ((q-xy)*normals).sum(axis=1)
        # Shift the apex a little later in slower bends. Keep a symmetric
        # alternative, since an earlier apex may be better in linked turns.
        for fraction,delay in ((.52,0.),(.98,0.),(.82,.15)):
            if delay:
                u=np.interp(path.s-vel*delay,path.s,shape,period=path.length)
            else:
                u=shape
            off=np.tanh(u/max_shift)*(fraction*max_shift)
            for sigma in (7.,4.,2.):
                off=_smooth(np.clip(off,lo,hi),sigma,path.ds)
            yield np.clip(off,lo,hi)
    # A shorter inner arc can win even where curvature is constant.
    bend=_smooth(path.curve,11.,path.ds)
    yield np.clip(_smooth(np.clip(max_shift*np.tanh(100.*bend),lo,hi),7.,path.ds),lo,hi)


def _fit(path, off):
    # Do not apply pilot.Path's incoming-width centring a second time.
    xyz=path.xyz.copy()
    xyz[:,(0,2)] += np.asarray(path._normals)*off[:,None]
    chain=np.r_[0.,np.cumsum(np.linalg.norm(np.roll(xyz,-1,axis=0)-xyz,axis=1))]
    if np.min(np.diff(chain)) < .5*path.ds:
        return None
    cand=Path(xyz,closed=True,track=path.track,layout=path.layout)
    return cand,chain


def _bounds(path,cand,chain,reserve,max_shift):
    # Recheck the *final* smoothed/resampled polyline. Both sets of knots
    # and intermediate stations are included. Arc correspondence rather
    # than a global nearest point avoids jumping branches at crossovers.
    cs=np.concatenate([cand.s,chain[:-1],cand.s+.25*cand.ds,
                       cand.s+.5*cand.ds,cand.s+.75*cand.ds])
    station=np.interp(cs,chain,np.r_[path.s,path.length])
    i=np.minimum((station/path.ds).astype(int),path.n-1)
    j=(i+1)%path.n
    t=(station/path.ds-i)[:,None]
    k=np.minimum((cs/cand.ds).astype(int),cand.n-1)
    new=cand.xyz[k]+cand.vec[k]*(cs/cand.ds-k)[:,None]
    old=path.xyz[i]+path.vec[i]*t
    n=np.asarray(path._normals)
    normal=(1.-t)*n[i]+t*n[j]
    normal/=np.maximum(.001,np.linalg.norm(normal,axis=1,keepdims=True))
    delta=(new-old)[:,(0,2)]
    lateral=(delta*normal).sum(axis=1)
    along=delta[:,0]*normal[:,1]-delta[:,1]*normal[:,0]
    if abs(along).max()>.42 or abs(lateral).max()>max_shift+.28:
        return None
    w=(1.-t)*path.width[i]+t*path.width[j]
    w[:,0]+=lateral
    w[:,1]-=lateral
    # A changing offset rotates the car relative to the old reference.
    # Reserve extra space for its front and rear corners and account for
    # longitudinal drift introduced during resampling.
    rotate=np.sin(cand.heading[k]-path.heading[i])
    margin=w.min(axis=1)-2.6*abs(rotate)-abs(along)
    if (not np.isfinite(margin).all() or margin.min()<reserve
            or abs(rotate).max()>.24 or abs(new[:,1]-old[:,1]).max()>.4):
        return None
    cand.width=w[:cand.n].copy()
    return float(abs(lateral).max()),float(cand.width.min())


def _steerable(path,speed,profile):
    gain=(profile.low_speed_gain*np.maximum(.34,1./(1.+(speed/profile.knee)**2))
          if profile.low_speed_gain else profile.steer_angle)
    demand=np.arctan(profile.base*path.curve)/gain
    slew=abs(np.roll(demand,-1)-demand)*speed/path.ds
    return (np.max(abs(demand))<.94*profile.axis_limit
        and np.all(slew < np.clip(4.8-.055*speed,1.5,4.6)))


def optimize(path,profile,pace=.86,wet=False):
    """Return a new path only for a measurable, feasible improvement.

    The original path, width arrays and vehicle profile are never mutated.
    On rejection return that original path with the reason in the report.
    """
    info=dict(accepted=False,baseline_s=None,planned_s=None,gain_s=0.,trials=0,
              peak_offset_m=0.,min_edge_m=None,reason='仅支持封闭赛道')
    if not path.closed or path.road or path.pit:
        return path,info
    v=path.plan(profile,pace,wet)
    baseline=_time(path,v)
    info.update(baseline_s=baseline,planned_s=baseline)
    if baseline is None:
        info['reason']='基础配速不可用'
        return path,info
    width=path.width
    reserve,max_shift=(1.92,1.65) if wet else (1.72,2.25)
    if (width is None or width.shape!=(path.n,2) or not np.isfinite(width).all()
            or width.sum(axis=1).min() < 2.*reserve+.15 or width.sum(axis=1).max()>40.):
        info['reason']='赛道宽度不足或边界不完整'
        return path,info
    info['min_edge_m']=float(width.min())
    # Shrink the offset interval using neighbouring cross-sections. This
    # anticipates a narrowing road and avoids following a jagged edge.
    count=2*max(1,round(2./path.ds))+1
    lo=maximum_filter1d(np.maximum(-max_shift,reserve+.22-width[:,0]),count,mode='wrap')
    hi=minimum_filter1d(np.minimum(max_shift,width[:,1]-reserve-.22),count,mode='wrap')
    if np.any(lo>hi):
        info['reason']='无法连续保留车身余量'
        return path,info
    best=path
    info['reason']='未找到更快且满足边界与转向约束的走线'
    for off in _shapes(path,v,lo,hi,max_shift):
        if abs(off).max()<.055:
            continue
        info['trials']+=1
        try:
            fit=_fit(path,off)
        except ValueError:
            continue
        if fit is None:
            continue
        cand,chain=fit
        speeds=cand.plan(profile,pace,wet)
        seconds=_time(cand,speeds)
        if (seconds is None or seconds>=info['planned_s'] or
                baseline-seconds<max(.035,.0005*baseline) or
                not _steerable(cand,speeds,profile)):
            continue
        margins=_bounds(path,cand,chain,reserve,max_shift)
        if margins is None:
            continue
        best=cand
        info.update(accepted=True,planned_s=seconds,gain_s=baseline-seconds,
                    peak_offset_m=margins[0],min_edge_m=margins[1],
                    reason='已采用预计用时较短的走线')
    return best,info
