"""EVO Atlas · solo desktop companion. Game output requires a fresh consent ticket."""
from __future__ import annotations
import os, sys, threading, time, json, math, ctypes
from ctypes import wintypes as wt
from functools import lru_cache
from pathlib import Path
import tkinter as tk
from tkinter import messagebox
import numpy as np
import maps_cache, evo_io, journey, fleet, trackdata, native_nav
import profile_check, startgate
from poi_events import LogFollower
from lapdesk import Desk, consent
from solo import Assistant, lap_time, traffic_label, road_block
from pilot import Driver, Profile, Path as Line
from simdrive import Trial
from lookout import Lookout

BASE=fleet.ROOT
BUNDLE=Path(__file__).resolve().parent
MODEL=BUNDLE/'yolox_tiny.onnx'
BG='#0c1119'
PANEL='#151f2d'
PLOT='#111a25'
TEXT='#f3f7fc'
MUTED='#a4b5c7'
MINT='#74e7bb'
AMBER='#ffbe77'
RED='#ff9489'
BLUE='#77c4ff'
FONT='Microsoft YaHei UI'
VER='0.16.2'


_EnumProc=getattr(ctypes,'WINFUNCTYPE',ctypes.CFUNCTYPE)(wt.BOOL,wt.HWND,wt.LPARAM)


@lru_cache(maxsize=1)
def _window_api():
    u=ctypes.WinDLL('user32',use_last_error=True)
    for name,result,args in (
            ('EnumWindows',wt.BOOL,[_EnumProc,wt.LPARAM]),
            ('GetForegroundWindow',wt.HWND,[]),
            ('SetForegroundWindow',wt.BOOL,[wt.HWND]),
            ('GetAncestor',wt.HWND,[wt.HWND,wt.UINT]),
            ('GetWindow',wt.HWND,[wt.HWND,wt.UINT]),
            ('IsWindowVisible',wt.BOOL,[wt.HWND]),
            ('IsWindowEnabled',wt.BOOL,[wt.HWND]),
            ('IsIconic',wt.BOOL,[wt.HWND]),
            ('GetClientRect',wt.BOOL,[wt.HWND,ctypes.POINTER(wt.RECT)]),
            ('GetWindowThreadProcessId',wt.DWORD,[wt.HWND,wt.LPDWORD]),
            ('GetWindowLongW',wt.LONG,[wt.HWND,ctypes.c_int]),
            ('SetWindowLongW',wt.LONG,[wt.HWND,ctypes.c_int,wt.LONG])):
        fn=getattr(u,name)
        fn.argtypes,fn.restype=args,result
    return u


def _visible_pid(u,hwnd,pid):
    owner=wt.DWORD()
    return bool(hwnd and u.IsWindowVisible(hwnd) and
                u.GetWindowThreadProcessId(hwnd,ctypes.byref(owner)) and owner.value==pid)


def _game_window(u,game):
    """Return a unique visible, usable top-level window of this exact session."""
    if not game or startgate.locate()!=game:
        return None
    found=[]
    @_EnumProc
    def visit(hwnd,_):
        try:
            if _visible_pid(u,hwnd,game[0]):
                found.append(hwnd)
            return len(found)<2
        except (OSError,ctypes.ArgumentError):
            return False
    if not u.EnumWindows(visit,0) or len(found)!=1:
        return None
    hwnd=found[0]
    rect=wt.RECT()
    if (u.GetWindow(hwnd,4) or u.IsIconic(hwnd) or not u.IsWindowEnabled(hwnd)
            or not u.GetClientRect(hwnd,ctypes.byref(rect)) or rect.right<640 or rect.bottom<360):
        return None
    return hwnd


def _confirm_foreground(game,panel,valid):
    """Only a main-panel click may transfer focus. A HUD click can only verify."""
    try:
        u=_window_api()
        origin=u.GetForegroundWindow()
        if not origin or (panel and u.GetAncestor(panel,2)!=origin):
            return False
        hwnd=_game_window(u,game)
        if not hwnd or not valid() or not _visible_pid(u,hwnd,game[0]):
            return False
        if panel:
            if u.GetForegroundWindow()!=origin or not u.SetForegroundWindow(hwnd):
                return False
        elif origin!=hwnd:
            return False
        return (u.GetForegroundWindow()==hwnd and _visible_pid(u,hwnd,game[0])
                and evo_io.game_foreground() and u.GetForegroundWindow()==hwnd and valid())
    except (OSError,ctypes.ArgumentError):
        return False


def compact(text,limit=25):
    text=' '.join(str(text or '').split())
    return text if len(text)<=limit else text[:limit-1].rstrip()+'…'


