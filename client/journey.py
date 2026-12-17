"""Route picking in EVO world coordinates. No files or web tiles exported."""
import tkinter as tk
from tkinter import ttk
from concurrent.futures import ThreadPoolExecutor
import math
import re
import time
import numpy as np
import navigation as nav
from city_noa import handover_zones
import entryhint
from fleet import profile
from pilot import ROAD_MIN_KMH,ROAD_MAX_KMH

BG='#0b1017'
PANEL='#121d29'
FG='#e8f3fa'
SUB='#98adc1'
MINT='#81ecc4'
BLUE='#75ceff'
WARN='#ffc084'
ENTRY='#ff973f'
LANDMARK='#d6a8ff'
FONT='Microsoft YaHei UI'
MAX_ROAD_GAP=100.
_NUMBER=r'[+-]?(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)'
_PAIR=re.compile(rf'({_NUMBER})(?:\s*[,，]\s*|\s+[-–—]\s+|\s+)({_NUMBER})')


def draw_handovers(canvas,path,points,width):
    """Highlight manual crossings only. Map geometry cannot certify paint."""
    for start,end,_ in handover_zones(path):
        left=max(0,int(np.searchsorted(path.s,start,side='right'))-1)
        right=min(len(points),int(np.searchsorted(path.s,end))+1)
        part=points[left:right]
        if len(part)<2 or np.linalg.norm(part[-1]-part[0])<width:
            x,y=points[min(left,len(points)-1)]
            r=width*.6
            canvas.create_oval(x-r,y-r,x+r,y+r,fill=ENTRY,outline='')
        else:
            canvas.create_line(*part.ravel(),fill=ENTRY,width=width,capstyle='round',joinstyle='round')


def parse_coordinates(text):
    """A spaced dash in EVO's X - Z display separates two signed numbers."""
    match=_PAIR.fullmatch(text.strip().replace('−','-')) if isinstance(text,str) else None
    if not match:
        raise ValueError('请输入 X 和 Z，例如 125.50, 275.25')
    point=tuple(map(float,match.groups()))
    if not all(math.isfinite(n) and abs(n)<=1_000_000 for n in point):
        raise ValueError('坐标超出可用范围，请核对 X 和 Z')
    return point


def nearest_road(point,tree):
    """Match navigation.endpoint's lane samples, including beyond its 100 m limit."""
    if len(point)!=2 or not all(map(math.isfinite,point)):
        raise ValueError('道路选点无效')
    if tree is None:
        # Compatibility with a map constructed without the optional hover index.
        nearest=nav.snap(*point)
    else:
        _,index=tree.query(point)
        nearest=tuple(map(float,tree.data[int(index)]))
    gap=math.dist(point,nearest)
    if not math.isfinite(gap):
        raise ValueError('未找到有效车道')
    return nearest,gap


def gap_text(gap):
    return f'{gap:.1f} 米' if gap<1000 else f'{gap/1000:.2f} 公里'


def assets():
    return nav.map_lines(),nav.map_lines(False),nav.labels()


def _map_assets():
    # Construct the graph in the existing background worker. Hovering only
    # queries an in-memory spatial index, never the game or its files.
    return (*assets(),nav._graph().tree)


def _pose(f):
    if not f:
        return None
    try:
        pose=tuple(float(f[k]) for k in ('x','y','z','yaw'))
    except (KeyError,TypeError,ValueError):
        return None
    return pose if all(map(math.isfinite,pose)) else None


def entry_pose(f):
    """An approximate lane may be used for display, never for steering."""
    origin=_pose(f)
    return entryhint.preview(*origin) if origin else None


def native_target(value):
    """Take a detached snapshot of the game's landmark, never a road endpoint."""
    if not isinstance(value,dict):
        return None
    try:
        key,name,stamp=value['key'],value['name'],value['stamp']
        if not all(isinstance(v,str) for v in (key,name,stamp)) or not key.strip():
            return None
        if not isinstance(value['point'],(list,tuple)):
            return None
        x,z=map(float,value['point'])
        if not all(map(math.isfinite,(x,z))):
            return None
        return dict(key=key,name=' '.join(name.split()) or key,point=(x,z),stamp=stamp)
    except (KeyError,TypeError,ValueError,OverflowError):
        return None


def preview(origin,selected,car,pose=None):
    """An alternative stays separate until the driver explicitly previews it."""
    p=None
    # Map-only fallback. Navigation and the driving session still require
    # actual lane localisation and never receive this virtual starting pose.
    if pose is not None:
        pose=entryhint.preview(*pose) or pose
    try:
        p=(nav.plan(*pose,selected,car) if pose is not None
           else nav.plan_from_map(origin,selected,car))
        if p.arrives and not p.limited:
            return p,None,''
        reason='前方转弯或坡度超出当前车辆余量'
    except ValueError as err:
        reason=str(err)
    try:
        alternative=nav.suggest(origin,selected,car,pose=pose,reason=reason,partial=p)
    except ValueError:
        alternative=None
    return None,alternative,reason


