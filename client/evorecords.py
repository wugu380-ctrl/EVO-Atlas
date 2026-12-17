"""Read-only local EVO solo Practice results. A time is never a driving line.

These summaries cannot establish the player's identity or who operated the
controls. Display only as 本机单人练习历史最佳, separate from verified manual lines.
"""
from __future__ import annotations

from functools import lru_cache
import json
import os
from pathlib import Path
import re

import cardata
import trackdata


def _milliseconds(value):
    if not isinstance(value, str):
        return None
    match = re.fullmatch(r'([0-9]{1,3}):([0-5][0-9])\.([0-9]{3})', value.strip())
    if not match:
        return None
    minutes, seconds, ms = map(int, match.groups())
    result = (60*minutes + seconds)*1000 + ms
    return result if result > 0 else None


def _name(value):
    return value.strip() if isinstance(value, str) else ''


def _linked(path):
    return path.is_symlink() or (hasattr(path, 'is_junction') and path.is_junction())


def _results(root):
    """Yield only three matching fields and a time. Do not retain player info."""
    root = root.absolute()
    for part in (*reversed(root.parents), root):
        if _linked(part):
            return
    for file in root.glob('*.sessionresults.json'):
        try:
            if '_mp_' in file.name.casefold() or _linked(file) or not file.is_file():
                continue
            with file.open('rb') as src:
                raw = src.read(1_048_577)
            if len(raw) > 1_048_576:
                continue
            result = json.loads(raw.decode('utf-8-sig'))
            if (not isinstance(result, dict) or
                    _name(result.get('session')).casefold() != 'practice' or
                    result.get('online') or result.get('multiplayer')):
                continue
            drivers = result.get('drivers')
            if not isinstance(drivers, list) or len(drivers) != 1:
                continue
            d = drivers[0]
            # EVO also saves is_current_driver=false in local solo summaries.
            if not isinstance(d, dict) or d.get('has_best_lap') is not True:
                continue
            laps = d.get('laps', 1)
            if type(laps) is not int or laps <= 0:
                continue
            ms = _milliseconds(d.get('best_lap'))
            car, track, layout = (_name(d.get('car_name')), _name(result.get('track')),
                                  _name(result.get('layout')))
            if ms and car and track and layout:
                yield car, track, layout, ms
        except (ValueError, OSError, RecursionError):
            continue


def best_time(car: str, track: str, layout: str, folder=None) -> int | None:
    """Return the local Practice best in ms, or None. Call on session change.

    Use the already-bound Atlas snapshot or the explicitly selected local
    cache for aliases. Without an index only exact names match. Never invoke
    Steam discovery, open game packages or read controls for this lookup.
    """
    car, track, layout = map(_name, (car, track, layout))
    if not (car and track and layout):
        return None
    indexed = (trackdata._session_archive is not None or
               os.environ.get('EVO_ATLAS_CACHE') == '1')

    @lru_cache(maxsize=128)
    def course(t, l):
        if indexed:
            try:
                return ('index', *trackdata.normalize_layout(t, l))
            except (OSError, ValueError, LookupError):
                pass
        return 'literal', t, l

    @lru_cache(maxsize=128)
    def model(name):
        if indexed:
            try:
                item = cardata.find(name)
                if item:
                    return 'id', item.id
            except (OSError, ValueError, LookupError):
                pass
        return 'literal', name

    wanted = course(track, layout), model(car)
    try:
        root = Path(folder) if folder is not None else Path.home()/'Saved Games'/'ACE'/'Results'
        return min((ms for c, t, l, ms in _results(root)
                    if course(t, l) == wanted[0] and model(c) == wanted[1]), default=None)
    except (OSError, ValueError, TypeError, RuntimeError):
        return None
