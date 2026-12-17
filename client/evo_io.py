"""Assetto Corsa EVO local game I/O. No DLL loads, mappings or input on import.

EVO Shared Memory Documentation (public physics, graphics and static layouts):
https://steamcommunity.com/sharedfiles/filedetails/?id=3707421508
Offsets follow the v1 ABI and the local Pitwall telemetry archive reader.
World axes are X/Y/Z metres. Heading in radians is atan2(-dx, dz), positive
right, zero along +Z. Gear R=-1, N=0. Steering -1 left, +1 right. Speed km/h.

Wheel uses the four axes and two paddles shared by the user's active bindings
and EVO Pilot 272 presets (the extra buttons are optional). Instantiate explicitly
when taking control. Always close in a finally block, even with the watchdog.
"""

import ctypes as ct
from collections import deque
from ctypes import wintypes as wt
from functools import lru_cache
import math
import os
from pathlib import Path
import struct
import threading
import time


@lru_cache(maxsize=1)
def _windows():
    if os.name != "nt":
        raise OSError("EVO 实时接口仅支持 Windows")
    k = ct.WinDLL("kernel32", use_last_error=True)
    u = ct.WinDLL("user32", use_last_error=True)
    for dll, name, result, args in (
        (k, "OpenFileMappingW", wt.HANDLE, [wt.DWORD, wt.BOOL, wt.LPCWSTR]),
        (k, "MapViewOfFile", ct.c_void_p, [wt.HANDLE, wt.DWORD, wt.DWORD, wt.DWORD, ct.c_size_t]),
        (k, "UnmapViewOfFile", wt.BOOL, [ct.c_void_p]),
        (k, "CloseHandle", wt.BOOL, [wt.HANDLE]),
        (k, "CreateMutexW", wt.HANDLE, [ct.c_void_p, wt.BOOL, wt.LPCWSTR]),
        (k, "OpenProcess", wt.HANDLE, [wt.DWORD, wt.BOOL, wt.DWORD]),
        (k, "QueryFullProcessImageNameW", wt.BOOL, [wt.HANDLE, wt.DWORD, wt.LPWSTR, wt.LPDWORD]),
        (u, "GetForegroundWindow", wt.HWND, []),
        (u, "GetWindowThreadProcessId", wt.DWORD, [wt.HWND, wt.LPDWORD]),
        (u, "GetAsyncKeyState", ct.c_short, [ct.c_int]),
    ):
        fn = getattr(dll, name)
        fn.argtypes, fn.restype = args, result
    return k, u


def key_down(vk: int) -> bool:
    """Read the held bit only. Does not register or inject a hotkey."""
    return os.name == "nt" and bool(_windows()[1].GetAsyncKeyState(vk) & 0x8000)


def game_foreground() -> bool:
    """Check the actual executable without activating or restoring any window."""
    if os.name != "nt":
        return False
    k, u = _windows()
    h = u.GetForegroundWindow()
    pid = wt.DWORD()
    if not h or not u.GetWindowThreadProcessId(h, ct.byref(pid)):
        return False
    proc = k.OpenProcess(0x1000, False, pid.value)  # PROCESS_QUERY_LIMITED_INFORMATION
    if not proc:
        return False
    try:
        name = ct.create_unicode_buffer(32768)
        length = wt.DWORD(len(name))
        if not k.QueryFullProcessImageNameW(proc, 0, name, ct.byref(length)):
            return False
        return Path(name.value).name.casefold() == "assettocorsaevo.exe" and h == u.GetForegroundWindow()
    finally:
        k.CloseHandle(proc)


def _text(buf, at, length=33):
    # Reject invalid identifiers instead of merging two different layout names.
    return bytes(buf[at:at + length]).split(b"\0", 1)[0].decode("utf-8").strip()


def _int(buf, at):
    return struct.unpack_from("<i", buf, at)[0]


def _float(buf, at):
    return struct.unpack_from("<f", buf, at)[0]


def _wheelbase(p):
    """Estimate front/rear axle separation from credible contact patches only."""
    fl, fr, rl, rr = (struct.unpack_from("<3f", p, 420 + i * 12) for i in range(4))
    left, right = math.dist(fl, rl), math.dist(fr, rr)
    if (not 1.5 < left < 4.8 or not 1.5 < right < 4.8 or abs(left - right) > .3
            or not .85 < math.dist(fl, fr) < 2.8 or not .85 < math.dist(rl, rr) < 2.8):
        return None
    base = .5 * math.dist([a + b for a, b in zip(fl, fr)], [a + b for a, b in zip(rl, rr)])
    return base if 1.5 < base < 4.8 else None