def distance(m):
    return f'{max(m,0):.0f} m' if m<1000 else f'{m/1000:.2f} km'


def route_info(s):
    f=s.get('frame') or {}
    road=s.get('category')=='road'
    preview=s.get('preview') if not s.get('path') else None
    path=s.get('path') or (preview or {}).get('path')
    if road:
        name=(s.get('native') or {}).get('name') or ('地图选点' if s.get('destination') else '未选目的地')
    else:
        name=' · '.join(filter(None,(f.get('track'),f.get('layout')))) or '等待 EVO'
    if not path:
        return compact(name,35),''
    if not road:
        return compact(name,35),f'单圈  {distance(path.length)}'
    at=0. if preview else getattr(s.get('pose'),'s',0.)
    overall=getattr(path,'overview',None) or path
    section=bool(getattr(path,'section_only',False) or getattr(path,'limited',False))
    parts=[]
    if overall is not path or not section:
        parts.append(('预览' if preview else '全程')+'  '+distance(overall.length-at))
    if section:
        parts.append('当前段  '+distance(path.length-at))
    return compact(name,35),'    ·    '.join(parts)


def warning(s):
    if s.get('stopping'):
        return '已停稳' if abs((s.get('frame') or {}).get('speed',1.))<=.10 else compact(s.get('stop_reason') or '定位中断',12)+' · 减速停车'
    if s.get('writing') and not s.get('active') and '转向' in s.get('msg',''):
        return s['msg']
    plan=s.get('race')
    if getattr(plan,'brake',0.)>=.85 or getattr(plan,'mode','')=='紧急制动':
        return '紧急制动' if s.get('writing') else '前方过近'
    if (s.get('risk') or 0.)>=.80 or '注意接近或切入' in s.get('vision_note',''):
        return '注意前车接近或切入'
    if getattr(plan,'mode','') in ('前车切入','侧向切入','横向来车','对向避让'):
        return plan.mode
    return ''


def blocker(s):
    if s.get('paused') or s.get('view_wait'):
        return '游戏已暂停' if s.get('paused') else '等待画面恢复'
    raw=s.get('note') or s.get('msg') or s.get('road_issue') or ''
    if s.get('category')=='road' and not s.get('destination'):
        return compact(s.get('nav_notice') or '未选目的地',20)
    if '50%' in raw:
        return '双踏板约 50%，请停车检查'
    if '半踏板' in raw:
        return '正在复位踏板'
    if '车尾' in raw:
        return '停车核对车尾视角'
    if '遮挡' in raw:
        return '前路被遮挡'
    if '画面静止' in raw:
        return '画面静止，请低速直行'
    if '停车区' in raw or '预览' in raw and '候选点' in raw:
        return '请手动驶入公路'
    if '选择地标' in raw:
        return '等待目的地'
    if '路口' in raw:
        return '路口需手动通过'
    if ('EVO' in raw and '前台' in raw) or '请切回' in raw:
        return '请切回 EVO'
    return compact(raw.replace('已交还 · ','').split('，')[0],22)


def primary(s,demo=False,error=''):
    """Derive one possible action from the displayed state. Never queue consent here."""
    if demo:
        return 'demo','停止模拟' if s.get('writing') else '开始模拟刷圈'
    if s.get('writing') or s.get('pending'):
        return 'cancel','交还驾驶     F10'
    if error or s.get('paused') or s.get('view_wait'):
        return '','等待恢复'
    road=s.get('category')=='road'
    if road and not s.get('destination'):
        return '','等待目的地'
    if s.get('offer'):
        return 'confirm',('确认辅助驾驶' if road else '确认刷圈')+'     Ctrl + F7'
    if not s.get('fg',True) and s.get('frame'):
        return '','等待切回 EVO'
    return '','等待就绪' if s.get('frame') else '等待 EVO'


def hud_text(s):
    risk=warning(s)
    if risk:
        return risk
    if s.get('writing'):
        if not s.get('active'):
            return '正在复位踏板' if '半踏板' in s.get('msg','') else '核对输入'
        p=s.get('path')
        if getattr(p,'section_only',False):
            return '本段剩余 '+distance(p.length-getattr(s.get('pose'),'s',0.))
        if s.get('category')=='road' and p:
            return f"领航中  {distance(p.length-getattr(s.get('pose'),'s',0.))}"
        return '辅助驾驶中' if s.get('category')=='road' else '刷圈中'
    if s.get('pending'):
        return '等待接管'
    if primary(s)[0]=='confirm':
        if getattr(s.get('path'),'section_only',False):
            return '当前段 '+distance(s['path'].length-getattr(s.get('pose'),'s',0.))
        return compact(route_info(s)[0],23)
    return blocker(s) or '等待路线'


