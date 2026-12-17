"""Nearest directed lane sample for map preview before a manual merge.

No link from the car to that point is inferred. Proximity cannot establish
that a shoulder is paved, that a barrier is absent, or that a gap is clear.
"""
import math
import numpy as np
import navigation

PREVIEW_RADIUS=70.


def preview(x,y,z,yaw):
    """Return an off-road preview anchor only when the real pose is unmatched."""
    if not all(map(math.isfinite,(x,y,z,yaw))):
        return None
    try:
        g=navigation._graph()
        try:
            g.source(np.array([x,y,z]),yaw)
        except ValueError:
            return _candidate(g,x,y,z,yaw)
    except (OSError,ValueError,LookupError):
        return None
    return None


def nearest(x,y,z,yaw):
    """Return a preview pose on a nearby same-level lane, never a drive path."""
    if not all(map(math.isfinite,(x,y,z,yaw))):
        return None
    try:
        return _candidate(navigation._graph(),x,y,z,yaw)
    except (OSError,ValueError,LookupError):
        return None


def _candidate(g,x,y,z,yaw):
    fwd=(-math.sin(yaw),math.cos(yaw))
    # Evaluate direction at the closest point of each lane. Searching further
    # around a reverse bend until a tangent passes would select a wrong-way lane.
    closest={}
    for idx in g.tree.query_ball_point((x,z),r=PREVIEW_RADIUS):
        i=int(np.searchsorted(g.offsets,idx,side='right'))-1
        k=int(idx-g.offsets[i])
        px,py,pz=g.paths[i][k]
        dist=math.hypot(px-x,pz-z)
        if dist<closest.get(i,(math.inf,0))[0]:
            closest[i]=(dist,k)
    choices=[]
    for i,(dist,k) in closest.items():
        p=g.paths[i]
        px,py,pz=map(float,p[k])
        # A parking area can slope gently down to the road. Keep the old
        # near-car deck check, then allow 3.5% more rise, capped at 2.6 m.
        # Check the closest sample first so a bridge cannot qualify simply
        # because it meets ground level farther along the same centreline.
        if abs(py-y)>min(2.6,1.4+.035*max(0.,dist-20.)):
            continue
        dx,dy,dz=p[min(len(p)-1,k+2)]-p[max(0,k-2)]
        span=math.hypot(dx,dz)
        if span<.2 or abs(dy)>.25*span:
            continue
        dot=(dx*fwd[0]+dz*fwd[1])/span
        if dot<-.000001 or (px-x)*fwd[0]+(pz-z)*fwd[1]<-1.:
            continue
        if dist>20. and dot<.15:
            continue
        if not g.edges[i] and g.length[i]-g.net.ds[i][k]<35.:
            continue
        heading=math.atan2(-dx,dz)
        try:
            lane,_,prefix=g.source(p[k],heading)
        except (ValueError,LookupError):
            continue
        if lane!=i or prefix is not None:
            continue
        choices.append((dist,-dot,i,(px,py,pz,heading)))
    return min(choices)[-1] if choices else None
