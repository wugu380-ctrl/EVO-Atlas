"""Verified local personal lines. No game access, user input or control replay.

Feed every observed frame, including assisted frames. Call reset() when the
stream is interrupted. Only completed manual laps may become route candidates.
"""
from __future__ import annotations

import csv
import hashlib
import json
import math
import os
from pathlib import Path
import tempfile
import time

import numpy as np
from pilot import Path as Route


def _identity(car, track, layout, main):
    if (main is None or main.pit or main.road or not main.closed or
            not all(isinstance(s, str) and s.strip() for s in (car, track, layout))):
        raise ValueError('仅支持已识别的闭合赛道')
    # Match exact telemetry identifiers AND the canonical installed layout.
    fields = [car, track, layout, main.track, main.layout]
    return hashlib.sha256(json.dumps(fields).encode('ascii')).hexdigest()


def _race(f):
    name = str(f.get('session_name', '')).strip().casefold().replace(' ', '')
    return name.startswith(('race', 'quickrace', 'sprintrace', 'endurance', '比赛', '正赛'))


def _line(points, ms, main):
    """Check three-dimensional corridor, direction, winding and continuity."""
    if not 1000 <= ms <= 86_400_000 or not 24 <= len(points) <= 300_000:
        raise ValueError('完整圈采样或用时异常')
    if not np.isfinite(points).all() or np.abs(points).max() > 1e6:
        raise ValueError('坐标异常')
    steps = np.linalg.norm(np.roll(points, -1, axis=0) - points, axis=1)
    if (steps.max() > 16 or not .91 <= steps.sum()/main.length <= 1.09
            or steps.sum()*3600/ms > 480):
        raise ValueError('轨迹里程、速度或闭合间距异常')
    path = Route(points, closed=True, track=main.track, layout=main.layout)
    dist, idx = main.tree.query(path.xyz)
    diff = path.xyz - main.xyz[idx]
    if dist.max() > 18 or np.abs(diff[:, 1]).max() > 4:
        raise ValueError('偏离赛道路面')
    advance = np.diff(np.r_[idx, idx[0]])
    advance = (advance + main.n//2) % main.n - main.n//2
    if (advance.sum() != main.n or advance.min()*main.ds < -4 or
            advance.max()*main.ds > 16 or
            np.cos(path.heading-main.heading[idx]).min() < .55 or
            path.curve_abs.max() > .31):
        raise ValueError('轨迹折返或跨越路段')
    if main.width is not None:
        heading = main.heading[idx]
        lateral = -diff[:, 0]*np.cos(heading) - diff[:, 2]*np.sin(heading)
        path.width = main.width[idx] + np.column_stack((lateral, -lateral))
        credible = (path.width.sum(axis=1) > 4) & (path.width.sum(axis=1) < 35)
        if np.any(path.width[credible] < -1.5):
            raise ValueError('超出已知赛道边界')
    path.personal_ms = ms
    return path


def _digest(key, ms, raw):
    # Detect accidental corruption, swapped files and edits to the time label.
    return hashlib.sha256(f'AtlasLap1/{key}/{ms}/'.encode() + raw).digest()


class LapBook:
    def __init__(self, storage):
        self.folder = Path(storage)/'laps'
        self.last_error = ''
        self.reset()

    def reset(self):
        self._uid = self._prev = self._points = self._pending = None

    def _records(self, key):
        try:
            files = sorted((self.folder/key).glob('[0-9]'*8 + '.lap'))
        except OSError:
            return
        for file in files:
            ms = int(file.stem)
            try:
                with file.open('rb') as src:
                    check = src.read(32)
                    raw = src.read(300_000*24+1)
                if len(raw) % 24 or check != _digest(key, ms, raw):
                    continue
                yield ms, np.frombuffer(raw, dtype='<f8').reshape(-1, 3)
            except (ValueError, OSError):
                continue

    def best(self, car, track, layout, main):
        """Fastest compatible record, trying older records on any bad geometry."""
        try:
            key = _identity(car, track, layout, main)
        except ValueError:
            return None
        for ms, points in self._records(key):
            try:
                return _line(points, ms, main), ms
            except (ValueError, FloatingPointError):
                continue
        return None

    def _commit(self, f, main, points, ms):
        names = f['car'], f['track'], f['layout']
        current = self.best(*names, main)
        if current and ms >= current[1]:
            return None
        pts = np.asarray(points, dtype='<f8')
        _line(pts, ms, main)
        key = _identity(*names, main)
        folder = self.folder/key
        folder.mkdir(parents=True, exist_ok=True)
        raw = pts.tobytes()
        tmp = tempfile.NamedTemporaryFile(dir=folder, delete=False)
        try:
            with tmp:
                tmp.write(_digest(key, ms, raw))
                tmp.write(raw)
            os.replace(tmp.name, folder/f'{ms:08d}.lap')
        finally:
            Path(tmp.name).unlink(missing_ok=True)
        self.last_error = ''
        return ms

    def feed(self, f, main, assisted=False):
        """Returns a new record in milliseconds once, or None. Never writes controls."""
        if (not f or main is None or not main.closed or main.pit or main.road or
                assisted or f.get('assisted') or f.get('source', 'evo') != 'evo' or
                not f.get('live') or not f.get('solo') or f.get('traffic') or
                f.get('online', True) or f.get('ai', True) or f.get('pit', True) or
                f.get('invalid', True) or f.get('wrong_way') or f.get('in_box') or
                f.get('active_cars', 1) != 1 or _race(f)):
            self.reset()
            return None
        try:
            return self._sample(f, main)
        except (OSError, KeyError, TypeError, ValueError, OverflowError, FloatingPointError) as exc:
            self.last_error = str(exc)
            self.reset()
            return None

    def _sample(self, f, main):
        if not 0 <= f['tyres_out'] <= 2 or f['gear'] < 0:
            self.reset()
            return None
        uid = (main, f['car'], f['track'], f['layout'], f.get('player_id'),
               f.get('session'), f.get('session_name'), f.get('slot'))
        if uid != self._uid:
            self.reset()
            _identity(f['car'], f['track'], f['layout'], main)
            self._uid = uid
        xyz = tuple(float(f[k]) for k in ('x', 'y', 'z'))
        p, lap, last = float(f['progress']), int(f['lap']), int(f['last_ms'])
        timer = int(f.get('lap_ms', 0))
        now = time.monotonic()
        if not 0 <= p <= 1 or not all(map(math.isfinite, xyz)) or lap < 0:
            raise ValueError('进度或车位无效')
        previous = self._prev
        self._prev = (p, lap, timer, xyz, now)
        if previous is None:
            return None
        old_p, old_lap, old_timer, old_xyz, then = previous
        crossing = old_p > .96 and p < .04
        if (now-then > 1 or math.dist(old_xyz, xyz) > 14 or
                lap-old_lap not in (0, 1) or
                (lap != old_lap and .04 <= p <= .96) or
                not -.002 <= p-old_p+int(crossing) <= .08 or
                (not crossing and .04 <= p <= .96 and not -100 <= timer-old_timer <= 1000)):
            raise ValueError('采样中断或圈次跳变')
        if crossing:
            if self._points and old_lap in (self._start_lap, self._start_lap+1):
                self._pending = (self._points, self._start_lap+1, old_timer, self._start_last, now)
            self._points = [xyz]
            self._start_lap, self._start_last = lap, last
        elif self._points:
            if p < .04 and lap != old_lap:
                self._start_lap = lap
            if math.dist(self._points[-1], xyz) >= .95:
                self._points.append(xyz)
            if len(self._points) > 300_000:
                raise ValueError('圈采样过长')
        # Lap count, timer and graphics position can change on adjacent packets.
        if self._pending:
            points, required, before, prior_last, stamp = self._pending
            if p >= .04 or now-stamp > 1:
                self._pending = None
            elif (lap == required and last > 0 and last != prior_last and
                  (before <= 0 or before-100 <= last <= before+1000)):
                self._pending = None
                self._start_last = last
                try:
                    return self._commit(f, main, points, last)
                except (OSError, ValueError, FloatingPointError) as exc:
                    # One rejected lap must not consume the next clean start.
                    self.last_error = str(exc)
        return None

    def import_csv(self, path, main):
        """Explicitly import a trusted *manual* EVO export. Returns new best ms.

        Do not infer missing flags. Legacy automated session logs, incomplete
        Pitwall logs and simulated CSVs are intentionally insufficient.
        """
        boolean = 'live solo online ai pit invalid wrong_way assisted'.split()
        integer = 'lap last_ms lap_ms gear tyres_out'.split()
        number = 'x y z progress'.split()
        required = set(boolean + integer + number + 'car track layout source session_name'.split())
        reader = LapBook(self.folder.parent)
        saved = None
        car = None
        with Path(path).open(encoding='utf-8-sig', newline='') as src:
            rows = csv.DictReader(src)
            if not required.issubset(rows.fieldnames or ()) or len(rows.fieldnames) != len(set(rows.fieldnames)):
                raise ValueError('CSV 缺少可核验的手动驾驶、身份、有效圈或时间字段')
            for row in rows:
                if None in row or None in row.values():
                    raise ValueError('CSV 行字段数量不一致')
                if car is None:
                    car = row['car']
                if row['car'] != car or not car.strip():
                    raise ValueError('CSV 车辆身份不一致')
                for k in boolean:
                    if row[k] not in ('0', '1', 'True', 'False'):
                        raise ValueError('CSV 驾驶状态不明')
                    row[k] = row[k] in ('1', 'True')
                if row.get('confirmed') in ('1', 'True'):
                    row['assisted'] = True
                for k in integer:
                    row[k] = int(row[k])
                for k in number:
                    row[k] = float(row[k])
                if (row['track'], row['layout']) != (main.track, main.layout):
                    raise ValueError('CSV 布局与所选赛道不一致')
                saved = reader.feed(row, main, row['assisted']) or saved
        self.last_error = reader.last_error
        return saved
