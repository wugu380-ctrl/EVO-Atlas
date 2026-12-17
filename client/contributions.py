"""In-memory summary of one fully observed manual Practice lap.

The caller owns consent. Feed only after local learning is enabled. Reset on
withdrawal, disconnection or a switch to assisted driving. Returning a preview
does not imply permission to publish it. This module has no storage or network.
"""
from __future__ import annotations

import hashlib
import json
import math
import re
import time


def _normal(s):
    return re.sub(r'[\s_-]', '', str(s)).casefold()


def group_id(f, main=None):
    """Hash a fixed list of compatibility fields, never the frame or player ID."""
    if not f or (main is not None and (not main.closed or main.road or main.pit)):
        return None
    track, layout = f.get('track'), f.get('layout')
    fields = (f.get('game_version'), f.get('car'), track, layout)
    if not all(isinstance(s, str) and s.strip() for s in fields):
        return None
    # EVO may not report precipitation. A running wiper alone is not proof of rain.
    rain = f.get('rain')
    weather = 'unknown' if rain is None else 'rain' if rain else 'dry'
    key = ['atlas-lap-v1', *fields, weather, bool(f.get('wiper'))]
    return hashlib.sha256(json.dumps(key, separators=(',', ':')).encode('ascii')).hexdigest()


class _Lap:
    def __init__(self, xyz, lap, last, mapped):
        self.lap, self.last = lap, last
        self.first = self.anchor = xyz
        self.points = [xyz] if mapped else None
        self.travel = self.predicted = 0.
        self.driven = False
        self.totals = [[0., 0., 0.] for _ in range(64)]
        self.counts = [0]*64
        self.timer = 0
        self.speed = 0.

    def add(self, f, xyz):
        step = math.dist(self.anchor, xyz)
        if step >= .95:
            self.travel += step
            self.anchor = xyz
            if self.travel > 300_000:
                raise ValueError('lap too long')
            if self.points is not None:
                self.points.append(xyz)
        self.driven |= f['gear'] > 0 and f['speed'] > 5
        # A graphics packet just past the line may still carry the prior timer.
        if f['progress'] < .04 and f['lap_ms']+100 < self.timer:
            self.timer = 0
            self.predicted = 0.
        if f['lap_ms'] > self.timer:
            self.predicted += (f['lap_ms']-self.timer)*(self.speed+f['speed'])/7200
        self.speed = f['speed']
        self.timer = max(self.timer, f['lap_ms'])
        # These are equal fractions of lap progress, not of elapsed time.
        i = min(63, int(64*f['progress']))
        row = self.totals[i]
        row[0] += f['speed']
        row[1] += 100*f['gas']
        row[2] += 100*f['brake']
        self.counts[i] += 1

    def preview(self, group, ms, length, main):
        gap = math.dist(self.anchor, self.first)
        measured = self.travel + gap
        if (not all(self.counts) or not self.driven or gap > 16 or
                not .91 <= measured/length <= 1.09 or measured*3600/ms > 480):
            return None
        if main is not None:
            # Optional geometry gate. Never imported by the telemetry-only client.
            from lapbook import _line
            import numpy as np
            _line(np.asarray(self.points, dtype=float), ms, main)
        elif not .88 <= self.predicted/measured <= 1.12:
            return None
        v, throttle, brake = ([round(row[k]/n) for row,n in zip(self.totals,self.counts)]
                              for k in range(3))
        return dict(schema=1, group=group, ms=int(ms), v=v, throttle=throttle,
                    brake=brake, source='manual')