_NO_TABLE = "多车场次缺少车辆 ID 表"


def _opponent(key, slot, xyz):
    return dict(id=key, slot=slot, x=xyz[0], y=xyz[1], z=xyz[2], speed=None,
                velocity=None, yaw=None, age=0., id_source="uid" if key > 0 else "slot")


def _positions(g, player, focus, online):
    """Verify a local player and all populated slots in the same graphics packet.

    Older solo pages end after use_single_compound. Extended pages append a
    parallel uint64_t[60][2] table, starting at byte 3940 with 4-byte packing.
    A nonzero focused UID alone does not map any car to a multiplayer slot.
    Reference for the extended layout:
    https://github.com/albertowd/live-telemetry-evo/blob/develop/src/live_telemetry_evo/sources/ac_evo.py
    """
    count = g[3852]
    if online:
        return None, [], "联机场次不接管"
    if not 1 <= count <= 60:
        return None, [], "未确认出场车辆数量"
    if not any(player) or player != focus:
        return None, [], "未确认当前视角为玩家车辆"
    if len(g) < 4900 or not any(g[3940:4900]):
        if count == 1:
            return 0, [], ""
        return None, [], _NO_TABLE
    table = [(idx, key) for idx, key in enumerate(struct.iter_unpack("<2Q", g[3940:4900]))
             if any(key)]
    matches = [idx for idx, key in table if key == player]
    if len(matches) > 1:
        raise ValueError("EVO 玩家车位重复")
    if len(matches) != 1 or len(table) != count or len(set(key for _, key in table)) != count:
        return None, [], "车辆 ID 与车位未能逐一对应"
    opponents = []
    for idx, key in table:
        if key == player:
            continue
        x, y, z = struct.unpack_from("<3f", g, 3124 + idx * 12)
        if not all(math.isfinite(xi) for xi in (x, y, z)) or not (x or y or z):
            return None, [], "对手车位未就绪"
        opponents.append(_opponent(key[0] | (key[1] << 64), idx, (x, y, z)))
    return matches[0], opponents, ""


