"""Optional three-box warning score trained only on simulated traffic.

Input rows are (seconds, horizontal center, bottom, width), all image values
normalized to the corresponding image dimension. A zero is never clearance.
Keep independent detection, braking, and invalid-frame checks in force.
"""
from functools import lru_cache
import json
import math
from pathlib import Path


MODEL = Path(__file__).with_name('risk_model.json')
FORMAT = 'atlas-synthetic-logit-v1'
NAMES = (
    'width', 'bottom', 'lateral_widths', 'inward_widths_per_s', 'expansion_per_s',
    'bottom_rate', 'expansion_jitter', 'side_jitter', 'in_lane', 'projected_lane',
    'closing_in_lane', 'closing_projected', 'near_in_lane', 'near_projected',
    'entering_lane', 'near_entry', 'moving_away', 'expansion_both_steps',
)


def _clip(x, low, high):
    return min(high, max(low, x))


def features(history):
    """Shared training/inference transform. Mirroring left/right preserves scores."""
    try:
        rows = tuple(history)[-3:]
        if len(rows) != 3:
            return None
        data = []
        for t, x, y, w in rows:
            if not (math.isfinite(t) and 0. <= y <= 1. and 0. < w <= 1.
                    and w*.5-1e-9 <= x <= 1.-w*.5+1e-9):
                return None
            data.append((float(t),float(x),float(y),float(w)))
        (ta, xa, ya, wa), (tb, xb, yb, wb), (tc, xc, yc, wc) = data
        dt, left, right = tc-ta, tb-ta, tc-tb
        if not (.10-1e-9 <= dt <= .40+1e-9 and .025-1e-9 <= min(left,right)
                and max(left,right) <= .28+1e-9):
            return None
        if min(wa,wb,wc) < .005:
            return None
    except (ValueError, TypeError, OverflowError):
        return None

    # Normalizing by apparent vehicle width largely cancels perspective.
    # Use the same side in all frames to allow for crossing the image center.
    side = 1. if (xa-.5 or xb-.5 or xc-.5)>=0. else -1.
    a, b, c = (side*(x-.5)/w for x,w in ((xa,wa),(xb,wb),(xc,wc)))
    inward = _clip((a-c)/dt,-3.,3.)
    expansion = _clip((wc/wa-1.)/dt,-1.5,2.)
    g1, g2 = (wb/wa-1.)/left, (wc/wb-1.)/right
    lateral = min(4.,abs(c))
    projected = min(lateral, max(0., lateral-1.1*inward)) if c>=0. else lateral
    current = _clip(1.55-lateral,0.,1.)
    future = _clip(1.55-projected,0.,1.)
    entry = future-current
    near = min(3.,wc/.08)
    return (
        near, _clip((yc-.44)*6.,-1.,3.), lateral, inward, expansion,
        _clip((yc-ya)/dt*5.,-2.,2.), min(2.,abs(g1-g2)),
        min(3.,abs((a-b)/left-(b-c)/right)), current, future,
        current*expansion, future*expansion, current*near, future*near,
        entry*inward, entry*near, max(0.,-inward), _clip(min(g1,g2),-1.,1.5),
    )


def parameters(doc):
    if (doc['format'] != FORMAT or tuple(doc['features']) != NAMES or
            doc['source'] != 'synthetic' or len(doc['weights']) != len(NAMES)):
        raise ValueError('incompatible synthetic warning model')
    weights = tuple(float(v) for v in doc['weights'])
    bias = float(doc['bias'])
    if any(not math.isfinite(v) or abs(v)>200. for v in (*weights,bias)):
        raise ValueError('invalid synthetic warning coefficients')
    return bias, weights


@lru_cache(maxsize=1)
def _load():
    try:
        return parameters(json.loads(MODEL.read_text(encoding='utf-8')))
    except (OSError, ValueError, KeyError, TypeError, OverflowError):
        return None


def predict(history):
    """Return a 0–1 synthetic warning score, not a real collision probability."""
    values = features(history)
    if values is None:
        return 0.
    model = _load()
    if model is None:
        return 0.
    bias, weights = model
    z = bias + sum(w*x for w,x in zip(weights,values))
    return 1./(1.+math.exp(-_clip(z,-40.,40.)))