def label(host,text='',size=10,fg=TEXT,bold=False,**kw):
    return tk.Label(host,text=text,anchor='w',justify='left',bg=host['bg'],fg=fg,
                    font=(FONT,size,'bold' if bold else 'normal'),**kw)


def button(host,text,command,primary=False):
    return tk.Button(host,text=text,command=command,bd=0,highlightthickness=0,
                     bg=MINT if primary else '#233346',fg=BG if primary else TEXT,
                     font=(FONT,11 if primary else 9,'bold'),cursor='hand2',takefocus=False,
                     activebackground='#bbf9e3' if primary else '#354c66',activeforeground=BG if primary else TEXT,
                     disabledforeground='#8497a7',padx=10,pady=8)


class Demo:
    """Interactive local kinematic loop. Never opens EVO, vJoy or a camera."""
    def __init__(self):
        t=np.arange(800)*(math.tau/800)
        width=np.full(len(t),6.)
        pts=np.c_[185*np.cos(t)+49*np.cos(2*t), 4*np.sin(2*t),112*np.sin(t)+14*np.sin(3*t)]
        path=Line(pts,track='Atlas',layout='Demo',left=width,right=width)
        self.driver=Driver(path,Profile('Demo'),.90)
        self.active=False
        self.laps=0
        self.trial=Trial(self.driver,.28,record=False)
        self.trial.tick()

    def advance(self):
        if self.active:
            for _ in range(4):
                self.trial.tick()
                if self.trial.finished:
                    self.active=False
                    if self.trial.finished=='模拟完成一圈':
                        self.laps+=1
                    break
        tr=self.trial
        return dict(category='laps',frame=dict(tr.frame,track='Atlas',layout='测试环线',car='模拟车辆'),
                    offer=True,writing=self.active,active=self.active,driver=tr.d,cmd=tr.command,pose=tr.d.pose,
                    path=tr.path,connected=True,completed=self.laps,
                    msg=tr.finished or ('正在模拟刷圈' if self.active else '是否体验模拟刷圈？'))

    def toggle(self):
        if self.trial.finished:
            self.trial=Trial(self.driver,.28,record=False)
            self.trial.tick()
        self.active=not self.active


class Overlay:
    """Non-activating status line. Only a current offer has a click target."""
    def __init__(self,app):
        self.app=app
        self.token=None
        self.shown=False
        self.last_text=None
        self.top=t=tk.Toplevel(app.root)
        t.overrideredirect(True)
        t.attributes('-topmost',True)
        # Never deiconify an overlay over a running game. On Windows that Tk
        # operation can activate the window despite a non-focusable label.
        t.attributes('-alpha',0.)
        t.configure(bg=PANEL)
        self.info=label(t,'',10,TEXT,True)
        self.info.pack(side='left',padx=12,pady=6)
        self.accept=label(t,'确认  Ctrl + F7',10,MINT,True,cursor='hand2',takefocus=False)
        self.accept.bind('<Button-1>',self.click)
        t.update_idletasks()
        self.style(False)

    def style(self,clickable):
        u=_window_api()
        hwnd=u.GetAncestor(self.top.winfo_id(),2)
        if not hwnd:
            return False
        # NOACTIVATE and TOOLWINDOW always. TRANSPARENT outside a valid offer.
        flags=u.GetWindowLongW(hwnd,-20)|0x08000080
        flags=flags & ~0x20 if clickable else flags | 0x20
        u.SetWindowLongW(hwnd,-20,flags)
        return u.GetWindowLongW(hwnd,-20)==flags

    def click(self,event):
        if self.shown and self.token:
            self.app.confirm_click(self.token,hud=True)
        return 'break'

    def sync(self,s):
        action,_=primary(s,error=self.app.error)
        show=(action or s.get('note') or (s.get('category')=='road' and
              (s.get('destination') or s.get('nav_notice'))))
        token=s.get('offer') if action=='confirm' else None
        if (not show or not s.get('fg') or s.get('paused') or not evo_io.game_foreground()
                or ((not self.shown or bool(token)!=bool(self.token)) and not self.style(bool(token)))):
            self.token=None
            if self.shown:
                self.top.attributes('-alpha',0.)
                self.style(False)
                self.shown=False
            return
        self.token=token
        if token and not self.accept.winfo_manager():
            self.accept.pack(side='right',padx=(0,12),pady=6)
        elif not token and self.accept.winfo_manager():
            self.accept.pack_forget()
        shortcut='F10 交还' if action=='cancel' else ''
        text='   ·   '.join(filter(None,(compact(hud_text(s),24),shortcut)))
        self.info.configure(text=text,fg=RED if warning(s) else TEXT)
        if not self.shown or self.last_text!=(text,bool(token)):
            self.last_text=text,bool(token)
            self.top.update_idletasks()
            self.top.geometry(f'+{max(0,(self.top.winfo_screenwidth()-self.top.winfo_reqwidth())//2)}+28')
            if not self.shown and evo_io.game_foreground():
                self.top.attributes('-alpha',.95)
                self.shown=True


