"""Create a new, unapplied EVO input preset. All discovery is read-only."""
import ctypes as c
from ctypes import wintypes as w
import math
import os
from pathlib import Path
import struct
import uuid


NAME = "Atlas Solo 013.settingspreset"
_BAD = "EVO 输入配置不完整或版本不兼容，请在游戏中保存输入设置并退出后重试。"


def _kernel():
    if os.name != "nt":
        raise RuntimeError("只有 Windows 支持自动生成预设。")
    return c.WinDLL("kernel32.dll", use_last_error=True, winmode=0x800)


def _game_closed():
    class Entry(c.Structure):
        _fields_ = [("size", w.DWORD), ("usage", w.DWORD), ("pid", w.DWORD),
                    ("heap", c.c_size_t), ("module", w.DWORD), ("threads", w.DWORD),
                    ("parent", w.DWORD), ("priority", w.LONG), ("flags", w.DWORD),
                    ("exe", w.WCHAR * 260)]

    k = _kernel()
    k.CreateToolhelp32Snapshot.argtypes = [w.DWORD, w.DWORD]
    k.CreateToolhelp32Snapshot.restype = w.HANDLE
    k.Process32FirstW.argtypes = k.Process32NextW.argtypes = [w.HANDLE, c.POINTER(Entry)]
    k.CloseHandle.argtypes = [w.HANDLE]
    snapshot = k.CreateToolhelp32Snapshot(2, 0)
    error = "无法确认游戏已退出，未生成预设。"
    if not snapshot or snapshot == w.HANDLE(-1).value:
        raise RuntimeError(error)
    try:
        row = Entry()
        row.size = c.sizeof(row)
        if not k.Process32FirstW(snapshot, c.byref(row)):
            raise RuntimeError(error)
        while True:
            if row.exe.casefold() == "assettocorsaevo.exe":
                raise RuntimeError("请先完整退出神力科莎 EVO，再生成预设。")
            if not k.Process32NextW(snapshot, c.byref(row)):
                if c.get_last_error() != 18:  # ERROR_NO_MORE_FILES
                    raise RuntimeError(error)
                break
    finally:
        k.CloseHandle(snapshot)


def _attached():
    # DIDEVICEINSTANCEW and IID_IDirectInput8W. Device GUIDs come from EnumDevices.
    class Guid(c.Structure):
        _fields_ = [("raw", c.c_ubyte * 16)]

    class Device(c.Structure):
        _fields_ = [("size", w.DWORD), ("instance", Guid), ("product", Guid),
                    ("kind", w.DWORD), ("iname", w.WCHAR * 260), ("pname", w.WCHAR * 260),
                    ("ff", Guid), ("page", w.WORD), ("usage", w.WORD)]

    k = _kernel()
    k.GetModuleHandleW.argtypes = [w.LPCWSTR]
    k.GetModuleHandleW.restype = w.HMODULE
    api = c.WinDLL("dinput8.dll", winmode=0x800)
    iid = Guid.from_buffer_copy(uuid.UUID("bf798031-483a-4da2-aa99-5d64ed369700").bytes_le)
    obj = c.c_void_p()
    api.DirectInput8Create.argtypes = [w.HMODULE, w.DWORD, c.POINTER(Guid),
                                       c.POINTER(c.c_void_p), c.c_void_p]
    if api.DirectInput8Create(k.GetModuleHandleW(None), 0x800, c.byref(iid), c.byref(obj), None):
        raise RuntimeError("无法打开 DirectInput，未生成预设。")
    table = c.cast(obj, c.POINTER(c.POINTER(c.c_void_p)))[0]
    callback = c.WINFUNCTYPE(w.BOOL, c.POINTER(Device), c.c_void_p)
    devices = []

    @callback
    def visit(info, _):
        try:
            d = info.contents
            devices.append((d.pname, d.iname, bytes(d.instance.raw), bytes(d.product.raw)))
        except Exception:
            devices.append(None)
            return 0
        return 1

    try:
        enum = c.WINFUNCTYPE(c.c_long, c.c_void_p, w.DWORD, callback, c.c_void_p, w.DWORD)
        if enum(table[4])(obj, 4, visit, None, 1) or None in devices:  # GAMECTRL, ATTACHEDONLY
            raise RuntimeError("读取已连接设备失败，未生成预设。")
    finally:
        c.WINFUNCTYPE(w.ULONG, c.c_void_p)(table[2])(obj)
    return devices