def distance_text(metres):
    return f'{metres:.0f} 米' if metres<1000 else f'{metres/1000:.2f} 公里'


def turns(path):
    """Collapse duplicate instructions at closely spaced junction samples."""
    result=[]
    for s,label in getattr(path,'junctions',()):
        if label=='直行':
            continue
        if result and s-result[-1][0]<25. and label==result[-1][1]:
            continue
        result.append((s,label))
    return result


class Map:
    @property
    def solo_mode(self):
        return getattr(self.app,'solo_mode',False)

    @property
    def handover_hint(self):
        return '上路后按 Ctrl + F7 确认' if self.solo_mode else '游戏前台按 F9 接管或交还'

    def __init__(self,app):
        self.app=app
        self.s=app.session
        self.win=w=tk.Toplevel(app.root)
        w.title('EVO Atlas   /   埃菲尔 • 路线规划')
        w.geometry('%dx%d'%(min(1190,w.winfo_screenwidth()-66),min(770,w.winfo_screenheight()-92)))
        w.minsize(850,530)
        w.configure(bg=BG)
        bar=tk.Frame(w,bg=BG)
        bar.pack(side='top',fill='x',padx=15,pady=(10,7))
        tk.Label(bar,text='EIFEL  /  导航',font=(FONT,14,'bold'),fg=MINT,bg=BG).pack(side='left')
        self.note=tk.StringVar(value='正在索引本地道路…')
        tk.Label(w,textvariable=self.note,font=(FONT,10),fg=WARN,bg=BG,anchor='w',justify='left',
                 wraplength=795).pack(side='bottom',fill='x',padx=20,pady=9)
        self.canvas=c=tk.Canvas(w,bg='#101923',highlightthickness=0)
        right=tk.Frame(w,bg=PANEL,width=264)
        right.pack(side='right',fill='y',padx=(0,15))
        right.pack_propagate(False)
        c.pack(side='left',fill='both',expand=True,padx=(15,10))
        def button(parent,title,fn,hot=False):
            b=tk.Button(parent,text=title,command=fn,font=(FONT,10,'bold'),fg=MINT if hot else FG,
                    bg='#194438' if hot else '#223448',borderwidth=0,activebackground='#284853',activeforeground=FG,
                    cursor='hand2',pady=4,padx=8)
            if parent==bar:
                b.pack(side='right',padx=4)
            else:
                b.pack(fill='x',padx=14,pady=3)
            return b
        button(bar,'全图',self.fit)
        button(bar,'回到车辆',self.follow)
        button(bar,'重新读取',self.load)
        button(bar,'山路推荐',self.scenic)
        if self.solo_mode:
            button(bar,'游戏地标',self.restore_native)
        button(bar,'输入坐标',self.coordinates,True)
        def label(text,weight=False):
            lab=tk.Label(right,text=text,font=(FONT,10,'bold' if weight else 'normal'),fg=FG if weight else SUB,
                         bg=PANEL,wraplength=232,justify='left',anchor='w')
            lab.pack(fill='x',padx=15,pady=(4,2))
            return lab
        label('01    选目的地',True)
        self.instruction=label('单击或 Ctrl＋单击道路选点。滚轮缩放，右键平移。')
        self.places=places=ttk.Combobox(right,state='readonly',height=10,style='A.TCombobox',font=(FONT,10))
        places.pack(fill='x',padx=13,pady=6,ipady=1)
        places.set('定位到城镇…')
        places.bind('<<ComboboxSelected>>',self.town)
        self.summary=label('未设目的地')
        self.confirm=button(right,'设为目的地',self.commit,True)
        button(right,'清除终点' if self.solo_mode else '清除终点 · 沿路巡航',self.reset)
        label('02    巡航速度上限   km/h',True)
        self.kmh=tk.IntVar(value=round(self.s.cruise_limit))
        low=min(ROAD_MIN_KMH,self.kmh.get()) if self.solo_mode else 20.
        tk.Scale(right,variable=self.kmh,from_=low,to=ROAD_MAX_KMH,
            orient='horizontal',bg=PANEL,fg=FG,
            highlightthickness=0,borderwidth=0,troughcolor='#263748',activebackground=MINT,
            command=lambda v:setattr(self.s,'cruise_limit',float(v))).pack(fill='x',padx=14)
        label('选点仅预览，接管需另行确认。')
        self.turn=label(self.handover_hint,True)
        self.turn.configure(fg=MINT)
        self.pending_fit=None
        c.bind('<Configure>',self.resized)
        c.bind('<Button-1>',self.choose)
        c.bind('<Control-Button-1>',self.choose)
        c.bind('<Motion>',self.hover)
        c.bind('<Leave>',self.unhover)
        c.bind('<Button-3>',lambda e:setattr(self,'origin',(e.x,e.y,self.center.copy())) if self.lines else None)
        c.bind('<B3-Motion>',self.pan)
        c.bind('<MouseWheel>',self.zoom)
        self.pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='Atlas map')
        self.center=np.zeros(2)
        self.scale=1.
        self.lines=[]
        self.labels=[]
        self.start=self.end=self.path=None
        self.alternative=self.original=None
        self.reach_job=self.reach_pose=None
        self.reach_time=0.
        self.entry=None
        self.native=None
        self.handpicked=False
        self.road_tree=self.requested=self.anchor=None
        self.cursor=self.dialog=None
        self.access=[]
        self.render=None
        self.origin=None
        self.closed=False
        self.job=None
        w.protocol('WM_DELETE_WINDOW',self.close)
        w.bind('<Escape>',lambda event:self.close())
        self.load()
        self.update()

    def load(self):
        if self.job:
            return
        self.pending_fit=None
        if not self.handpicked:
            self.native=None
            self.clear_preview()
            self.start=self.end=None
            self.summary.config(text='未设目的地')
        self.clear_access()
        self.lines=self.zone=self.labels=[]
        self.canvas.delete('all')
        self.note.set('正在读取游戏本地路网…')
        self.road_tree=None
        self.job=self.pool.submit(_map_assets)
        self.job_kind='load'

    def actual(self):
        f=self.s.state.get('frame')
        return f if self.s.eifel and _pose(f) is not None else None

    def clear_preview(self):
        self.path=self.alternative=self.original=None
        self.requested=self.anchor=None
        self.confirm.configure(text='设为目的地')

    def begin_manual(self):
        # A map click always wins, even when the preview worker is already
        # running. Detach the old future so it cannot publish a stale result.
        if self.job and self.job_kind!='load':
            self.job.cancel()
            self.job=None
        self.handpicked=True
        self.native=None

    def restore_native(self):
        f=self.actual()
        if not self.lines or not f or not native_target(self.s.state.get('native')):
            self.note.set('暂无可预览的游戏地标。可先在游戏地图选择地标并开始导航。')
            return
        self.begin_manual()
        self.clear_preview()
        self.handpicked=False
        self.start=self.end=None
        self.sync_native(f)

    def sync_native(self,f):
        if not self.solo_mode or self.handpicked or self.job or not f:
            return
        item=native_target(self.s.state.get('native'))
        if not item:
            if self.native:
                self.clear_preview()
                self.native=self.end=None
                self.summary.config(text='未设目的地')
                self.note.set('游戏地标已取消，现有导航保持不变。')
                self.schedule()
            return
        if self.native and (self.native['key'],self.native['point'])==(item['key'],item['point']):
            return
        if not self.native and (self.start is not None or self.end is not None or self.path):
            return
        self.clear_preview()
        self.native=item
        self.start=self.end=None
        self.entry=entry_pose(f)
        self.summary.config(text='游戏地标 · '+item['name'][:32])
        self.note.set('正在寻找公路上的候选停车点，当前导航保持不变。')
        self.job_kind='native'
        self.job=self.pool.submit(preview,None,item['point'],self.s.car,self.entry or _pose(f))
        self.schedule()

    def display_native(self,result):
        path,alternative,reason=result
        if not path and alternative:
            path=alternative.path
        name=self.native['name'][:32]
        if not path or not path.arrives or path.limited or path.destination is None:
            self.summary.config(text='游戏地标 · '+name+'\n未找到可达停车点')
            self.note.set((reason or '公路段无法确认')+'。当前导航未更改，可在图上手选终点。')
            self.fit(initial=True)
            return
        self.display_route(path)
        gap=math.dist(self.end,self.native['point'])
        self.summary.config(text=f'游戏地标 · {name}\n候选停车点距地标 {gap:.1f} 米\n公路段 {path.length/1000:.2f} 公里')
        self.confirm.configure(text='采用候选停车点')
        self.note.set('紫色为游戏地标，绿色为候选停车点。仅预览公路段，未更改导航。停车点至地标需自行确认通路。')
        self.fit(initial=True)

    def clear_access(self):
        if self.reach_job:
            self.reach_job.cancel()
        self.reach_job=self.reach_pose=None
        self.access=[]

    def refresh_access(self,f):
        previous=self.entry
        self.entry=entry_pose(f) if self.solo_mode and f else None
        pose=self.entry or _pose(f)
        if bool(previous)!=bool(self.entry):
            self.clear_access()
            self.schedule()
        if self.reach_job and self.reach_job.done():
            try:
                self.access=self.reach_job.result()
            except (OSError,ValueError,LookupError):
                self.access=[]
            self.reach_job=None
            self.schedule()
        if pose and not self.reach_job:
            now=time.monotonic()
            if self.reach_pose and now-self.reach_time<3.:
                return
            if (self.reach_pose and math.dist(pose[:3],self.reach_pose[:3])<20
                    and abs(pose[3]-self.reach_pose[3])<.35):
                return
            self.reach_time=now
            self.reach_pose=pose
            self.reach_job=self.pool.submit(nav.reachable,pose=pose)
        elif not pose and self.reach_pose:
            self.clear_access()
            self.schedule()

    def display_route(self,path):
        if self.solo_mode and getattr(path,'turnout',False):
            self.path=None
            raise ValueError('停车区出口需手动通过。请驶上道路后重新选点。')
        self.path=path
        self.end=path.destination
        detail=[f'{distance_text(s)}后{name}' for s,name in turns(path)[:2]]
        if hasattr(path,'ascent_m'):
            detail=[f'累计爬升 {path.ascent_m:.0f} 米']+detail[:1]
        prefix='公路段 ' if getattr(self,'entry',None) else ''
        self.summary.config(text=f'{prefix}{path.length/1000:.2f} km   ·   {len(turns(path))} 次转向\n'+'\n'.join(detail))
        self.schedule()

    def display_manual(self,result):
        path,alternative,reason=result
        if path:
            # The planner may end on the opposite lane of the SAME road.
            # Its targets() allows at most 10 m. Never hide a second remap.
            if (not path.arrives or path.limited or path.destination is None or
                    not math.dist(self.anchor,path.destination)<=10.01):
                self.path=self.end=None
                self.summary.config(text='终点与所选道路不符')
                self.note.set('未更改目的地。请放大地图后重新选择道路。')
                self.schedule()
                return
            self.display_route(path)
            gap=math.dist(self.requested,self.end)
            self.summary.config(text=f'公路段 {distance_text(path.length)}  ·  {len(turns(path))} 次转向\n'
                                     f'终点距选点 {gap_text(gap)}')
            if gap>3.:
                self.original=self.requested
                self.confirm.configure(text='采用道路终点')
            note='路外只预览。请手动上路后按 Ctrl + F7 确认。' if self.entry else '请核对线路后再设为目的地。'
            self.note.set(f'道路终点距选点 {gap_text(gap)}。'+note)
        elif alternative:
            self.alternative=alternative
            self.end=self.requested
            gap=gap_text(math.dist(self.requested,alternative.path.destination))
            self.summary.config(text=f'原选点不可达\n建议终点距选点 {gap}\n行驶 {distance_text(alternative.path.length)}')
            self.confirm.configure(text='预览建议终点')
            self.note.set(f'{reason}。建议点距原选点直线 {gap}，尚未更改目的地。')
        else:
            gap=gap_text(math.dist(self.requested,self.anchor))
            self.end=self.requested
            self.summary.config(text=f'距最近车道 {gap}\n没有可达的建议终点')
            self.note.set(reason+'。请在蓝色道路上重新选点。')
        self.schedule()

    def scenic(self):
        if not self.lines or (self.job and self.job_kind!='native'):
            return
        f=self.actual()
        if self.solo_mode and not f:
            self.note.set('请先回到单人自由驾驶。')
            return
        if not f and self.start is None:
            self.note.set('请先在图上选择起点，再点「山路推荐」。')
            return
        self.begin_manual()
        self.clear_preview()
        self.end=None
        if f:
            self.start=None
            self.entry=entry_pose(f) if self.solo_mode else None
        self.job_kind='scenic'
        self.note.set('正在按车道方向、海拔起伏和弯道寻找推荐路线…')
        self.job=self.pool.submit(nav.scenic,self.start,
            self.s.car if f else profile(self.app.boxes[1].get()),pose=self.entry or _pose(f))
        self.schedule()

    def update(self):
        if self.closed:
            return
        if self.job and self.job.done():
            job,self.job=self.job,None
            try:
                result=job.result()
                if self.job_kind=='load':
                    lines,zone,self.labels,self.road_tree=result
                    self.lines=[np.array(p) for p in lines if len(p)>1]
                    self.zone=zone
                    if not self.lines:
                        raise ValueError('未读取到路网')
                    self.places.configure(values=[x[0] for x in self.labels])
                    self.fit(initial=True)
                    self.note.set('蓝色道路按方向连通，绿色为预览路线，橙色路口请手动通过。实际标线由前视感知确认。')
                elif self.job_kind=='native':
                    self.display_native(result)
                elif self.job_kind=='scenic':
                    self.display_route(result)
                    self.note.set('推荐路线从橙色候选上路点开始。请先选定终点，再手动驶上公路。' if self.entry else
                                  '已按道路起伏和弯道生成推荐。请确认路线，点「设为目的地」才会应用。')
                else:
                    self.display_manual(result)
            except Exception as exc:
                self.path=None
                self.summary.config(text='无法确认连续路线')
                self.note.set(str(exc)[:80])
                self.schedule()
        if self.lines:
            f=self.actual()
            self.sync_native(f)
            self.refresh_access(f)
            self.draw_vehicle(f)
            if f:
                if self.entry:
                    x,_,z,_=self.entry
                    gap=math.hypot(x-f['x'],z-f['z'])
                    self.instruction.config(text=f'路外只预览。橙色上路点距车约 {gap:.0f} 米，请手动驶入车道。')
                else:
                    self.instruction.config(text='单击或 Ctrl＋单击道路选点。滚轮缩放，右键平移。')
                st=self.s.state
                p,pose=st.get('path'),st.get('pose')
                if self.entry:
                    self.turn.config(text=self.handover_hint,fg=ENTRY)
                elif self.solo_mode and not st.get('active'):
                    self.turn.config(text=self.handover_hint,fg=MINT)
                elif p and pose:
                    self.turn.config(text=prompt(p,pose.s),fg=MINT)
        self.win.after(240,self.update)

    def draw_vehicle(self,f):
        self.canvas.delete('driver')
        if not f:
            return
        self.pin((f['x'],f['z']),MINT,'本车','driver')
        if self.entry:
            x,_,z,a=self.entry
            dx,dy=self.project(np.array([x,z]))
            # Only a short tangent arrow. Never connect the off-road car
            # and this lane with a line across unobserved terrain.
            self.canvas.create_oval(dx-6,dy-6,dx+6,dy+6,fill=ENTRY,outline=BG,tags='driver')
            self.canvas.create_line(dx,dy,dx+26*math.sin(a),dy-26*math.cos(a),
                                    width=3,fill=ENTRY,arrow='last',tags='driver')
            self.canvas.create_text(dx-9,dy+15,text='候选上路点',anchor='e',fill=ENTRY,
                                    font=(FONT,9,'bold'),tags='driver')

    def focus_vehicle(self,f,scale):
        self.center=np.array([f['x'],f['z']],dtype=float)
        self.scale=scale
        if self.solo_mode:
            self.entry=entry_pose(f)
            if self.entry:
                point=np.array([self.entry[0],self.entry[2]])
                gap=np.linalg.norm(point-self.center)
                self.center=(self.center+point)/2.
                self.scale=max(scale,min(5.,95./max(1.,gap)))
        self.schedule()

    def resized(self,event):
        if self.pending_fit is not None and event.width>=120 and event.height>=120:
            self.fit(initial=self.pending_fit)
        else:
            self.schedule()

    def fit(self,initial=False):
        if not self.lines:
            return
        w,h=self.canvas.winfo_width(),self.canvas.winfo_height()
        # A warm cache can arrive before Tk has allocated the canvas.
        if w<120 or h<120:
            self.pending_fit=initial
            return
        self.pending_fit=None
        f=self.actual() if initial else None
        if initial and getattr(self,'native',None):
            points=[self.native['point']]
            if f:
                points.append((f['x'],f['z']))
            data=np.array(points)
            if self.path:
                data=np.vstack((data,self.path.xyz[:,[0,2]]))
        elif f:
            p=self.s.state.get('path')
            if p is None or not p.road:
                self.focus_vehicle(f,.25)
                return
            data=np.vstack(([f['x'],f['z']],p.xyz[:,[0,2]]))
        else:
            data=np.vstack(self.zone if initial and len(self.zone) else self.lines)
        self.center=(data.max(axis=0)+data.min(axis=0))/2.
        padding=160 if initial and getattr(self,'native',None) else 96
        self.scale=float(np.clip(min((w-padding)/max(1,np.ptp(data[:,0])),(h-108)/max(1,np.ptp(data[:,1]))),.008,.65))
        self.schedule()

    def follow(self):
        f=self.actual()
        if not f:
            self.note.set('等待进入埃菲尔单人驾驶。' if self.solo_mode else '离线时可点选起点和终点预览。')
            return
        self.focus_vehicle(f,max(.38,self.scale))

    def town(self,e):
        i=self.places.current()
        if 0<=i<len(self.labels):
            self.center=np.array(self.labels[i][1:],float)
            self.scale=max(.3,self.scale)
            self.schedule()
            self.note.set('已定位到城镇周围。请点选具体道路。')

    def project(self,arr):
        return (self.center-arr)*self.scale+[self.canvas.winfo_width()/2,self.canvas.winfo_height()/2]

    def pin(self,xz,color,label,tag='route'):
        x,y=self.project(np.array(xz))
        c=self.canvas
        c.create_oval(x-6,y-6,x+6,y+6,fill=color,outline=BG,width=2,tags=tag)
        c.create_text(x+10,y-12,text=label,fill=color,anchor='w',font=(FONT,10,'bold'),tags=tag)

    def native_pins(self):
        c=self.canvas
        x,y=self.project(np.array(self.native['point']))
        c.create_polygon(x,y-9,x+9,y,x,y+9,x-9,y,fill=LANDMARK,outline=BG,width=2)
        # Put the two captions on opposite sides even when their markers
        # coincide at country scale. No assumed access road to the landmark.
        upper=self.end is None or y<=self.project(np.array(self.end))[1]
        def caption(px,py,label,above,color):
            if not -8<=px<=c.winfo_width()+8:
                return
            px=max(70,min(c.winfo_width()-70,px))
            c.create_text(px,py+(-19 if above else 19),text=label,fill=color,font=(FONT,10,'bold'))
        caption(x,y,'游戏地标',upper,LANDMARK)
        if self.end is not None:
            dx,dy=self.project(np.array(self.end))
            c.create_oval(dx-5,dy-5,dx+5,dy+5,fill=MINT,outline=BG,width=1)
            gap=math.dist(self.end,self.native['point'])
            caption(dx,dy,f'候选停车点 · {gap:.1f} 米',not upper,MINT)

    def schedule(self):
        if self.render is not None:
            self.win.after_cancel(self.render)
        self.render=self.win.after(28,self.draw)

    def draw(self):
        self.render=None
        if self.closed or not self.lines:
            return
        c=self.canvas
        c.delete('all')
        w,h=c.winfo_width(),c.winfo_height()
        for lines,color,weight in [(self.lines,'#374959',1.3),(self.zone,'#7797ad',1.8),(self.access,BLUE,2.1)]:
            for a in lines:
                pts=(self.center-a)*self.scale+[w/2,h/2]
                if pts[:,0].max()<0 or pts[:,1].max()<0 or pts[:,0].min()>w or pts[:,1].min()>h:
                    continue
                c.create_line(*pts.ravel(),fill=color,width=weight,joinstyle='round',capstyle='round')
                if lines is self.access and self.scale>.45:
                    self.arrows(pts,w,h)
        if self.path:
            pts=self.project(self.path.xyz[:,[0,2]])
            c.create_line(*pts.ravel(),fill='#153933',width=8)
            c.create_line(*pts.ravel(),fill=MINT,width=3.6)
            if self.solo_mode:
                draw_handovers(c,self.path,pts,5.)
        occupied=[(5,5,246,44),(12,h-57,155,h)]
        for label,x,z in self.labels:
            px,py=self.project(np.array([x,z]))
            if not (0<px<w and 0<py<h):
                continue
            item=c.create_text(px,py,text=label,fill=FG,font=('Segoe UI',10,'bold'))
            a,b,r,d=c.bbox(item)
            if a<1 or b<1 or r>=w or d>=h or any(a<x2 and r>x1 and b<y2 and d>y1 for x1,y1,x2,y2 in occupied):
                c.delete(item)
            else:
                occupied.append((a-6,b-4,r+6,d+4))
        if self.start is not None:
            self.pin(self.start,BLUE,'起点')
        if self.native:
            self.native_pins()
        elif self.end is not None:
            self.pin(self.end,FG if self.entry else WARN,'原选点' if self.alternative else '目的地')
        if self.alternative:
            self.pin(self.alternative.path.destination,MINT,'建议终点')
        if self.original is not None:
            x,y=self.project(np.asarray(self.original))
            c.create_oval(x-5,y-5,x+5,y+5,outline=WARN,width=2)
            c.create_text(x-9,y+13,text='原选点',anchor='e',fill=WARN,font=(FONT,10,'bold'))
        if self.path and self.solo_mode:
            c.create_rectangle(10,10,243,39,fill=BG,outline='#2d495f')
            c.create_text(20,24,text='绿线仅预览',fill=MINT,anchor='w',font=(FONT,9))
            c.create_text(116,24,text='橙色路口需手动',fill=ENTRY,anchor='w',font=(FONT,9))
        elif self.access:
            c.create_rectangle(10,10,239,38,fill=BG,outline='#2d495f')
            c.create_text(20,24,text='蓝色为方向连通，选点后核对车型',fill=BLUE,anchor='w',font=(FONT,9))
        metres=min([5,10,20,50,100,200,500,1000,2000,5000],key=lambda x:abs(100-x*self.scale))
        c.create_line(20,h-20,20+metres*self.scale,h-20,width=3,fill=FG)
        c.create_text(20,h-36,anchor='w',text=f'{metres} m',fill=FG)
        self.draw_vehicle(self.actual())
        if getattr(self,'cursor',None) is not None:
            self.hover(self.cursor)

    def arrows(self,pts,w,h):
        d=np.r_[0.,np.cumsum(np.linalg.norm(np.diff(pts,axis=0),axis=1))]
        if d[-1]<40:
            return
        for s in np.arange(min(d[-1]*.5,70.),d[-1]-7.,140.):
            a,b=np.column_stack([np.interp([s-6,s+6],d,col) for col in pts.T])
            if 0<=b[0]<=w and 0<=b[1]<=h:
                self.canvas.create_line(*a,*b,fill='#e4f8ff',width=1.6,arrow='last',arrowshape=(7,8,4))

    def pan(self,e):
        if self.origin:
            x,y,start=self.origin
            self.center=start+np.array([e.x-x,e.y-y])/self.scale
            self.schedule()

    def world(self,e):
        return self.center-np.array([e.x-self.canvas.winfo_width()/2,e.y-self.canvas.winfo_height()/2])/self.scale

    def zoom(self,e):
        val=self.world(e)
        self.scale=float(np.clip(self.scale*(1.3 if e.delta>0 else 1/1.3),.008,8.))
        self.center+=val-self.world(e)
        self.schedule()

    def unhover(self,e=None):
        self.cursor=None
        self.canvas.delete('coords')

    def hover(self,e):
        self.cursor=e
        c=self.canvas
        c.delete('coords')
        if self.road_tree is None or not self.lines:
            return
        point=self.world(e)
        _,gap=nearest_road(point,self.road_tree)
        label=f'X {point[0]:.2f}   Z {point[1]:.2f}    距车道约 {gap_text(gap)}'
        item=c.create_text(c.winfo_width()-16,c.winfo_height()-21,anchor='e',
                           text=label,font=(FONT,10),tags='coords',fill=FG if gap<=MAX_ROAD_GAP else WARN)
        box=c.bbox(item)
        if box:
            x,y,r,b=box
            panel=c.create_rectangle(x-7,y-4,r+7,b+4,fill=BG,outline='#2d495f',tags='coords')
            c.tag_lower(panel,item)

    def coordinates(self):
        if self.dialog is not None:
            self.dialog.lift()
            return
        if not self.lines:
            self.note.set('请等本地道路加载完成，再输入坐标。')
            return
        self.dialog=d=tk.Toplevel(self.win)
        d.title('Atlas  /  输入坐标')
        d.transient(self.win)
        d.configure(bg=PANEL)
        d.resizable(False,False)
        def cancel(event=None):
            self.dialog=None
            d.destroy()
            return 'break'
        tk.Label(d,text='道路坐标   X   Z',font=(FONT,12,'bold'),fg=MINT,bg=PANEL).pack(
            anchor='w',padx=18,pady=(16,5))
        tk.Label(d,text='例如 125.50 - 275.25，或用逗号、空格分隔。\n负数请将负号紧贴数字。',
                 justify='left',font=(FONT,10),bg=PANEL,fg=SUB).pack(anchor='w',padx=18)
        entry=tk.Entry(d,font=('Consolas',13),width=34,bg=BG,fg=FG,insertbackground=MINT,bd=0)
        entry.pack(fill='x',padx=18,pady=(12,6),ipady=6)
        status=tk.Label(d,text='仅在 Atlas 预览，不更改游戏地标。',font=(FONT,10),bg=PANEL,fg=SUB)
        status.pack(padx=18,anchor='w')
        def submit(event=None):
            try:
                point=parse_coordinates(entry.get())
                _,gap=nearest_road(point,self.road_tree)
                if gap>MAX_ROAD_GAP:
                    raise ValueError(f'距最近车道 {gap_text(gap)}，请在 100 米内选点。')
            except (OSError,ValueError) as exc:
                status.configure(text=str(exc),fg=WARN)
                return 'break'
            cancel()
            self.select_point(point,keep_start=True,focus=True)
            return 'break'
        for title,fn,fg in [('预览路线',submit,MINT),('取消',cancel,FG)]:
            tk.Button(d,text=title,command=fn,bg='#223448',fg=fg,font=(FONT,10,'bold'),
                      relief='flat',padx=12,cursor='hand2').pack(side='right',padx=(0,18),pady=14)
        d.bind('<Return>',submit)
        d.bind('<Escape>',cancel)
        d.protocol('WM_DELETE_WINDOW',cancel)
        entry.focus_set()

    def choose(self,e):
        self.select_point(self.world(e),keep_start=bool(getattr(e,'state',0)&5))

    def select_point(self,point,*,keep_start=False,focus=False):
        if not self.lines or (self.job and self.job_kind=='load'):
            return
        f=self.actual()
        if self.solo_mode and not f:
            self.note.set('请先回到单人自由驾驶。')
            return
        try:
            requested=tuple(map(float,point))
            selected,gap=nearest_road(requested,getattr(self,'road_tree',None))
        except (OSError,ValueError) as exc:
            self.note.set(str(exc))
            return
        self.begin_manual()
        self.clear_preview()
        if gap>MAX_ROAD_GAP:
            self.end=None
            self.original=requested
            self.summary.config(text=f'选点离路过远\n距最近车道 {gap_text(gap)}')
            self.note.set('未更改目的地。请在距道路 100 米内选点。')
            self.schedule()
            return
        if focus:
            self.center=(np.array(requested)+selected)/2
            self.scale=max(.8,min(4.,110./max(1.,gap)))
        if not f and (self.start is None or self.end is not None and not keep_start):
            self.start,self.end=selected,None
            self.clear_access()
            self.reach_job=self.pool.submit(nav.reachable,selected)
            self.note.set(f'起点距选点 {gap_text(gap)}。请选择终点，或点「山路推荐」。')
            self.summary.config(text='等待选择终点')
        else:
            self.requested,self.anchor=requested,selected
            self.end=selected
            self.job_kind='plan'
            self.summary.config(text=f'距最近车道 {gap_text(gap)}')
            self.note.set('正在按道路方向计算可达路线…')
            if f:
                self.start=None
                self.entry=entry_pose(f) if self.solo_mode else None
            self.job=self.pool.submit(preview,self.start,selected,
                self.s.car if f else profile(self.app.boxes[1].get()),self.entry or _pose(f))
        self.schedule()

    def commit(self):
        if self.alternative and not self.job:
            alt=self.alternative
            if self.solo_mode and getattr(alt.path,'turnout',False):
                self.note.set('停车区出口需手动通过。请驶上道路后重新选点。')
                return
            self.original,self.alternative=self.end,None
            self.display_route(alt.path)
            self.confirm.configure(text='采用建议终点')
            gap=math.dist(self.original,self.end)
            self.note.set(f'建议点距原选点直线 {gap_text(gap)}。点「采用建议终点」才会更改导航。')
            return
        if (self.path is None or self.end is None or not self.path.arrives or
                (self.solo_mode and getattr(self.path,'turnout',False)) or
                getattr(self.path,'limited',False) or self.job):
            self.note.set('先选一条可到达终点的路线。')
            return
        if self.solo_mode:
            if not self.actual():
                self.note.set('请在单人自由驾驶中选择终点。')
                return
            if self.native:
                live=native_target(self.s.state.get('native'))
                if not live or (live['key'],live['point'])!=(self.native['key'],self.native['point']):
                    self.note.set('游戏地标已变化，请核对最新的停车点。')
                    return
            self.s.set_target(tuple(self.end))
            self.note.set('路外只预览。请手动驶上道路，核对路线后按 Ctrl + F7 确认。' if self.entry else
                          '已提交目的地。请回游戏核对路线和车流，按 Ctrl + F7 确认。')
        else:
            self.s.destination=tuple(self.end)
            self.note.set('已设置目的地。进入自由驾驶后按当前位置重新规划。')
        if not self.solo_mode and not self.app.active:
            self.app.show_preview(self.path)

    def reset(self):
        self.begin_manual()
        self.clear_preview()
        self.clear_access()
        self.start=self.end=None
        if self.solo_mode:
            self.s.set_target(None)
        else:
            self.s.destination=None
        if self.job_kind in ('plan','scenic'):
            if self.job:
                self.job.cancel()
            self.job=None
        if self.solo_mode:
            self.summary.config(text='未设目的地')
            self.note.set('已清除目的地，等待选点')
        else:
            self.summary.config(text='沿路巡航')
            self.note.set('已清除目的地，巡航会尝试沿同向道路续接。')
        self.schedule()

    def close(self):
        if self.closed:
            return
        self.closed=True
        if self.render is not None:
            self.win.after_cancel(self.render)
        self.pool.shutdown(wait=False,cancel_futures=True)
        self.win.destroy()


def prompt(path,s):
    if getattr(path,'section_only',False):
        return f'距本段交还点 {max(0,path.length-s):.0f} 米'
    for pos,label in getattr(path,'junctions',()):
        if pos>s+2:
            return f'{pos-s:.0f} 米后{label}'
    return f'距{"目的地" if getattr(path,"arrives",False) else "路段终点"} {max(0,path.length-s):.0f} 米'