class Sampler:
    """Feed each live frame, including disqualifying frames. Never read old laps."""
    def __init__(self):
        self.reset()

    def reset(self):
        self._uid = self._prev = self._lap = self._pending = None

    def feed(self, f, main=None, assisted=False):
        try:
            if (assisted or not f or f.get('assisted') or f.get('source','evo') != 'evo' or
                    f.get('status', 2) != 2 or f.get('replay') or f.get('traffic') or
                    f.get('active_cars',1) != 1 or f.get('wrong_way') or f.get('in_box') or
                    not 0 <= f['tyres_out'] <= 2 or not 0 <= f['gear'] <= 32 or
                    not 0 <= f['progress'] <= 1 or f['lap'] < 0 or
                    f.get('live') is not True or f.get('solo') is not True or
                    f.get('online') is not False or f.get('ai') is not False or
                    f.get('invalid') is not False or f.get('pit') is not False or
                    f.get('opponents') or not 0 <= f.get('age', 0.) <= .30 or
                    not 0 <= f.get('control_lock_time', 0.) <= .01 or
                    _normal(f['session_name']) not in ('practice', 'freepractice', 'hotlap', 'timeattack') or
                    not f['track'].strip() or not f['layout'].strip() or
                    _normal(f['track'])=='eifel' or _normal(f['layout']) in ('freeroam','touristenfahrten') or
                    not 0 <= f['speed'] <= 550 or not 0 <= f['gas'] <= 1 or
                    not 0 <= f['brake'] <= 1 or not 0 <= f['lap_ms'] <= 86_400_000 or
                    any(type(f[k]) is not int for k in ('lap', 'lap_ms', 'last_ms'))):
                self.reset()
                return None
            group = group_id(f, main)
            length = main.length if main is not None else f['track_length']
            xyz = tuple(float(f[k]) for k in 'xyz')
            if (not group or not 100 <= length <= 250000 or
                    not all(math.isfinite(v) and abs(v) <= 1e6 for v in xyz)):
                self.reset()
                return None
            uid = (main, group, length, f['track'], f['layout'], f.get('player_id'),
                   f.get('slot'), f.get('session'), f['session_name'])
            if uid != self._uid:
                self.reset()
                self._uid = uid
            return self._sample(f, main, group, length, xyz)
        except (AttributeError, KeyError, TypeError, ValueError, OverflowError, FloatingPointError, ImportError):
            self.reset()
        return None

    def _sample(self, f, main, group, length, xyz):
        now = time.monotonic()
        p, lap, timer, last = f['progress'], f['lap'], f['lap_ms'], f['last_ms']
        packets = f.get('packet'), f.get('gpacket')
        prev = self._prev
        self._prev = p, lap, timer, packets, xyz, now
        if prev is None:
            return None
        old_p, old_lap, old_timer, old_packets, old_xyz, then = prev
        crossing = old_p > .96 and p < .04
        delta = p-old_p+int(crossing)
        if (not 0 <= now-then <= 1 or math.dist(old_xyz, xyz) > 14 or
                any(a is not None and b is not None and a < b for a,b in zip(packets,old_packets)) or
                lap-old_lap not in (0,1) or (lap != old_lap and .04 <= p <= .96) or
                not -.002 <= delta <= .08 or delta*length > 35 or
                (not crossing and .04 <= p <= .96 and not -100 <= timer-old_timer <= 1000)):
            self.reset()
            return None
        if packets == old_packets and None not in packets:
            self._prev = prev
            return None
        # The counter may advance just before or just after the position wraps.
        if crossing:
            if self._lap and old_lap in (self._lap.lap, self._lap.lap+1):
                self._pending = self._lap, now
            self._lap = _Lap(xyz, lap, last, main is not None)
        elif self._lap and p < .04 and lap != old_lap:
            self._lap.lap = lap
        if self._lap:
            self._lap.add(f, xyz)
        if self._pending:
            done, stamp = self._pending
            if p >= .04 or now-stamp > 1:
                self._pending = None
            elif (lap == done.lap+1 and 1000 <= last <= 86_400_000 and last != done.last
                  and done.timer > 0 and done.timer-100 <= last <= done.timer+1000):
                self._pending = None
                self._lap.last = last
                return done.preview(group, last, length, main)
        if self._lap and p < .04 and not self._pending:
            # A delayed previous result must never be mistaken for this lap.
            self._lap.last = last
        return None