def _one_device():
    rows = [d for d in _attached() if "vjoy" in (d[0] + " " + d[1]).casefold()]
    if not rows:
        raise RuntimeError("未找到 vJoy，请先安装驱动并启用设备 1。")
    if len(rows) != 1 or rows[0][0].casefold() != "vjoy device":
        raise RuntimeError("无法唯一识别 vJoy，请仅启用一个 vJoy Device。")
    name, _, inst, prod = rows[0]
    if not any(inst) or not any(prod) or inst == prod:
        raise RuntimeError("vJoy 设备标识异常，请检查驱动。")
    return (name, *("{" + str(uuid.UUID(bytes_le=b)).upper() + "}" for b in (inst, prod)))


def _varint(value):
    value &= (1 << 64) - 1
    out = bytearray()
    while value > 127:
        out.append((value & 127) | 128)
        value >>= 7
    out.append(value)
    return bytes(out)


def _read_int(data, at):
    value = 0
    for shift in range(0, 70, 7):
        if at >= len(data):
            raise ValueError
        b = data[at]
        at += 1
        if shift == 63 and b > 1:
            raise ValueError
        value |= (b & 127) << shift
        if b < 128:
            return value, at
    raise ValueError


def _number(field, n):
    return _varint(field << 3) + _varint(n) if n else b""


def _block(field, payload):
    return _varint((field << 3) | 2) + _varint(len(payload)) + payload


def _fields(data, allowed, repeated=()):
    at = 0
    seen = set()
    while at < len(data):
        start = at
        tag, at = _read_int(data, at)
        field, wire = divmod(tag, 8)
        if allowed.get(field) != wire or (field in seen and field not in repeated):
            raise ValueError
        seen.add(field)
        if wire == 0:
            value, at = _read_int(data, at)
        else:
            n = 4
            if wire == 2:
                n, at = _read_int(data, at)
            if n > len(data) - at:
                raise ValueError
            value = data[at:at + n]
            at += n
            if wire == 5 and not math.isfinite(struct.unpack("<f", value)[0]):
                raise ValueError
        yield field, value, data[start:at]


def _packed(data):
    at = 0
    while at < len(data):
        value, at = _read_int(data, at)
        if value > 0xffffffff:
            raise ValueError


def _command(data, keyboard=False):
    found = False
    for field, value, _ in _fields(data, {1: 2, 2: 0, 3: 2 if keyboard else 0}, (3,) if keyboard else ()):
        if field == 1:
            list(_fields(value, {1: 0, 2: 0, 3: 0, 4: 0, 5: 0}))
            found = True
        if keyboard and field == 3:
            _packed(value)
    if not found:
        raise ValueError


def _virtual_device(device):
    name, inst, product = device
    controller = _block(1, name.encode()) + _block(2, inst.encode()) + _block(5, product.encode())
    mapping = _block(1, controller)
    for index in (0, 1):
        action = (_number(1, 110) + _number(2, 1) + _number(3, index + 1)
                  + _number(4, -1) + _number(5, 110))
        mapping += _block(2, _block(1, action) + _number(2, index))
    for index in range(4):
        # DirectInput X is steering. Y, Z and Rx are inverted sliders in EVO.
        settings = struct.pack("<BfBf", 21, 1.0, 29, 1.0)
        if index:
            settings += _number(5, 1) + _number(6, 1)
        axis = _number(1, index) + _number(2, index) + _block(3, settings) + _number(4, index)
        mapping += _block(3, axis)
    return _block(1, mapping)