class Panel:
    solo_mode=True
    def __init__(self,root,*,demo=False,smoke=False):
        self.root=root
        self.smoke=smoke
        self.demo=Demo() if demo else None
        self.session=None if demo else Assistant()
        self.desk=None
        self.stop=False
        self.worker=None
        self.ready=False
        self.map=None
        self.map_seen=0
        self.catalog='演示模式   /   无游戏输入输出' if demo else '等待 Assetto Corsa EVO 进程'
        self.error=''
        self.overlay=None
        self.last_path=None
        self.last_size=None
        self.ticket=None
        self.offer_game=None
        self.pressed_ticket=None
        self.focus_notice=0.
        self.current={}
        root.title('EVO Atlas   ·   单人驾驶助手    '+VER+('   |   离线演示' if demo else ''))
        root.configure(bg=BG)
        root.protocol('WM_DELETE_WINDOW',self.quit)
        if smoke:
            root.withdraw()
        body=tk.Frame(root,bg=BG)
        body.pack(expand=True,fill='both',padx=15,pady=12)
        title=tk.Frame(body,bg=BG)
        title.pack(fill='x',pady=(0,9))
        label(title,'EVO',12,TEXT,True).pack(side='left')
        label(title,'  ATLAS',12,MINT,True).pack(side='left')
        self.tag=label(title,'',9,MUTED)
        self.tag.pack(side='left',padx=12)
        self.settings_btn=button(title,'设置  ﹀',self.toggle_settings)
        self.settings_btn.configure(bg=BG,fg=MUTED,padx=5,pady=4)
        self.settings_btn.pack(side='right')
        hero=tk.Frame(body,bg=PANEL)
        hero.pack(fill='both',expand=True)
        header=tk.Frame(hero,bg=PANEL)
        header.pack(fill='x',padx=12,pady=(10,8))
        self.map_btn=button(header,'选点',self.choose)
        self.map_btn.configure(pady=4,padx=9,fg=BLUE)
        self.track=label(header,'等待 EVO',11,TEXT,True,wraplength=337)
        self.track.pack(side='left')
        self.plot=tk.Canvas(hero,bg=PLOT,highlightthickness=0,width=436,height=142)
        self.plot.pack(fill='both',expand=True,padx=10)
        metrics=tk.Frame(hero,bg=PANEL)
        metrics.pack(fill='x',padx=13,pady=(5,8))
        self.speed=label(metrics,'—',23,TEXT,True)
        self.speed.configure(font=('Segoe UI',23,'bold'))
        self.speed.pack(side='left')
        label(metrics,'km/h',9,MUTED).pack(side='left',padx=(5,0),pady=(10,0))
        self.route_stats=label(metrics,'',9,MINT,True)
        self.route_stats.pack(side='right')
        self.status=label(body,'',10,MUTED,True)
        self.start=button(body,'等待游戏',self.press,True)
        self.start.bind('<ButtonPress-1>',self.arm_click)
        self.start.configure(pady=10)
        self.start.pack(fill='x',pady=(10,0))
        self.expanded=False
        self.more=tk.Frame(body,bg=BG)
        self.action=''
        self.detail=label(self.more,'',9,MUTED,wraplength=425)
        self.detail.pack(fill='x',pady=(0,4))
        self.zones=label(self.more,'',9,BLUE,wraplength=425)
        self.zones.pack(fill='x',pady=(0,5))
        if not demo:
            actions=tk.Frame(self.more,bg=BG)
            actions.pack(fill='x')
            self.chase=tk.BooleanVar(value=False)
            self.tail=tk.Checkbutton(actions,text='跟车视角',variable=self.chase,bg=BG,fg=MUTED,
                        activebackground=BG,activeforeground=TEXT,selectcolor=PANEL,font=(FONT,9),
                        highlightthickness=0,command=self.camera_mode)
            self.tail.pack(side='left',padx=5)
            label(self.more,'跟车视角仅限停车时选择，紧贴前车时可能误判。',9,MUTED).pack(fill='x',pady=(3,6))
            row=tk.Frame(self.more,bg=BG)
            row.pack(fill='x')
            self.bind_btn=button(row,'绑定手柄 / 方向盘',self.binding)
            self.bind_btn.pack(side='left')
            self.clear=button(row,'清除绑定',self.unbind)
            self.clear.pack(side='left',padx=6)
            self.new_profile=button(row,'生成预设',lambda:profile_dialog(self.root))
            self.new_profile.pack(side='right')
            self.binding_label=label(self.more,'',9,BLUE,wraplength=425)
            self.binding_label.pack(fill='x',pady=(4,1))
            self.ffb_retry=False
            self.device=profile_check.check()
            self.next_device=time.monotonic()+3.
            self.device_label=label(self.more,self.device.message,9,AMBER,wraplength=425)
            self.device_label.pack(fill='x',pady=(1,7))
            row=tk.Frame(self.more,bg=BG)
            row.pack(fill='x')
            self.allow=button(row,'开启本地学习',lambda:consent(self.root,self.session.notebook,True))
            self.allow.pack(side='left')
            self.community=button(row,'圈速笔记与分享',self.records)
            self.community.pack(side='left',padx=7)
            self.data_state=label(row,'默认离线',9,MUTED)
            self.data_state.pack(side='right')
        self.bottom=label(self.more,self.catalog,9,MUTED,wraplength=425)
        self.bottom.pack(fill='x',pady=(6,0))
        root.update_idletasks()
        root.minsize(root.winfo_reqwidth(),root.winfo_reqheight())
        if not demo:
            self.session.lookout=Lookout(MODEL)
            self.overlay=Overlay(self)
            self.worker=threading.Thread(target=self.work,name='Atlas game reader',daemon=True)
            self.worker.start()
        self.refresh()

    @property
    def active(self):
        return bool(self.session and self.session.state.get('connected'))

    def show_preview(self,path):
        pass

    def records(self):
        if self.desk and not self.desk.closed:
            self.desk.win.lift()
        else:
            self.desk=Desk(self.root,self.session.notebook)

    def load_game(self,executable):
        self.ready=False
        self.error='公开版仅提供离线演示，不读取游戏资源。'
        return False

    def work(self):
        try:
            self.session.load_game=self.load_game
            self.session.run()
        except Exception as exc:
            self.error=str(exc)
            self.session.drop('已停止输出')

    def binding(self):
        self.session.keys.bind()

    def unbind(self):
        self.session.keys.clear()

    def choose(self):
        if self.current.get('writing') or self.current.get('pending'):
            return
        if self.map and not self.map.closed:
            self.map.win.lift()
            self.map.win.focus_force()
            return
        if self.current.get('category')=='road':
            self.map=journey.Map(self)
            self.map.win.lift()
            self.map.win.focus_force()

    def camera_mode(self):
        if self.session:
            self.session.request.put(('chase',self.current.get('rev'),self.chase.get()))

    def toggle_settings(self):
        self.expanded=not self.expanded
        if self.expanded:
            self.more.pack(fill='x',pady=(12,0))
        else:
            self.more.pack_forget()
        self.settings_btn.configure(text='收起  ∧' if self.expanded else '设置  ﹀')
        self.root.update_idletasks()
        self.root.geometry('')

    def cancel(self):
        if self.demo:
            self.demo.active=False
        else:
            self.session.release.set()

    def arm_click(self,event):
        # Do not approve a replacement route if it changes before mouse-up.
        self.pressed_ticket=self.ticket if self.action=='confirm' else None

    def confirm_click(self,token,*,hud=False):
        session=self.session
        game=self.offer_game
        def valid():
            s=session.state
            return bool(token and game and self.action=='confirm' and not self.stop
                        and game==session.game and token==self.ticket==s.get('offer')==session.ticket
                        and primary(s,error=self.error)[0]=='confirm' and s.get('connected')
                        and (not hud or s.get('fg')) and not session.pending
                        and not session.stop.is_set() and not session.release.is_set()
                        and 0.<=time.monotonic()-session.check_time<.25)
        if not valid():
            return
        panel=None if hud else self.root.winfo_id()
        if not _confirm_foreground(game,panel,valid):
            self.focus_notice=time.monotonic()+3.
            return
        self.focus_notice=0.
        self.ticket=None
        session.confirm(token)

    def press(self):
        action=self.action
        token,self.pressed_ticket=self.pressed_ticket,None
        if self.demo:
            self.demo.toggle()
        elif action=='cancel':
            self.cancel()
        elif action=='confirm' and token:
            self.confirm_click(token)

    def plot_route(self,s):
        preview=s.get('preview') if not s.get('path') else None
        segment=preview['path'] if preview else s.get('path')
        path=getattr(segment,'overview',None) or segment
        key=(s.get('category'),bool(preview),s.get('destination'),segment)
        c=self.plot
        w,h=c.winfo_width(),c.winfo_height()
        if w<10 or h<10:
            return
        if self.last_size!=(w,h) or path is not self.last_path or key!=getattr(self,'plot_key',None):
            self.plot_key=key
            self.last_size=(w,h)
            self.last_path=path
            c.delete('all')
            for x in range(w//2%35,w,35):
                c.create_line(x,0,x,h,fill='#172433')
            for y in range(h//2%35,h,35):
                c.create_line(0,y,w,y,fill='#172433')
            if path is None:
                text='等待导航路线' if s.get('category')=='road' else '等待路线'
                c.create_text(w/2,h/2,text=text,font=(FONT,10),fill=MUTED)
                return
            coords=-path.xyz[:,[0,2]]
            scale=min((w-46)/max(1,np.ptp(coords[:,0])),(h-32)/max(1,np.ptp(coords[:,1])))
            self.xy=(coords-(coords.min(0)+coords.max(0))*.5)*scale+np.array([w/2,h/2])
            a=self.xy[::max(1,len(coords)//1000)]
            closed=getattr(path,'closed',False)
            pts=np.vstack((a,self.xy[0 if closed else -1])).ravel().tolist()
            for thickness,color in ((8,'#152f3c'),(4,'#245165'),(2,'#68a9bd' if preview or path is not segment else MINT)):
                c.create_line(*pts,width=thickness,fill=color,joinstyle='round',capstyle='round')
            if not closed:
                journey.draw_handovers(c,path,self.xy,3.2)
                if path is not segment:
                    cut=min(len(self.xy)-1,max(1,int(np.searchsorted(path.s,segment.length))))
                    c.create_line(*self.xy[:cut+1].ravel(),fill=MINT,width=3,joinstyle='round')
                    x,y=self.xy[cut]
                    c.create_oval(x-4,y-4,x+4,y+4,fill=AMBER,outline=PLOT)
                x,y=self.xy[-1]
                c.create_oval(x-4,y-4,x+4,y+4,fill=AMBER,outline=PLOT,width=1)
        pose=s.get('pose')
        if path is not None and pose is not None and not preview:
            i=min(len(self.xy)-1,max(0,int(np.searchsorted(path.s,pose.s))))
            x,y=self.xy[i]
            c.delete('vehicle')
            c.create_oval(x-7,y-7,x+7,y+7,fill='#244755',outline=BLUE,tags='vehicle')
            c.create_oval(x-3,y-3,x+3,y+3,fill=TEXT,outline='',tags='vehicle')

    def refresh(self):
        if self.stop:
            return
        try:
            self.render()
        finally:
            if not self.stop:
                self.root.after(90,self.refresh)

    def render(self):
        if self.demo:
            s=self.demo.advance()
        else:
            self.session.heartbeat=time.monotonic()
            s=self.session.state
        self.current=s
        self.ticket=s.get('offer')
        self.offer_game=self.session.game if self.ticket and self.session else None
        f=s.get('frame') or {}
        road=s.get('category')=='road'
        writing=s.get('writing',False)
        pending=s.get('pending')
        cmd=s.get('cmd')
        if self.map and not self.map.closed and not road:
            self.map.close()
        self.plot_route(s)
        if s.get('map_requested',0)!=self.map_seen:
            self.map_seen=s.get('map_requested',0)
            if road and not writing and not pending and f.get('speed',99)<1. and evo_io.game_foreground():
                self.choose()
        self.tag.configure(text='离线模拟' if self.demo else '城市 NOA' if road else '单人刷圈' if f else '单人')
        name,remaining=route_info(s)
        self.track.configure(text=name)
        if road and not self.map_btn.winfo_manager():
            self.map_btn.pack(side='right')
        elif not road and self.map_btn.winfo_manager():
            self.map_btn.pack_forget()
        self.speed.configure(text=f"{f['speed']:.0f}" if 'speed' in f else '—')
        self.route_stats.configure(text=remaining)
        action,text=primary(s,bool(self.demo),self.error)
        self.action=action
        risk=warning(s)
        hint='请在 EVO 中按 Ctrl + F7 确认' if action=='confirm' and time.monotonic()<self.focus_notice else ''
        if not action and not self.demo:
            if self.error:
                hint='地图读取失败'
            elif self.session.game and f and s.get('fg',True) and (not road or s.get('destination')):
                hint=blocker(s)
        if risk or hint:
            self.status.configure(text=risk or hint,fg=RED if risk else MUTED)
            if not self.status.winfo_manager():
                self.status.pack(fill='x',before=self.start,pady=(7,0))
        elif self.status.winfo_manager():
            self.status.pack_forget()
        self.start.configure(state='normal' if action else 'disabled',text=text,
            bg=AMBER if action=='cancel' else MINT if action else '#223041')
        record=s.get('record')
        source='手动最佳圈' if record else '优化走线' if (s.get('attack_info') or {}).get('accepted') else '赛道计算'
        if road:
            source=traffic_label(s.get('density','?'))
            lane='标线' if s.get('marked') else '地图车道' if s.get('map_lock') else '待定位'
            target=f'目标 {cmd.target:.0f} km/h' if cmd and writing else ''
            detail='   ·   '.join(filter(None,(f.get('car'),source,lane,target)))
            zones='地图与遥测' if s.get('empty_road') else s.get('surround','') or s.get('vision_note','')
        else:
            detail='   ·   '.join(filter(None,(f.get('car'),source if s.get('path') else '',
                               f"已完成 {s.get('completed',0)} 圈" if f else '')))
            zones='   ·   '.join(filter(None,(
                '手动最佳 '+lap_time(record) if record else '',
                '上一圈 '+lap_time(s['last']) if s.get('last') else '',
                '模拟基准 '+lap_time(s['pb']) if s.get('pb') else '')))
        self.detail.configure(text=detail)
        self.zones.configure(text=zones)
        self.bottom.configure(text=self.error or '\n'.join(filter(None,(
            s.get('msg'),s.get('vision_note') if road and s.get('surround') else '',self.catalog))))
        if self.demo:
            return
        if not writing and not pending and time.monotonic()>=self.next_device:
            self.next_device=time.monotonic()+3.
            self.device=profile_check.check()
            self.ffb_retry=bool(self.session.game and LogFollower().ffb_retry())
        device=self.device.message
        attention=not self.device.matched
        if self.ffb_retry and not attention:
            device='vJoy 力反馈反复重试，请检查输入'
            attention=True
        if f and all(isinstance(f.get(k),(float,int)) and .488<=f[k]<=.512 for k in ('gas','brake')):
            device='油门和刹车均约 50%，请停车检查踏板输入'
            attention=True
        if s.get('active') and s.get('axis') is not None:
            device=f"转向   指令 {s['axis']:+.1%}   回读 {f.get('steer',0):+.1%}"
        self.device_label.configure(text=device,
                                    fg=MINT if s.get('active') or not attention else AMBER)
        self.chase.set(bool(s.get('chase')))
        self.tail.configure(state='normal' if road and f.get('speed',99)<1. and not writing and not pending else 'disabled')
        self.overlay.sync(s)
        self.binding_label.configure(text=(('Ctrl + F8 地图    ' if road else '')+'Ctrl + F7 确认    F10 交还    ·    '+self.session.keys.label))
        self.allow.config(text='关闭本地学习' if self.session.learning else '开启本地学习')
        self.data_state.configure(text='手动圈存本机' if self.session.learning else '学习已关闭')
        for btn in (self.bind_btn,self.clear,self.allow,self.community):
            btn.configure(state='disabled' if writing or pending else 'normal')
        self.new_profile.configure(state='disabled' if writing or pending or self.active else 'normal')
        self.map_btn.configure(state='normal' if road and not writing and not pending else 'disabled')

    def quit(self):
        self.stop=True
        if self.session:
            self.session.release.set()
            self.session.stop.set()
            self.session.lookout.end.set()
        if self.map and not self.map.closed:
            self.map.close()
        if self.worker:
            self.worker.join(timeout=.9)
        self.root.destroy()


def diagnose(file,cache=None):
    """Read-only. Never opens a wheel, polls buttons or observes images."""
    result={'writing':False,'profile_on_disk':profile_check.check().code,'ffb_retry':LogFollower().ffb_retry()}
    def rejected():
        raise AssertionError('只读自检禁止申请控制器')
    reader=evo_io.Reader()
    session=Assistant(wheel_factory=rejected)
    session.save=lambda:None
    session.capture=lambda *a:None
    try:
        import trackdata
        snapshot=maps_cache.current(cache) if cache else maps_cache.current()
        trackdata._session_archive=snapshot
        session.places=snapshot.locations
        session.events=LogFollower()
        result['poi_count']=len(snapshot.locations)
        result['cars']=len(snapshot.cars[0])
        result['layouts']=sum(bool(r['closed'] and not r['pit']) for r in snapshot.lines.values())
        result['roads']=snapshot.meta['road_count']
        n=0
        for _ in range(40):
            f=reader.read()
            if f and f['live']:
                n+=1
                session.step(f,time.monotonic(),fg=False)
                if session.state['writing']:
                    raise AssertionError('只读自检不应输出')
                if n>=32:
                    break
            time.sleep(.03)
        result.update(live_frames=n,mode=session.category,traffic=session.density,
                      status=session.message,vjoy_dll=(Path(os.environ['ProgramFiles'])/'vJoy/x64/vJoyInterface.dll').is_file())
        if f and n and session.eifel:
            result.update(slots=f['active_cars'],telemetry_only=road_block(f,session.density),
                          lane_lock=session.road_lock.aligned,markings=session.road_lock.marked,
                          offer=bool(session.ticket),guard=session.road_issue)
            if session.native:
                result['native_poi']=session.native['name']
                guide=session.path or (session.preview or {}).get('path')
                if guide:
                    overview=getattr(guide,'overview',None) or guide
                    offset=getattr(getattr(session.driver,'pose',None),'s',0.)
                    result.update(route_m=round(overview.length-offset,1),preview_only=bool(session.preview),
                                  current_section_m=round(guide.length-offset,1),section_only=bool(getattr(guide,'section_only',False)),
                                  landmark_gap_m=round(native_nav.gap(overview,session.native['point']),1))
            try:
                import navigation
                navigation._graph().source(np.array([f[k] for k in 'xyz']),f['yaw'])
                result['lane']='识别到当前车道'
            except ValueError as e:
                result['lane']=str(e)
                import entryhint
                origin=[f[k] for k in 'xyz']
                ref=entryhint.nearest(*origin,f['yaw'])
                if ref:
                    result['preview_gap_m']=round(math.dist(origin,ref[:3]),1)
        result['ok']=True
    except Exception as err:
        result['error']=str(err)
    finally:
        session.nav_pool.shutdown(wait=False,cancel_futures=True)
        reader.close()
    file.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')
    return 0 if result.get('ok') else 1


def smoke(file):
    """Runs without a visible window, driver, controller, game or player data."""
    result={}
    try:
        root=tk.Tk()
        root.withdraw()
        app=Panel(root,demo=True,smoke=True)
        app.press()
        for _ in range(1800):
            app.demo.advance()
            if not app.demo.active:
                break
        app.render()
        result['demo']=app.demo.trial.finished
        result['laps']=app.demo.laps
        app.quit()
        result['vision']=None
        if MODEL.is_file():
            from traffic_vision import Detector
            model=Detector(MODEL)
            result['vision']=len(model.detect_road(np.zeros((540,960,3),np.uint8),True))==0
        from road_paint import detect
        import cv2
        road=np.full((540,960,3),76,np.uint8)
        empty=not detect(road)
        cv2.fillConvexPoly(road,np.int32([(522,286),(526,286),(709,451),(692,451)]),(222,222,222))
        result['markings']=bool(empty and detect(road))
        result['ok']=bool(result['vision'] is not False and result['markings'] and result['laps']==1)
    except Exception:
        import traceback
        result['error']=traceback.format_exc()
    file.write_text(json.dumps(result,ensure_ascii=False),encoding='utf-8')
    return 0 if result.get('ok') else 1


def profile_dialog(parent):
    title='Atlas  ·  单人驾驶预设'
    if not messagebox.askokcancel(title, '请先退出 EVO，并安装 vJoy。\n\n将用本机当前按键设置与新识别的虚拟设备创建独立预设。'
                                  '\n不会替换已有预设、自动应用或上传资料。\n\n继续生成吗？',
                                  parent=parent, default='cancel'):
        return 2
    try:
        from fresh_profile import create_profile
        result=create_profile()
    except Exception as e:
        messagebox.showwarning(title,str(e),parent=parent)
        return 1
    messagebox.showinfo(title,'已在本机创建预设。\n'+str(result)+'\n\n打开 EVO，在控制设置中载入「Atlas Solo 013」。'
                        '\n先检查转向、油门、刹车、离合和换挡，再试单人练习。',parent=parent)
    return 0


if __name__=='__main__':
    if os.name=='nt':
        ctypes.windll.user32.SetProcessDPIAware()
    if len(sys.argv)==3 and sys.argv[1]=='--smoke':
        raise SystemExit(smoke(Path(sys.argv[2])))
    # Public launcher. The synthetic loop never opens a game or input device.
    if sys.argv[1:] not in ([], ['--demo']):
        raise SystemExit("Usage: copilot.py [--demo] or copilot.py --smoke RESULT.json")
    screen=tk.Tk()
    gui=Panel(screen,demo=True)
    screen.mainloop()
