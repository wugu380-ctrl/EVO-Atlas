"""In-memory route lookup for offline Atlas experiments.

Bind a synthetic snapshot via maps_cache.bind() or set _session_archive to
an object with track_index and lines. No game installation is searched.
"""
from __future__ import annotations
import re
import unicodedata


_session_archive = None


def _archive():
    if _session_archive is None:
        raise FileNotFoundError('请先绑定离线数据。公开版不读取游戏资源。')
    return _session_archive


def _key(s):
    return re.sub('[^a-z0-9]', '', unicodedata.normalize('NFKD', str(s)).lower())


def enumerate_layouts(include_unavailable=False):
    """Supported pairs only by default. Set include_unavailable=True for diagnostics."""
    return [{k:row[k] for k in ('track','layout','length','pit','reason')}
            for _, row in sorted(_archive().track_index.items())
            if include_unavailable or not row['reason']]


def _normalize(index, track, layout):
    tr, la = _key(track), _key(layout)
    if not tr or not la:
        raise ValueError('EVO 赛道身份不完整')
    candidates = set()
    for pair, item in index.items():
        if tr in item['names']:
            if la in item['aliases'] or any(la==tr+alias for alias in item['aliases']):
                candidates.add(pair)
        if la in ('timeattack', 'hotlap', 'hotstint', 'race'):
            if tr==_key(pair[1]) or any(tr==name+_key(pair[1]) for name in item['names']):
                candidates.add(pair)
    if len(candidates)!=1:
        raise ValueError(f'没有唯一匹配的 EVO 布局 {track} / {layout}')
    pair = next(iter(candidates))
    if index[pair]['reason']:
        raise ValueError(index[pair]['reason'])
    return pair


def normalize_layout(track, layout):
    return _normalize(_archive().track_index, track, layout)


def get_line(track, layout, pit=False):
    """Return a shallow copy of a stored route. XYZ coordinates are in metres."""
    snapshot = _archive()
    pair = _normalize(snapshot.track_index, track, layout)
    if pit and not snapshot.track_index[pair]['pit']:
        raise ValueError('未找到该布局的维修区通道')
    try:
        return dict(snapshot.lines[pair + (bool(pit),)])
    except KeyError as exc:
        raise ValueError('离线数据缺少该路线') from exc
