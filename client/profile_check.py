"""Read-only comparison of the saved EVO controls with Atlas Solo 013.

Saved settings can lag behind a running game. This is a hint for the driver,
never evidence of device ownership or a substitute for live control feedback.
"""
from dataclasses import dataclass
from pathlib import Path
from uuid import UUID

from fresh_profile import NAME, _fields, _virtual_device

_ACTIVE = 'input_devices.inputdeviceconfiguration'
_LIMIT = 1024 * 1024


@dataclass(frozen=True)
class Status:
    code: str
    message: str

    @property
    def matched(self):
        return self.code == 'matched'


def _read(path):
    for part in (*reversed(path.parents), path):
        if part.is_symlink() or getattr(part, 'is_junction', lambda: False)():
            raise ValueError
    if not path.is_file():
        path.stat()  # Distinguish absent files from directories or access errors.
        raise ValueError
    with path.open('rb') as stream:
        data = stream.read(_LIMIT + 1)
    if not data or len(data) > _LIMIT:
        raise ValueError
    return data


def _unpack(data, schema):
    return {k: v for k, v, _ in _fields(data, schema)}


def _devices(preset):
    wrapper = _unpack(_unpack(preset, {2: 2})[2], {1: 2, 2: 2})
    if wrapper[1] != b'type.googleapis.com/InputConfiguration':
        raise ValueError
    body = _unpack(wrapper[2], {1: 2, 2: 2, 50: 2})
    if not body.get(2) or not body.get(50):
        raise ValueError
    return body[1]


def _bindings(data):
    """Compare only the virtual device. Physical devices and order may change."""
    found = None
    for _, record, _ in _fields(data, {1: 2}, (1,)):
        parts = list(_fields(record, {1: 2, 2: 2, 3: 2, 4: 2}, (2, 3, 4)))
        meta = _unpack(next(v for k, v, _ in parts if k == 1), {1: 2, 2: 2, 4: 0, 5: 2})
        name = meta[1].decode().strip().casefold()
        if 'vjoy' not in name:
            continue
        if found is not None or name != 'vjoy device':
            raise ValueError
        identity = tuple(UUID(meta[k].decode()) for k in (2, 5))
        if identity[0] == identity[1] or not all(g.int for g in identity):
            raise ValueError
        axes, buttons = {}, {}
        for kind, item, _ in parts:
            if kind == 2:
                command = _unpack(item, {1: 2, 2: 0, 3: 0})
                action = _unpack(command[1], {1: 0, 2: 0, 3: 0, 4: 0, 5: 0})
                if action.get(1) == 110:
                    index = action.get(3, 0)
                    if index in buttons:
                        raise ValueError
                    buttons[index] = (action, command.get(2, 0), command.get(3, 0))
            elif kind == 3:
                axis = _unpack(item, {1: 0, 2: 0, 3: 2, 4: 0})
                index = axis.get(1, 0)
                if index in axes:
                    raise ValueError
                settings = _unpack(axis.get(3, b''), {1: 5, 2: 5, 3: 5, 4: 5, 5: 0, 6: 0, 7: 0})
                axes[index] = (axis.get(2, 0), axis.get(4, 0), settings)
        found = identity, axes, buttons
    return found


def _problem(mapping, label):
    ids, axes, buttons = mapping
    # Use the same model as the preset writer, without discovering any devices.
    _, expected_axes, expected_buttons = _bindings(_virtual_device(('vJoy Device', *map(str, ids))))
    missing = [name for i, name in enumerate(('转向', '油门', '制动', '离合')) if i not in axes]
    missing += [name for i, name in ((1, '升挡'), (2, '降挡')) if i not in buttons]
    if missing:
        return Status('missing_bindings', label + '缺少' + '、'.join(missing) + '绑定')
    if axes != expected_axes or buttons != expected_buttons:
        return Status('mismatch', label + '轴或换挡键与 Atlas 要求不一致')
    return None


def check(root=None):
    """Inspect only two local files. No device access, changes or identifiers returned."""
    try:
        folder = Path(root) if root is not None else Path.home() / 'Saved Games' / 'ACE'
        try:
            preset = _read(folder / 'Input' / NAME)
        except FileNotFoundError:
            return Status('missing_preset', '未找到 Atlas Solo 013，请退出 EVO 后生成预设')
        template = _bindings(_devices(preset))
        if template is None:
            return Status('missing_bindings', 'Atlas Solo 013 缺少 vJoy 绑定')
        problem = _problem(template, 'Atlas 预设')
        if problem:
            return problem
        active = _bindings(_read(folder / _ACTIVE))
        if active is None:
            return Status('not_applied', '已保存配置未见 vJoy，请在 EVO 载入 Atlas Solo 013')
        if template[0] != active[0]:
            return Status('mismatch', '已保存的 vJoy 设备与 Atlas 预设不一致')
        return _problem(active, '已保存配置') or Status('matched', '已保存绑定匹配，仍需游戏输入反馈')
    except (OSError, ValueError, KeyError, StopIteration, TypeError):
        return Status('unknown', '暂时无法核对已保存的 EVO 绑定')
