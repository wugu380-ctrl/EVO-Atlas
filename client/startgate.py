"""Find only the running EVO executable. No Steam library or game file scans."""
from pathlib import Path
import os, time, ctypes as ct
from ctypes import wintypes as w
from functools import lru_cache

EXE='assettocorsaevo.exe'

class Entry(ct.Structure):
    _fields_=[('size',w.DWORD),('usage',w.DWORD),('pid',w.DWORD),('heap',ct.c_size_t),
              ('module',w.DWORD),('threads',w.DWORD),('parent',w.DWORD),('priority',w.LONG),
              ('flags',w.DWORD),('name',w.WCHAR*260)]

@lru_cache(1)
def api():
    k=ct.WinDLL('kernel32',use_last_error=True)
    for name,res,args in [
        ('CreateToolhelp32Snapshot',w.HANDLE,[w.DWORD,w.DWORD]),
        ('Process32FirstW',w.BOOL,[w.HANDLE,ct.POINTER(Entry)]),
        ('Process32NextW',w.BOOL,[w.HANDLE,ct.POINTER(Entry)]),
        ('OpenProcess',w.HANDLE,[w.DWORD,w.BOOL,w.DWORD]),
        ('QueryFullProcessImageNameW',w.BOOL,[w.HANDLE,w.DWORD,w.LPWSTR,ct.POINTER(w.DWORD)]),
        ('CloseHandle',w.BOOL,[w.HANDLE])]:
        fn=getattr(k,name)
        fn.argtypes=args
        fn.restype=res
    return k

def locate():
    if os.name!='nt':
        return None
    k=api()
    snap=k.CreateToolhelp32Snapshot(2,0)
    if not snap or snap==ct.c_void_p(-1).value:
        return None
    try:
        p=Entry()
        p.size=ct.sizeof(p)
        ok=k.Process32FirstW(snap,ct.byref(p))
        while ok:
            if p.name.casefold()==EXE:
                proc=k.OpenProcess(0x1000,False,p.pid)
                if proc:
                    try:
                        path=ct.create_unicode_buffer(32768)
                        n=w.DWORD(len(path))
                        if k.QueryFullProcessImageNameW(proc,0,path,ct.byref(n)):
                            name=Path(path.value)
                            if name.name.casefold()==EXE:
                                return int(p.pid),name
                    finally:
                        k.CloseHandle(proc)
            ok=k.Process32NextW(snap,ct.byref(p))
    finally:
        k.CloseHandle(snap)
    return None

class Gate:
    def __init__(self,probe=locate):
        self.probe=probe
        self.next=0.
        self.current=None

    def poll(self,now=None):
        now=time.monotonic() if now is None else now
        if now>=self.next:
            self.current=self.probe()
            self.next=now+(.9 if self.current else 1.5)
        return self.current