def _physical(data, device):
    keep = bytearray()
    for _, record, raw in _fields(data, {1: 2}, (1,)):
        parts = list(_fields(record, {1: 2, 2: 2, 3: 2, 4: 2}, (2, 3, 4)))
        for kind, item, _ in parts:
            if kind == 2:
                _command(item)
            elif kind == 3:
                for k, val, _ in _fields(item, {1: 0, 2: 0, 3: 2, 4: 0}):
                    if k == 3:
                        list(_fields(val, {1: 5, 2: 5, 3: 5, 4: 5, 5: 0, 6: 0, 7: 0}))
            elif kind == 4:
                _packed(item)
        controller = next(v for k, v, _ in parts if k == 1)
        meta = {k: v for k, v, _ in _fields(controller, {1: 2, 2: 2, 4: 0, 5: 2})}
        name = meta[1].decode().casefold()
        guid = meta[2].decode().upper()
        if not name or not guid:
            raise ValueError
        if name == "vjoy device":
            continue
        if "vjoy" in name or guid == device[1]:
            raise RuntimeError("已有设备与 vJoy 标识冲突，未生成预设。")
        keep.extend(raw)
    return bytes(keep)


def _preset(devices, keyboard, settings, device):
    kb = list(_fields(keyboard, {1: 2, 2: 2, 3: 2}, (1, 2)))
    cfg = {k: v for k, v, _ in _fields(settings, {2: 2, 4: 2, 5: 2, 6: 0})}
    if not kb or cfg.get(6) != 4 or not cfg.get(2):
        raise ValueError
    for kind, item, _ in kb:
        if kind == 1:
            _packed(item)
        elif kind == 2:
            _command(item, keyboard=True)
        else:
            list(_fields(item, {1: 0, 3: 5, 4: 5, 5: 5, 6: 5, 7: 5, 8: 5}))
    list(_fields(cfg[2], {1: 5, 2: 5, 3: 5, 5: 5, 6: 5, 7: 5, 9: 0, 10: 5,
                          11: 5, 12: 5, 13: 5, 14: 0, 15: 0, 16: 0, 17: 5}))
    list(_fields(cfg.get(4, b""), {1: 5, 2: 5, 3: 5, 4: 5, 5: 5}))
    list(_fields(cfg.get(5, b""), {1: 5}))
    inputs = _physical(devices, device) + _virtual_device(device)
    body = _block(1, inputs) + _block(2, keyboard) + _block(50, settings)
    return _block(2, _block(1, b"type.googleapis.com/InputConfiguration") + _block(2, body))


def _create(root):
    _game_closed()
    folder = root / "Input"
    target = folder / NAME
    if any(p.is_symlink() or p.is_junction() for p in (root, folder, target)):
        raise RuntimeError("输入目录或预设存在链接，已停止。")
    if target.exists():
        raise FileExistsError
    device = _one_device()
    blobs = []
    for file in ("input_devices.inputdeviceconfiguration", "input_keyboard.keyboardinputconfiguration",
                 "input_settings.inputsettings"):
        path = root / file
        if path.is_symlink() or not path.is_file():
            raise RuntimeError(_BAD)
        with path.open("rb") as f:
            data = f.read(1048577)
        if not data or len(data) > 1048576:
            raise RuntimeError(_BAD)
        blobs.append(data)
    preset = _preset(*blobs, device)
    _game_closed()
    if _one_device() != device:
        raise RuntimeError("vJoy 设备已变更，请重新生成。")
    _game_closed()
    folder.mkdir(exist_ok=True)
    stream = target.open("xb")
    try:
        with stream:
            stream.write(preset)
            stream.flush()
            os.fsync(stream.fileno())
    except OSError:
        target.unlink(missing_ok=True)
        raise
    return str(target)


def create_profile() -> str:
    """Return the new file path. Never activate a preset or write current input settings."""
    try:
        return _create(Path.home() / "Saved Games" / "ACE")
    except FileExistsError:
        raise RuntimeError("Atlas Solo 013 预设已存在，为保护原文件未覆盖。") from None
    except (ValueError, KeyError, StopIteration, TypeError):
        raise RuntimeError(_BAD) from None
    except OSError:
        raise RuntimeError("无法读取系统设备或创建新预设，请检查驱动与目录权限。") from None
