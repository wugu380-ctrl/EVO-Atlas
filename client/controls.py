"""Read-only physical button bindings for EVO Atlas. No hooks or synthetic input.

XInput buttons and the first 32 WinMM joystick buttons are available. Never
query the button state of a vJoy device. WinMM identifies devices by port,
product and OEM data; XInput exposes the four player slots, not serial IDs.
"""
import ctypes as ct
import json
import os
from pathlib import Path
import threading
import time


class _Caps(ct.Structure):
    _fields_ = [
        ("mid",ct.c_uint16), ("pid",ct.c_uint16), ("product",ct.c_wchar*32),
        ("ranges",ct.c_uint32*19), ("key",ct.c_wchar*32), ("driver",ct.c_wchar*260)
    ]


class _XState(ct.Structure):
    _fields_ = [("packet",ct.c_uint32), ("buttons",ct.c_uint16), ("rest",ct.c_ubyte*10)]


_X_NAMES = ("上","下","左","右","Start","Back","左摇杆","右摇杆",
            "LB","RB","","","A","B","X","Y")


def _virtual(mid,pid,*names):
    # The Atlas output profile uses VID_1234&PID_BEAD. Some Windows drivers
    # report a generic product name or put the actual ID only in the OEM key.
    text = "".join(str(n).casefold() for n in names).replace(" ","")
    return (mid == 0x1234 and pid == 0xbead or "vjoy" in text
            or "vid_1234&pid_bead" in text or "virtualjoystick" in text)


def _oem(key,index):
    if not key or os.name != "nt":
        return ""
    import winreg
    root = r"System\CurrentControlSet\Control\MediaProperties\PrivateProperties\Joystick"
    path = root+"\\"+key+r"\CurrentJoystickSettings"
    for hive in (winreg.HKEY_CURRENT_USER,winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive,path) as k:
                return str(winreg.QueryValueEx(k,f"Joystick{index+1}OEMName")[0])
        except OSError:
            pass
    return ""


class _WindowsButtons:
    def __init__(self):
        self.mm = self.xinput = None
        if os.name != "nt":
            return
        for name in ("xinput1_4","xinput1_3","xinput9_1_0"):
            try:
                self.xinput = ct.WinDLL(name+".dll",winmode=0x800).XInputGetState
                self.xinput.argtypes = [ct.c_uint32,ct.POINTER(_XState)]
                self.xinput.restype = ct.c_uint32
                break
            except (AttributeError,OSError):
                self.xinput = None
        try:
            self.mm = ct.WinDLL("winmm.dll",winmode=0x800)
            self.mm.joyGetDevCapsW.argtypes = [ct.c_size_t,ct.POINTER(_Caps),ct.c_uint]
            self.mm.joyGetPosEx.argtypes = [ct.c_uint,ct.c_void_p]
        except (AttributeError,OSError):
            self.mm = None
        self.retry = {}

    def __call__(self, selected=None):
        out = {}
        if not self.mm and not self.xinput:
            return out
        now = time.monotonic()
        if self.xinput and (not selected or selected.startswith("x:")):
            for i in range(4):
                uid = f"x:{i}"
                if (selected and uid != selected) or self.retry.get(uid,0.)>now:
                    continue
                state = _XState()
                if self.xinput(i,ct.byref(state)) == 0:
                    out[uid] = (f"手柄 {i+1}",state.buttons & 0xf3ff)
                else:
                    self.retry[uid] = now+.55
        if self.mm and (not selected or selected.startswith("j:")):
            for i in range(min(16,self.mm.joyGetNumDevs())):
                base = f"j:{i}:"
                if (selected and not selected.startswith(base)) or self.retry.get(base,0.)>now:
                    continue
                caps = _Caps()
                if self.mm.joyGetDevCapsW(i,ct.byref(caps),ct.sizeof(caps)):
                    self.retry[base] = now+.55
                    continue
                oem = _oem(caps.key,i)
                if _virtual(caps.mid,caps.pid,caps.product,caps.driver,caps.key,oem):
                    continue
                uid = f"{base}{caps.mid}:{caps.pid}:{caps.product}:{oem}"
                if selected and uid!=selected:
                    continue
                info = (ct.c_uint32*13)()
                info[0],info[1] = ct.sizeof(info),0x80  # JOY_RETURNBUTTONS
                if self.mm.joyGetPosEx(i,ct.byref(info)) == 0:
                    out[uid] = (caps.product or f"方向盘 {i+1}",int(info[8]))
                else:
                    self.retry[base] = now+.55
        return out


class Controls:
    """Optional local binding. No OS input calls until binding or polling a saved key."""
    def __init__(self,storage:Path,*,source=None):
        self.file = Path(storage)/"controls.json"
        self._source = source
        self._lock = threading.Lock()
        self._binding = False
        self._last = {}
        self._ready = False
        self._key = None
        self.label = "未绑定按钮"
        try:
            value = json.loads(self.file.read_text(encoding="utf-8"))
            uid,bit,name = value["device"],value["bit"],value["name"]
            if (isinstance(uid,str) and uid.startswith(("x:","j:")) and
                    type(bit) is int and 0 <= bit < (16 if uid.startswith("x:") else 32)
                    and isinstance(name,str) and not _virtual(0,0,uid,name)):
                self._key = uid,bit,name
                self.label = name
        except (OSError,ValueError,TypeError,KeyError):
            pass

    def _scan(self,selected=None):
        if self._source is None:
            self._source = _WindowsButtons()
        try:
            return dict(self._source(selected))
        except OSError:
            return {}

    def bind(self):
        with self._lock:
            self._binding = True
            self._ready = False
            self._last = self._scan()
            self.label = "请按一下手柄或方向盘按钮" if self._last else "等待连接手柄或方向盘"

    def clear(self):
        with self._lock:
            self._binding = self._ready = False
            self._key = None
            self._last = {}
            try:
                self.file.unlink(missing_ok=True)
                self.label = "未绑定按钮"
            except OSError:
                self.label = "已停用，无法删除原绑定"

    def poll(self,fg:bool):
        with self._lock:
            if self._binding:
                current = self._scan()
                before,self._last = self._last,current
                self.label = "请按一下手柄或方向盘按钮" if current else "等待连接手柄或方向盘"
                for uid,(label,bits) in current.items():
                    # A newly connected device is sampled once as a baseline.
                    pressed = bits & ~before.get(uid,(label,bits))[1]
                    if not pressed or pressed.bit_count()!=1 or _virtual(0,0,uid,label):
                        continue
                    bit = pressed.bit_length()-1
                    key = _X_NAMES[bit] if uid.startswith("x:") else f"按钮 {bit+1}"
                    self.label = f"{label} · {key}"
                    self._key = uid,bit,self.label
                    self._binding = self._ready = False
                    try:
                        self.file.parent.mkdir(parents=True,exist_ok=True)
                        tmp = self.file.with_suffix(".tmp")
                        tmp.write_text(json.dumps(dict(device=uid,bit=bit,name=self.label),
                                                 ensure_ascii=False),encoding="utf-8")
                        tmp.replace(self.file)
                    except OSError:
                        self.label = "本次有效，无法保存绑定"
                    break
                return ""
            if self._key is None:
                return ""
            uid,bit,label = self._key
            found = self._scan(uid).get(uid)
            if not found or _virtual(0,0,uid,found[0]):
                self._ready = False
                self.label = label+" · 设备已断开"
                return ""
            self.label = label
            down = bool(found[1] & (1<<bit))
            toggle = self._ready and fg and down
            self._ready = bool(fg and not down)
            return "toggle" if toggle else ""