def _decode(p, g, s):
    packet, gas, brake, fuel, gear, rpm, steer, speed = struct.unpack_from("<ifffiiff", p)
    velocity = struct.unpack_from("<3f", p, 32)
    yaw = _float(p, 208)
    ratios = struct.unpack_from("<4f", p, 640)
    tyres_out, ai = _int(p, 244), bool(_int(p, 416))
    max_rpm, max_gear = _int(p, 588), _int(g, 2412)
    progress, length, lock = _float(g, 1244), _float(s, 204), _float(g, 1256)
    if (not all(math.isfinite(x) for x in (speed, yaw, fuel, progress, lock, *velocity, *ratios))
            or abs(speed) > 800 or not 0 <= gear <= 33 or not 0 <= rpm <= 100000
            or not 0 <= tyres_out <= 4 or not -1.01 <= steer <= 1.01
            or not -.01 <= gas <= 1.01 or not -.01 <= brake <= 1.01):
        raise ValueError("EVO 遥测字段越界或缺失")
    gpacket, status = struct.unpack_from("<ii", g)
    focus = struct.unpack_from("<2Q", g, 8)
    player = struct.unpack_from("<2Q", g, 24)
    car, track, layout = _text(g, 3086), _text(s, 136), _text(s, 169)
    slot, opponents, reason = _positions(g, player, focus, s[86])
    solo = slot is not None and g[3852] == 1
    traffic = slot is not None and g[3852] > 1
    x, y, z = struct.unpack_from("<3f", g, 3124 + 12 * slot) if slot is not None else (None, None, None)
    if slot is not None and (not all(map(math.isfinite, (x, y, z))) or (traffic and not (x or y or z))):
        raise ValueError("EVO 玩家坐标无效")
    return dict(
        car=car, track=track, layout=layout, packet=packet, gpacket=gpacket,
        player_id=player, slot=slot, status=status, solo=solo, ai=ai, online=bool(s[86]),
        traffic=traffic, traffic_error=reason, opponents=opponents,
        slot_source=("solo" if solo and (len(g)<4900 or not any(g[3940:4900]))
                     else "uid" if slot is not None else None), contact_frames=0,
        control_lock_time=lock, phase=_text(g, 2476), session_lap=_int(g, 2548),
        flag=_int(g, 2404), global_flag=_int(g, 2408), rank=_int(g, 2388),
        total_drivers=_int(g, 2392), total_laps=_int(g, 2544),
        active_cars=g[3852], session=_int(s, 32), session_name=_text(s, 36),
        sm_version=_text(s, 0, 15), game_version=_text(s, 15, 15),
        track_length=length if math.isfinite(length) and length > 0 else None,
        x=x, y=y, z=z, yaw=yaw, velocity=velocity, speed=speed, progress=progress,
        gear=gear - 1, rpm=rpm, max_rpm=max_rpm if 0 < max_rpm <= 100000 else 0,
        max_gear=max_gear if 0 < max_gear <= 32 else 0, gas=gas, brake=brake, steer=steer,
        shift_up=bool(g[43]), shift_down=bool(g[44]), rpm_limiter=bool(g[42]),
        auto_gear=bool(g[3864]), auto_clutch=bool(g[3866]), engine_type=_int(g, 2416),
        engine_running=bool(g[50]), fuel=fuel, pit=bool(g[3119] or g[3120]),
        in_box=bool(g[3119]), limiter=bool(g[1910]), wrong_way=bool(g[52]),
        tyres_out=tyres_out, lap=_int(g, 2384), invalid=bool(g[2849]),
        lap_ms=_int(g, 188), last_ms=_int(g, 2396), best_ms=_int(g, 2400),
        wheelbase=_wheelbase(p), steer_degrees=_int(g, 156), steer_lock=None,
        slip_ratio=ratios, slip=max(map(abs, ratios)), tc_active=bool(g[45]), abs_active=bool(g[46]),
        # Initial grip is an enum, not a live coefficient. Neither wiper state
        # nor rain lights prove rain. Preserve unknown values explicitly.
        starting_grip=_int(s, 72), wiper=max(0, struct.unpack_from("<b", g, 1491)[0]),
        grip=None, rain=None,
    )


def _contact_candidate(p, g, data):
    """Prove one spatial association, without choosing the nearest slot by rank.

    Physics gives contact points in FL, FR, RL, RR order. The local player
    must already be the focused car. Validate all geometry against its heading.
    The graphics position may be slightly above the road and at a different
    timestamp from physics. A second candidate in the wider envelope vetoes
    the association, even when it is farther from the axle midpoint.
    """
    if not data["wheelbase"]:
        raise ValueError("未获得有效四轮接地点")
    wheels = [struct.unpack_from("<3f", p, 420 + 12*i) for i in range(4)]
    sn, cs = math.sin(data["yaw"]), math.cos(data["yaw"])
    middle = tuple(sum(v)/4 for v in zip(*wheels))

    def local(point):
        dx, dy, dz = (v-c for v, c in zip(point, middle))
        return -sn*dx + cs*dz, -cs*dx - sn*dz, dy

    fl, fr, rl, rr = map(local, wheels)
    wheelbase = data["wheelbase"]
    # Require two separate axles pointing forward, plausible widths and a
    # coherent contact plane. Reject reversed, missing and deformed corners.
    for front, rear in ((fl, rl), (fr, rr)):
        if (front[0] - rear[0] < .92*wheelbase or abs(front[1]-rear[1]) > .32
                or abs(front[2]-rear[2]) > wheelbase*.36):
            raise ValueError("前后轴方向与车头不符")
    for left, right in ((fl, fr), (rl, rr)):
        if (not .85 < right[1]-left[1] < 2.75 or abs(left[0]-right[0]) > .26
                or abs(left[2]-right[2]) > .68):
            raise ValueError("轮距或左右轮方向异常")
    positions = [(idx, xyz) for idx, xyz in enumerate(struct.iter_unpack("<3f", g[3124:3844]))
                 if any(xyz)]
    if (len(positions) != data["active_cars"] or
            not all(math.isfinite(xi) for _, xyz in positions for xi in xyz)):
        raise ValueError("可用三维坐标与出场车辆数不符")
    tolerance = min(1.95, .78 + abs(data["speed"]) / 3.6 * .025)
    inside, nearby = [], []
    for slot, xyz in positions:
        along, side, height = local(xyz)
        if abs(along) < tolerance and abs(side) < .60 and -.42 < height < 1.65:
            inside.append((slot, xyz))
        if abs(along) < tolerance + 1. and abs(side) < 1.35 and -.95 < height < 2.:
            nearby.append(slot)
    if len(inside) != 1 or len(nearby) != 1:
        raise ValueError("未找到唯一符合四轮几何的玩家位置")
    return inside[0][0], inside[0][1], middle, positions


