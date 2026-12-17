"""Read-only, dry, 90% pace simulation baselines for closed circuits.

Use the unmodified main Path for lookup. No game, driver history, calibration
or network is opened here. Every returned list belongs to the caller.
"""
from functools import lru_cache
from pathlib import Path
import hashlib
import json
import math
import sys
import numpy as np


FORMAT='evo-starter-0.13.1'
SEGMENTS=64


def fingerprint(path):
    """Digest the canonical main line at decimetre precision."""
    if not np.isfinite(path.xyz).all():
        raise ValueError('nonfinite geometry')
    return hashlib.sha256(np.rint(path.xyz*10.).astype('<i4').tobytes()).hexdigest()[:24]


def _valid(doc):
    return (isinstance(doc,dict) and doc.get('format')==FORMAT and
            doc.get('source')=='model-only' and doc.get('pace')==.90 and
            doc.get('wet') is False and doc.get('hz')==20 and
            doc.get('segments')==SEGMENTS and isinstance(doc.get('tracks'),dict))


@lru_cache(maxsize=1)
def _load():
    file=Path(__file__).with_name('starter.json')
    if getattr(sys,'frozen',False) and not file.is_file():
        file=Path(sys.executable).with_name('starter.json')
    try:
        if file.stat().st_size>8*1024*1024:
            return {}
        doc=json.loads(file.read_text(encoding='utf-8'))
        return doc['tracks'] if _valid(doc) else {}
    except (OSError,ValueError,RecursionError):
        return {}


def _series(seq,low,high):
    return (isinstance(seq,list) and len(seq)==SEGMENTS and
            all(type(v) is int and low<=v<=high for v in seq))


def lookup(profile,main):
    """Return ms, 64 segment mean speeds (km/h), 64 peak brake percentages
    and optimized (True when the bounded line was chosen). Invalid or absent
    references are treated as unavailable, including pit, road and open lines.
    """
    try:
        if not main.closed or main.pit or main.road or not math.isfinite(main.length):
            return None
        layout=_load()[main.track][main.layout]
        row=layout['cars'][profile.car]
        length=layout['length']
        if (not math.isfinite(length) or length<=0. or abs(main.length-length)>.01 or
                fingerprint(main)!=layout['geometry']):
            return None
        if not (type(row['ms']) is int and 1000<=row['ms']<=3600000 and
                type(row['optimized']) is bool and _series(row['v'],1,430) and
                _series(row['brake'],0,100)):
            return None
        return dict(ms=row['ms'],v=row['v'].copy(),brake=row['brake'].copy(),
                    optimized=row['optimized'])
    except (AttributeError,KeyError,TypeError,ValueError,OverflowError):
        return None
