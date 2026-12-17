"""Map a current-session EVO navigation event to a local point of interest.

Use only the public-facing log message and supplied point list. Keys
are uint64 strings throughout. Neither a name nor a visual estimate is a key.
"""
from __future__ import annotations
import math
import unicodedata


def normalized(text):
    return ' '.join(unicodedata.normalize('NFC',text).casefold().split())


def locations(catalog):
    return getattr(catalog, 'locations', {})


def lookup(event,places):
    if not event or event.kind!='select':
        return None
    try:
        name,x,y,z=places[event.poi_id]
        if normalized(name)!=normalized(event.name) or not all(math.isfinite(v) and abs(v)<100000 for v in (x,y,z)):
            return None
        return dict(key=event.poi_id,name=name,point=(float(x),float(z)),height=float(y),stamp=event.stamp)
    except (KeyError,ValueError,TypeError,AttributeError):
        return None


def gap(route,point):
    return math.dist(tuple(route.xyz[-1,[0,2]]),point)


def preview(frame,point,car):
    """Render-only path from a candidate entry. Never call Session.route here."""
    import entryhint, navigation
    loc=tuple(frame[k] for k in ('x','y','z','yaw'))
    pose=entryhint.preview(*loc)
    if not pose:
        return None
    path=navigation.plan(*pose,destination=point,profile=car)
    if not path.arrives or path.limited:
        return None
    return dict(path=path,entry=pose,first_m=math.dist(loc[:3],pose[:3]),last_m=gap(path,point))
