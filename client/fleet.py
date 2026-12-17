"""Per-car priors and user calibration. No track-specific control constants."""
import hashlib
import json
import math
import os
import sys
import re
from pathlib import Path as File
from dataclasses import asdict
import numpy as np
from pilot import Profile, Path, clamp

ROOT=File(sys.executable if getattr(sys,'frozen',False) else __file__).resolve().parent
DATA=ROOT/'local13'


def key(text):
    return hashlib.sha256(text.encode('utf-8')).hexdigest()[:20]


def write_json(file,obj):
    file.parent.mkdir(exist_ok=True, parents=True)
    tmp=file.with_suffix('.tmp')
    tmp.write_text(json.dumps(obj,ensure_ascii=False,indent=2,allow_nan=False),encoding='utf-8')
    os.replace(tmp,file)


def specs(name):
    try:
        import cardata
        return cardata.find(name)
    except (ValueError,ImportError,OSError):
        return None


def profile(name, measured=True, *, data=DATA):
    spec=specs(name)
    historical={'Toyota GR86':'ks_toyota_gr86','BMW M2 CS Racing':'ks_bmw_m2_cs_racing'}
    uid=spec.id if spec else historical.get(name,name)
    p=Profile(uid)
    if spec:
        p.base=clamp(spec.wheelbase_m or p.base,1.6,4.)
        p.axis_limit=clamp(spec.steer_lock_deg/540,.15,1.)
        p.low_speed_gain=clamp(.82*math.radians(540/spec.steer_ratio),.24,1.35)
        p.steer_angle=clamp(p.low_speed_gain*.76,.22,.84)
        p.vmax=clamp((spec.top_kmh or 210)*.89,75.,310.)
        p.gears=int(spec.gears or 0)
        p.redline=int(spec.rpm_limit or 0)
        # Use the slower configuration until live transmission data is available.
        times=[r.zero_to_100_s for r in spec.presets if 1.4<r.zero_to_100_s<22]
        if times:
            p.power=clamp(.73*27.78/max(times),1.6,8.6)
        if spec.presets and all(r.race for r in spec.presets):
            p.lateral,p.braking=8.3,6.65
        elif spec.year and spec.year<1995:
            p.lateral,p.braking=5.8,4.55
        if not p.valid():
            p=Profile(uid)
    if measured:
        for file in [data/'cars'/(key(uid)+'.json')]:
            if file.is_file():
                try:
                    other=Profile(**json.loads(file.read_text(encoding='utf-8')))
                    if other.car==uid and other.valid():
                        return other
                except (OSError,ValueError,TypeError,AttributeError):
                    continue
    return p


def save_car(p, folder=DATA/'cars'):
    if p.valid() and p.observations>=50:
        write_json(folder/(key(p.car)+'.json'),asdict(p))


def installed(track,layout):
    from trackdata import get_line
    line=get_line(track,layout)
    if not line['closed'] and line.get('left') is not None:
        # Open timing layouts can include a taper ending in a gate or barrier.
        # Stop short of a collapsed corridor instead of driving to its last point.
        narrow=np.flatnonzero(line['left']+line['right']<3.5)
        if narrow.size:
            end=int(narrow[0])
            if end<len(line['xyz'])*.97:
                raise ValueError('道路宽度异常，无法连续通过')
            for k in ('xyz','left','right'):
                line[k]=line[k][:end]
    main=Path(**line)
    pit=None
    try:
        extra=get_line(track,layout,pit=True)
        # A pit line represents a directed open path, regardless of the circuit topology.
        extra.update(closed=False,pit=True)
        pit=Path(**extra)
    except (OSError,KeyError,ValueError,LookupError):
        pass
    return main,pit


def pit_exception(driver):
    # Estimate manoeuvrability before claiming the wheel. Do not rely on a
    # cumulative CSV from an older game version or a different steering setup.
    if not driver.path.pit:
        return None
    raise ValueError('公开源码版不支持维修区接管，请手动驶出')


def segments(track,layout,folder=DATA):
    store=folder/'roads'/key(track+'\0'+layout)
    for file in sorted(store.glob('*.npz'),reverse=True):
        try:
            with np.load(file,allow_pickle=False) as z:
                if str(z['track'])==track and str(z['layout'])==layout:
                    yield file,Path(z['xyz'],bool(z['closed']),track,layout)
        except (KeyError,ValueError,OSError):
            continue


class Recorder:
    def __init__(self,f):
        self.track,self.layout=f['track'],f['layout']
        self.points=[]
        self.travel=0.
        self.prev=None
        self.bad=False

    def add(self,f,now):
        if (not f['live'] or not f['solo'] or (f['track'],f['layout'])!=(self.track,self.layout)
            or f['gear']<0 or f['tyres_out']>=3 or f.get('wrong_way')):
            self.bad=True
            return
        pos=(f['x'],f['y'],f['z'])
        if self.points:
            step=math.dist(self.points[-1],pos)
            if step<.95:
                return
            if step>min(12.,4+max(1,f['speed']/3.6)*max(.04,now-self.prev)*1.35):
                self.bad=True
                return
            self.travel+=step
        self.points.append(pos)
        self.prev=now

    def finish(self,folder=DATA,closed=False):
        if self.bad or self.travel<55 or len(self.points)<18:
            raise ValueError('路段太短、越界、倒挡或车位跳变，未写入')
        path=Path(self.points,closed,self.track,self.layout)
        if np.max(path.curve_abs)>.36:
            raise ValueError('轨迹有急剧折返，未写入')
        import datetime
        dst=folder/'roads'/key(self.track+'\0'+self.layout)/(datetime.datetime.now().strftime('%Y%m%d-%H%M%S-%f')+'.npz')
        dst.parent.mkdir(parents=True,exist_ok=True)
        with dst.with_suffix('.tmp').open('wb') as out:
            np.savez_compressed(out,track=self.track,layout=self.layout,xyz=self.points,closed=closed)
        os.replace(dst.with_suffix('.tmp'),dst)
        return path