class _ContactTrack:
    """Legacy page fallback. Each proof requires ten distinct packet pairs."""

    def __init__(self):
        self.reset()

    def reset(self):
        self.count = 0
        self.key = None
        self.previous = None

    def update(self, p, g, data, now):
        if (data["traffic_error"] != _NO_TABLE or data["status"] != 2 or data["ai"]
                or data["online"] or not data["car"] or not data["track"]):
            self.reset()
            return
        try:
            slot, xyz, center, positions = _contact_candidate(p, g, data)
        except ValueError as exc:
            self.reset()
            data["traffic_error"] = str(exc)
            return
        ident = (data["player_id"], data["track"], data["layout"], data["car"],
                 data["session"], data["session_name"], slot, tuple(i for i, _ in positions))
        packet, graphics = data["packet"], data["gpacket"]
        speed = abs(data["speed"])/3.6
        if self.key != ident:
            self.reset()
        if self.previous:
            t, p0, g0, last_xyz, last_center, last_speed, heading = self.previous
            dt = now - t
            dp, dg = (packet - p0) & 0xffffffff, (graphics - g0) & 0xffffffff
            limit = 1.25 + max(speed, last_speed) * dt * 1.40
            if (not 0. <= dt <= .22 or dp >= 0x80000000 or dg >= 0x80000000
                    or math.dist(last_xyz, xyz) > limit
                    or math.dist(last_center, center) > limit
                    or abs(math.remainder(data["yaw"]-heading, math.tau)) > .18 + 3.*dt):
                self.reset()
            elif dp and dg and dt > 0:
                self.previous = None
        if self.previous is None:
            self.count = min(10, self.count + 1)
            self.key = ident
            self.previous = now, packet, graphics, xyz, center, speed, data["yaw"]
        data["contact_frames"] = self.count
        if self.count < 10:
            data["traffic_error"] = f"四轮定位核对中 {self.count}/10"
            return
        # Negative IDs are temporary slot keys, never reported as real UIDs.
        others = [_opponent(-(i + 1), i, point) for i, point in positions if i != slot]
        data.update(slot=slot, slot_source="contacts", traffic=True, traffic_error="",
                    x=xyz[0], y=xyz[1], z=xyz[2], opponents=others)


class _Motion:
    """Per-UID motion from distinct graphics packets using a short linear fit.

    Time is local monotonic capture time. Yaw is direction of travel, not
    body angle. No initial speed, assumed zero or interpolation across resets.
    """

    def __init__(self):
        self.history = {}
        self.packet = None

    def update(self, data, now, age):
        for other in data["opponents"]:
            other["age"] = age
        if not data["traffic"] or data["status"] != 2 or age > .30 or data["ai"]:
            self.history.clear()
            self.packet = None
            return
        new = self.packet != data["gpacket"]
        self.packet = data["gpacket"]
        active = {}
        for other in data["opponents"]:
            key = other["id"]
            points = self.history.get(key)
            if points is None:
                points = deque(maxlen=48)
            active[key] = points
            xyz = other["x"], other["y"], other["z"]
            if new:
                if points:
                    dt = now - points[-1][0]
                    if dt <= 0 or dt > .20 or math.dist(xyz, points[-1][1]) > 2. + 140. * dt:
                        points.clear()
                points.append((now, xyz))
                while len(points) > 1 and now - points[0][0] > .20:
                    points.popleft()
            if len(points) < 3 or points[-1][0] - points[0][0] < .075:
                continue
            mid = sum(t for t, _ in points) / len(points)
            denom = sum((t - mid) ** 2 for t, _ in points)
            if denom < 1e-6:
                continue
            v = tuple(sum((t-mid)*(pos[i]-xyz[i]) for t, pos in points)/denom for i in range(3))
            speed = math.hypot(*v) * 3.6
            if speed > 540.:
                continue
            other.update(velocity=v, speed=speed,
                         yaw=math.atan2(-v[0], v[2]) if math.hypot(v[0], v[2]) >= 1. else None)
        self.history = active


