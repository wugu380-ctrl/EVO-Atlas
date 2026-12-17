"""Window-scoped presentation events for the local EVO detector."""
import ctypes
import threading
import time
import cv2
import evo_io


def foreground():
    fn=ctypes.windll.user32.GetForegroundWindow
    fn.restype=ctypes.c_void_p
    hwnd=fn()
    return hwnd if hwnd and evo_io.game_foreground() and fn()==hwnd else None


class Presented:
    def __init__(self,allowed):
        self.allowed=allowed
        self.generation=0
        self.handle=self.control=self.latest=None
        self.last=-1
        self.pending=threading.Event()

    def close(self):
        self.generation+=1
        controller,self.control=self.control,None
        self.handle=self.latest=None
        self.pending.clear()
        self.last=-1
        if controller:
            try:
                controller.stop()
            except Exception:
                pass

    def open(self,hwnd):
        from windows_capture import WindowsCapture
        if not hwnd or not self.allowed() or foreground()!=hwnd:
            raise ValueError('请切回 EVO 驾驶画面')
        self.handle=hwnd
        generation=self.generation
        cap=WindowsCapture(cursor_capture=False,window_hwnd=hwnd,minimum_update_interval=65)

        @cap.event
        def on_frame_arrived(frame,control):
            if generation!=self.generation or not self.allowed() or foreground()!=hwnd:
                control.stop()
                return
            stamp=time.monotonic()
            w,h=frame.width,frame.height
            if frame.timespan<=self.last or w<640 or h<360 or not 1.30<=w/h<=2.45:
                return
            img=cv2.resize(frame.frame_buffer,(960,round(960*h/w)),interpolation=cv2.INTER_LINEAR)
            if generation==self.generation and self.allowed() and foreground()==hwnd:
                self.last=frame.timespan
                self.latest=(stamp,img[:,:,:3].copy(),generation,self.last)
                self.pending.set()

        @cap.event
        def on_closed():
            if generation==self.generation:
                self.handle=self.latest=None
                self.pending.set()

        self.control=cap.start_free_threaded()

    def read(self):
        hwnd=foreground()
        if not self.allowed() or not hwnd:
            self.close()
            raise ValueError('请切回 EVO 驾驶画面')
        if self.handle!=hwnd or self.control is None:
            self.close()
            self.open(hwnd)
        if not self.pending.wait(.19):
            raise ValueError('尚未收到 EVO 新画面')
        self.pending.clear()
        item=self.latest
        if not item or item[2]!=self.generation or not self.allowed() or foreground()!=hwnd:
            raise ValueError('请切回 EVO 驾驶画面')
        if not 0<=time.monotonic()-item[0]<=.20:
            raise ValueError('EVO 画面已过期')
        return item