class Reader:
    """Lazy FILE_MAP_READ attachment. read() returns a snapshot or None.

    live requires both simulation and graphics counters to have advanced since
    entering the current driving session. Their refresh clocks are independent.
    A pause, identity change or stalled stream disarms the previous session.
    """
    _sizes = {"physics": 800, "graphics": 3937, "static": 208}

    def __init__(self, *, prefix="Local\\acevo_pmf_", clock=time.monotonic):
        self._prefix, self._clock = prefix, clock
        self._views = {}
        self._retry = 0.
        self._identity = None
        self._counters = {}
        self._motion = _Motion()
        self._contacts = _ContactTrack()
        self.error = ""

    def _attach(self):
        k, _ = _windows()
        for tag, length in self._sizes.items():
            handle = k.OpenFileMappingW(4, False, self._prefix + tag)
            if not handle:
                raise ct.WinError(ct.get_last_error())
            try:
                if tag == "graphics":
                    view = k.MapViewOfFile(handle, 4, 0, 0, 4900)
                    if view:
                        length = 4900
                    else:
                        view = k.MapViewOfFile(handle, 4, 0, 0, length)
                else:
                    view = k.MapViewOfFile(handle, 4, 0, 0, length)
                if not view:
                    raise ct.WinError(ct.get_last_error())
                self._views[tag] = view, length
            finally:
                k.CloseHandle(handle)

    def _page(self, tag):
        view, length = self._views[tag]
        for _ in range(4):
            before = ct.string_at(view, 4)
            raw = ct.string_at(view, length)
            if before == raw[:4] == ct.string_at(view, 4):
                return raw
        raise ValueError("EVO 遥测包更新中")

    def read(self):
        now = self._clock()
        if now < self._retry:
            return None
        try:
            if not self._views:
                self._attach()
            p, g, s = self._page("physics"), self._page("graphics"), self._page("static")
            data = _decode(p, g, s)
            self._contacts.update(p, g, data, now)
        except (OSError, ValueError, struct.error) as exc:
            self.error = str(exc)
            self.close()
            self._retry = now + .25
            return None

        self.error = ""
        ident = tuple(data[k] for k in ("player_id", "slot", "slot_source", "car", "track", "layout", "session",
                                         "session_name", "status", "solo", "traffic", "online", "ai"))
        if ident != self._identity:
            self._identity = ident
            self._counters.clear()
            self._motion = _Motion()
        ages = []
        for key in ("packet", "gpacket"):
            value = data[key]
            prior = self._counters.get(key)
            if prior is None or value != prior[0]:
                self._counters[key] = value, now, prior is not None
            ages.append(now - self._counters[key][1])
        age = max(ages)
        data["age"] = age
        self._motion.update(data, now, ages[1])
        data["live"] = bool(
            data["status"] == 2 and (data["solo"] or data["traffic"]) and not data["ai"]
            and not data["online"]
            and data["car"] and data["track"] and age <= .30
            and all(counter[2] for counter in self._counters.values())
        )
        if age > 1.:
            # Release old views so the game can recreate all three mappings.
            self.close()
        return data

    def close(self):
        if self._views:
            k, _ = _windows()
            for view, _ in self._views.values():
                k.UnmapViewOfFile(view)
            self._views.clear()
        self._identity = None
        self._counters.clear()
        self._contacts.reset()


def _claim():
    k, _ = _windows()
    ct.set_last_error(0)
    h = k.CreateMutexW(None, False, "Local\\EvoPilotActiveOutput")
    if not h:
        raise ct.WinError(ct.get_last_error())
    if ct.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        k.CloseHandle(h)
        raise RuntimeError("已有 Atlas 或 Pitwall 控制器在运行")
    return h


def _open_vjoy():
    dll = Path(os.environ["ProgramFiles"]) / "vJoy" / "x64" / "vJoyInterface.dll"
    if not dll.is_file():
        raise RuntimeError("未找到 vJoy x64 接口，请检查 vJoy 安装")
    return ct.CDLL(str(dll))


class Wheel:
    """One vJoy #1 owner, guarded against stale commands and held F10.

    The preset maps X to steering, Y/Z/Rx to inverted throttle/brake/clutch,
    buttons 1/2 to up/down. Devices 2/3 and unrelated buttons are untouched.
    """
    _axes = (0x30, 0x31, 0x32, 0x33)
    timeout = .35

    def __init__(self):
        self._gate = threading.RLock()
        self._stop = threading.Event()
        self._owner = _claim()
        self._acquired = False
        self._limits = {}
        self._buttons = (None, None)
        self.error = ""
        try:
            self._api = _open_vjoy()
            if key_down(0x79):
                raise RuntimeError("F10 已按下，取消接管")
            if not self._api.AcquireVJD(1):
                raise RuntimeError("vJoy 设备 1 不可用或已被占用")
            self._acquired = True
            if self._api.GetVJDButtonNumber(1) < 2:
                raise RuntimeError("vJoy 设备 1 缺少换挡按钮")
            for axis in self._axes:
                lo, hi = ct.c_long(), ct.c_long()
                if not (self._api.GetVJDAxisExist(1, axis)
                        and self._api.GetVJDAxisMin(1, axis, ct.byref(lo))
                        and self._api.GetVJDAxisMax(1, axis, ct.byref(hi))
                        and hi.value > lo.value):
                    raise RuntimeError(f"vJoy 设备 1 缺少轴 {axis:#x}")
                self._limits[axis] = lo.value, hi.value
            self._last = time.monotonic()
            threading.Thread(target=self._watch, daemon=True, name="EVO wheel guard").start()
        except BaseException:
            self.close()
            raise

    def _axis(self, usage, fraction):
        lo, hi = self._limits[usage]
        if not self._api.SetAxis(round(lo + fraction * (hi - lo)), 1, usage):
            raise RuntimeError(f"vJoy 写轴 {usage:#x} 失败")

    def _button(self, button, pressed):
        if not self._api.SetBtn(int(pressed), 1, button):
            raise RuntimeError(f"vJoy 写按钮 {button} 失败")

    def _check(self):
        if key_down(0x79):
            raise RuntimeError("F10 已交还驾驶")
        if time.monotonic() - self._last > self.timeout:
            raise RuntimeError("控制指令已超时")

    def _watch(self):
        while not self._stop.wait(.01):
            with self._gate:
                if self._owner is None:
                    return
                try:
                    self._check()
                except Exception as exc:
                    self.error = str(exc)
                    try:
                        self.close()
                    except Exception as release_error:
                        self.error = str(release_error)
                    return

    def apply(self, steer, gas, brake, clutch=0.0, up=False, down=False):
        with self._gate:
            if self._owner is None:
                raise RuntimeError(self.error or "vJoy 已释放")
            try:
                self._check()
                if (not -1 <= steer <= 1 or not all(0 <= v <= 1 for v in (gas, brake, clutch))
                        or (up and down)):
                    raise ValueError("方向、踏板或换挡指令无效")
                self._axis(0x30, (1 + steer) * .5)
                self._axis(0x31, 1 - gas)
                self._axis(0x32, 1 - brake)
                self._axis(0x33, 1 - clutch)
                buttons = (bool(up), bool(down))
                # Always release the previous paddle before pressing the next.
                for state in (False, True):
                    for i, pressed in enumerate(buttons):
                        if pressed == state and self._buttons[i] != pressed:
                            self._button(i + 1, pressed)
                self._buttons = buttons
                self._last = time.monotonic()
            except BaseException as exc:
                self.error = str(exc)
                self.close()
                raise

    def _neutral(self):
        # Retry all channels independently, including gas if another write failed.
        for attempt in range(3):
            failures = []
            for axis in (0x31, 0x32, 0x33, 0x30):
                if axis in self._limits:
                    try:
                        self._axis(axis, .5 if axis == 0x30 else 1.)
                    except (RuntimeError, OSError) as exc:
                        failures.append(str(exc))
            for button in (1, 2):
                try:
                    self._button(button, False)
                except (RuntimeError, OSError) as exc:
                    failures.append(str(exc))
            if not failures:
                return
            if attempt < 2:
                time.sleep(.01)
        raise RuntimeError("vJoy 未确认回中，" + "，".join(failures))

    def close(self):
        with self._gate:
            if self._owner is None:
                return
            self._stop.set()
            try:
                if self._acquired:
                    try:
                        self._neutral()
                    finally:
                        self._api.RelinquishVJD(1)
            finally:
                _windows()[0].CloseHandle(self._owner)
                self._owner = None
