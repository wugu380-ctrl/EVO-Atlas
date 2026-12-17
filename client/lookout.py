"""Opt-in EVO window observation and conservative single-camera following.

No desktop grabs, saved images, hooks, model downloads or network calls.
An image is not a 3D traffic table. Do not infer right-of-way from a clear image.
"""
from __future__ import annotations
from dataclasses import dataclass
from pathlib import Path
import ctypes as ct
from ctypes import wintypes as wt
import threading, time, math, zlib
import numpy as np
from traffic import Plan
import evo_io
import around_view


class FrontWindow:
    def __init__(self):
        u=ct.WinDLL('user32',use_last_error=True)
        g=ct.WinDLL('gdi32',use_last_error=True)
        self.u,self.g=u,g
        H,I,L=wt.HANDLE,ct.c_int,ct.c_uint32
        for dll,name,ret,args in (
            (u,'GetForegroundWindow',H,[]),(u,'GetDC',H,[H]),(u,'ReleaseDC',I,[H,H]),
            (u,'GetClientRect',I,[H,ct.POINTER(wt.RECT)]),
            (g,'CreateCompatibleDC',H,[H]),(g,'CreateCompatibleBitmap',H,[H,I,I]),
            (g,'SelectObject',H,[H,H]),(g,'SetStretchBltMode',I,[H,I]),
            (g,'StretchBlt',I,[H,I,I,I,I,H,I,I,I,I,L]),
            (g,'GetDIBits',I,[H,H,L,L,ct.c_void_p,ct.c_void_p,L]),
            (g,'DeleteObject',I,[H]),(g,'DeleteDC',I,[H])):
            fn=getattr(dll,name)
            fn.restype=ret
            fn.argtypes=args

    def read(self):
        u,g=self.u,self.g
        hwnd=u.GetForegroundWindow()
        rect=wt.RECT()
        if not hwnd or not evo_io.game_foreground() or not u.GetClientRect(hwnd,ct.byref(rect)):
            raise ValueError('请切回 EVO 驾驶画面')
        w,h=rect.right,rect.bottom
        if w<640 or h<360 or not 1.30<=w/h<=2.45:
            raise ValueError('请用单屏 16:9 或接近的画幅')
        W,H=960,round(960*h/w)
        src=u.GetDC(hwnd)
        if not src:
            raise ValueError('EVO 窗口暂不可读')
        dc=bmp=old=None
        try:
            dc=g.CreateCompatibleDC(src)
            bmp=g.CreateCompatibleBitmap(src,W,H)
            if not dc or not bmp:
                raise ValueError('无法建立前视缓冲区')
            old=g.SelectObject(dc,bmp)
            g.SetStretchBltMode(dc,3)
            if (not old or hwnd!=u.GetForegroundWindow() or not evo_io.game_foreground()
                or not g.StretchBlt(dc,0,0,W,H,src,0,0,w,h,0x00cc0020)):
                raise ValueError('前视窗口已变化')
            g.SelectObject(dc,old)
            old=None
            buffer=np.zeros((H,W,4),np.uint8)
            bi=(ct.c_int32*11)(40,W,-H,(32<<16)+1)
            if g.GetDIBits(dc,bmp,0,H,buffer.ctypes.data,ct.byref(bi),0)!=H or hwnd!=u.GetForegroundWindow():
                raise ValueError('未取得完整前视画面')
            return buffer[:,:,:3].copy()
        finally:
            if old:
                g.SelectObject(dc,old)
            if bmp:
                g.DeleteObject(bmp)
            if dc:
                g.DeleteDC(dc)
            u.ReleaseDC(hwnd,src)


@dataclass(frozen=True)
class Sample:
    at:float
    boxes:tuple
    width:int
    height:int
    good:int
    reason:str=''
    night:bool=False
    paint:bool=False
    presented:bool=False
    mirror:int|None=None
    cockpit:bool=False

    def issue(self,now):
        if self.reason:
            return self.reason
        if (not math.isfinite(now-self.at) or not -.025<=now-self.at<=.35
                or self.good<4 or self.width<=0 or self.height<=0):
            return '等待连续前视画面'
        return ''


class Lookout:
    def __init__(self,model:Path):
        self.model=model
        self.enabled=threading.Event()
        self.end=threading.Event()
        self.current=Sample(0,(),0,0,0,'前视未启动')
        self.worker=None
        self.epoch=0
        self.moving=False

    def start(self):
        if not self.enabled.is_set():
            self.current=Sample(0,(),0,0,0,'等待新的前视画面')
        if not self.worker:
            self.worker=threading.Thread(target=self.run,name='Atlas front view',daemon=True)
            self.worker.start()
        self.enabled.set()

    def pause(self):
        self.enabled.clear()
        self.epoch+=1
        self.current=Sample(0,(),0,0,0,'前视已暂停')

    def run(self):
        try:
            from traffic_vision import Detector
            from road_paint import detect as paint_visible
            det=Detector(self.model)
            from game_frames import Presented
            window=Presented(lambda:self.enabled.is_set() and not self.end.is_set())
            legacy=None
        except Exception:
            self.current=Sample(0,(),0,0,0,'前视模型未加载，请完整解压')
            return
        good=0
        last=None
        changed=0.
        previous=0.
        last_id=None
        lost=0
        rear=None
        rear_at=-math.inf
        epoch=self.epoch
        while not self.end.is_set():
            if not self.enabled.wait(.12):
                if window.control:
                    window.close()
                good=0
                continue
            stamp=time.monotonic()
            if epoch!=self.epoch or stamp-previous>.35:
                epoch=self.epoch
                good,last=0,None
                rear,rear_at=None,-math.inf
            previous=stamp
            try:
                if not evo_io.game_foreground():
                    if window.control:
                        window.close()
                    lost=0
                    legacy=None
                    raise ValueError('请切回 EVO 驾驶画面')
                if legacy is None:
                    try:
                        stamp,img,generation,seq=window.read()
                        lost=0
                        if (generation,seq)==last_id:
                            continue
                        last_id=(generation,seq)
                    except Exception:
                        lost+=1
                        if lost>=4:
                            window.close()
                            legacy=FrontWindow()
                        raise ValueError('等待 EVO 窗口的新画面')
                else:
                    img=legacy.read()
                h,w=img.shape[:2]
                roi=img[int(.33*h):int(.73*h):4,int(.21*w):int(.8*w):4]
                if roi.std()<7 or roi.mean()<9 or roi.mean()>247:
                    raise ValueError('未读到道路画面，请检查窗口显示模式')
                fingerprint=zlib.crc32(roi.tobytes())
                if fingerprint==last and (legacy is not None or self.moving):
                    if stamp-changed>.35:
                        raise ValueError('前视画面静止，请检查画面并手动低速直行后再确认')
                    # A single presented frame is not multiple observations.
                    self.end.wait(.045)
                    continue
                last,changed=fingerprint,stamp
                night=bool(np.median(roi)<52)
                boxes=around_view.verify_view(det,img,det.detect_road(img,night))
                if stamp-rear_at>=.36 and time.monotonic()-stamp<.13:
                    try:
                        rear=around_view.mirror_view(det,img)
                    except Exception:
                        rear=None
                    rear_at=stamp
                paint=bool(paint_visible(img,boxes))
                if epoch!=self.epoch or not self.enabled.is_set() or not evo_io.game_foreground():
                    continue
                if time.monotonic()-stamp>.3:
                    raise ValueError('前视处理超时')
                good+=1
                self.current=Sample(stamp,boxes,w,h,good,night=night,paint=paint,presented=legacy is None,
                                    mirror=rear if stamp-rear_at<.50 else None,cockpit=around_view.cockpit(img))
            except Exception as e:
                good=0
                if epoch!=self.epoch or not self.enabled.is_set():
                    continue
                msg=str(e) if isinstance(e,ValueError) else '当前显示模式无法读取前视'
                self.current=Sample(stamp,(),0,0,0,msg)
            self.end.wait(max(.005,.09-(time.monotonic()-stamp)))
        window.close()


@dataclass(frozen=True)
class _Box:
    at:float
    left:float
    right:float
    bottom:float
    top:float
    size:float
    label:str
    tail_candidate:bool=False

    @property
    def center(self):
        return (self.left+self.right)/2

    @property
    def margin(self):
        return .085+min(.19,max(0.,self.bottom-.46)*.65)

    @property
    def outside(self):
        return max(.5-self.right,self.left-.5)-self.margin

    def obstructed(self):
        # A close stationary lead and a chase-camera ego car can look identical.
        return (self.label in ('car','truck','bus') and self.bottom>=.77
                and self.top>=.37 and self.bottom-self.top>=.21
                and self.right-self.left>=.145 and abs(self.center-.5)<.105)


def chase_candidate(raw,width,height):
    """Geometry alone cannot identify the player's car. Keep this box for Following."""
    label,score,x1,y1,x2,y2=raw
    return (label=='car' and .70<=score<=1. and 0<=x1<x2<=width and 0<=y1<y2<=height
            and abs((x1+x2)/2-.5*width)<=.028*width
            and .28*width<=x2-x1<=.56*width
            and .49*height<=y1<=.66*height and y2>=.975*height
            and y2-y1>=.33*height)


def _observations(sample):
    w,h=sample.width,sample.height
    for raw in sample.boxes:
        label,score,x1,y1,x2,y2=raw
        if not (0<=score<=1 and 0<=x1<x2<=w and 0<=y1<y2<=h):
            raise ValueError('前视识别框异常')
        ratio=max((x2-x1)/w,.96*(y2-y1)/w)
        small=score>=.6 and abs(.5*(x1+x2)/w-.5)<.055 and ratio>=.012
        if score>=.3 and y2/h>=.32 and y1/h<=.84 and (ratio>=.016 or small):
            yield _Box(sample.at,x1/w,x2/w,y2/h,y1/h,ratio,label,chase_candidate(raw,w,h))


def _associate(tracks,boxes,stamp):
    """Short, one-to-one image tracks. No IDs or physical ranges are inferred."""
    available=[t for t in tracks if 0<stamp-t[-1].at<=.28]
    candidates=[]
    for i,box in enumerate(boxes):
        for j,track in enumerate(available):
            other=track[-1]
            dt=stamp-other.at
            dx=abs(box.center-other.center)
            dy=abs(box.bottom-other.bottom)
            change=abs(math.log(box.size/other.size))
            if dx<.022+.42*dt and dy<.045+.35*dt and change<.53:
                candidates.append((dx+dy+.08*change,i,j))
    used=set()
    matches={}
    for _,i,j in sorted(candidates):
        if i not in matches and j not in used:
            matches[i]=available[j]
            used.add(j)
    current=[(*matches.get(i,())[-7:],box) for i,box in enumerate(boxes)]
    return current,current+[track for j,track in enumerate(available) if j not in used]


def _sustained_growth(track):
    """Estimate optical expansion from two disjoint groups of observations.

    A few pixels of edge jitter can look like a fast closure on a small box.
    Check mean width, height and bottom movement on the same image track.
    """
    last=track[-1]
    recent=[b for b in track if last.at-b.at<=.61]
    if len(recent)<5:
        return 0.
    n=min(3,len(recent)//2)
    early,late=recent[:n],recent[-n:]
    dt=sum(b.at-a.at for a,b in zip(early,late))/n
    dy=sum(b.bottom-a.bottom for a,b in zip(early,late))/n
    if dt<.16 or dy<.002:
        return 0.
    dw=1.-sum(b.right-b.left for b in early)/sum(b.right-b.left for b in late)
    dh=1.-sum(b.bottom-b.top for b in early)/sum(b.bottom-b.top for b in late)
    return 0. if min(dw,dh)<.035 else (dw+dh)*.5/dt


def _trend(track):
    if len(track)<3:
        return False,0.
    first,mid,last=track[-3:]
    dt=last.at-first.at
    if not .11<=dt<=.38:
        return False,0.
    side=1 if first.center>.5 else -1
    dx=side*(first.center-last.center)
    inward=(side*(first.center-mid.center)>.004 and side*(mid.center-last.center)>.004)
    cut=(inward and dx>.022 and last.size>=.032 and first.outside>0
         and last.outside<min(.11,.55*dx/dt))
    # Relative expansion measured in the image, not a metric closing speed.
    growth=0.
    if (mid.size>first.size*1.02 and last.size>mid.size*1.02
            and last.size-first.size>=.004 and last.bottom>=first.bottom-.018):
        growth=(last.size-first.size)/(dt*last.size)
        if growth>.32 and .027<last.size<.060 and abs(last.center-.5)<.065:
            # Still react to a new lead expanding rapidly in both axes.
            rapid=len(track)<5 and all(
                b.size>a.size*1.065 and b.bottom-b.top>(a.bottom-a.top)*1.065
                for a,b in ((first,mid),(mid,last)))
            if not rapid:
                growth=min(growth,_sustained_growth(track))
    return cut,growth


def approach_cap(track, v, age):
    """Earlier braking for a small expanding lead in a wide field of view.

    Use growth in both dimensions over distinct observations. One oversized
    box must not create an emergency stop. The projected depth below is a
    conservative scale for selecting a speed bound, not a range readout.
    """
    if len(track)<3 or v<5.:
        return math.inf
    last=track[-1]
    if abs(last.center-.5)>.065+last.size*.35 or last.size>.11:
        return math.inf
    tail=[b for b in track if last.at-b.at<=.52]
    if len(tail)<3:
        return math.inf
    first=tail[0]
    duration=last.at-first.at
    if duration<.19 or abs(first.center-last.center)>.042:
        return math.inf
    width=last.right-last.left
    height=last.bottom-last.top
    dw=width/(first.right-first.left)-1.
    dh=height/(first.bottom-first.top)-1.
    if (min(dw,dh)<.035 or (dw+dh)*.5<max(.082,.295*duration)
            or last.bottom-first.bottom<.0014):
        return math.inf
    # Reject a lone jump. Require an intermediate change in at least one axis.
    if not any(b.size>first.size*1.024 or b.bottom-b.top>(first.bottom-first.top)*1.04
               for b in tail[1:-1]):
        return math.inf
    # For a distant fast approach the first three observations matter. For
    # other small central boxes confirm expansion before a full brake pulse.
    if (last.size<.060 and abs(last.center-.5)<=.065
            and not (v>=13. and last.size<.024) and _sustained_growth(track)<.32):
        return math.inf
    # Allow a 120-degree horizontal view for the earliest small targets.
    depth=.51/last.size
    usable=depth-5.2-v*(max(0.,age)+.35)
    if usable<=v*v/(2.*4.6):
        return 0.
    return max(0.,(depth-6.6)/1.65)


class Following:
    def __init__(self,chase=False):
        self._chase=bool(chase)
        self._reset()

    @property
    def chase(self):
        return self._chase

    @chase.setter
    def chase(self,enabled):
        if self._chase!=bool(enabled):
            self._chase=bool(enabled)
            self._reset()

    def _reset(self):
        self.hold_until=0.
        self.hold=None
        self.summary='等待连续前视画面'
        self.tracks=[]
        self.stamp=None
        self.shape=None
        self.moving=False
        self.limit=None
        self.mode='前视试验'
        self.blocked=False
        self.block_until=0.
        self._last_boxes=()
        self.zones=(0,0,0)
        self.risk=0.
        self.approach_until=-math.inf
        self.lead_brake=-math.inf
        self.standstill_lead=None
        self.departing=0
        self.last_lead=-math.inf
        self._forget_tail()

    def _forget_tail(self):
        self.tail_locked=False
        self._anchor=None
        self._seen=0

    def _tail(self,boxes,dt,v,engaged):
        # Only the explicitly selected chase view may learn a silhouette, and
        # only while stopped, before consent. Never learn a new lead on the move.
        candidates=[b for b in boxes if b.tail_candidate]
        if len(candidates)!=1:
            self._forget_tail()
            return None
        box=candidates[0]
        anchor=self._anchor
        if anchor is not None and (dt>.20 or abs(box.center-anchor.center)>.009
                or abs(box.size-anchor.size)>.012 or abs(box.top-anchor.top)>.014
                or abs(box.bottom-anchor.bottom)>.010):
            self._forget_tail()
        if not self.tail_locked:
            if engaged or not 0<=v<1./3.6:
                self._forget_tail()
                return None
            if self._anchor is None:
                self._anchor=box
            self._seen+=1
            self.tail_locked=self._seen>=8 and box.at-self._anchor.at>=.65
        return box if self.tail_locked else None

    def _update(self,sample,v,cap,engaged,age=0.):
        shape=sample.width,sample.height
        dt=0. if self.stamp is None else sample.at-self.stamp
        if self.shape!=shape or dt>.35:
            self._reset()
            dt=0.
        elif dt<0:
            self._forget_tail()
            raise ValueError('前视画面时间异常')
        elif dt==0:
            if self.chase and self._last_boxes!=tuple(sample.boxes):
                self._forget_tail()
                raise ValueError('同帧识别结果冲突，请重新确认视角')
            return
        try:
            boxes=list(_observations(sample))
        except (TypeError,ValueError) as exc:
            self._forget_tail()
            raise ValueError('前视识别框异常') from exc
        if self.chase:
            self._last_boxes=tuple(sample.boxes)
            tail=self._tail(boxes,dt,v,engaged)
            if tail is not None:
                # Keep every other detection, including a lead over the roof.
                boxes=[b for b in boxes if b is not tail]
        tracks,self.tracks=_associate(self.tracks,boxes,sample.at)
        self.zones,self.risk=around_view.sectors(tracks)
        self.stamp,self.shape=sample.at,shape
        self.moving=self.moving or v>1.
        if any(b.obstructed() for b in boxes):
            self.block_until=sample.at+.75
        self.blocked=sample.at<self.block_until
        limit,mode=cap,'前视试验'
        lead=None
        for track in tracks:
            box=track[-1]
            cut,growth=_trend(track)
            if sample.cockpit and not cut and around_view.outside_windshield(box):
                continue
            if box.outside>0 and not cut:
                continue
            if (abs(box.center-.5)<.065 and box.size>=.038 and
                    (lead is None or box.size>lead.size)):
                lead=box
            candidate=max(0.,(.92/box.size-6.6)/1.65)
            if len(track)>=2 and abs(box.center-.5)<.055:
                # Start trimming speed before we have enough history to tell
                # a slow-moving lead from a stationary one.
                depth=.51/box.size
                reserve=max(0.,depth-5.2-v*(max(0.,age)+.35))
                candidate=min(candidate,max(10.75,math.sqrt(9.2*reserve)))
                # Keep limiting close-range creep even below the minimum speed
                # for approach_cap. Otherwise the car can accelerate again.
                if box.size>=.056:
                    candidate=min(candidate,max(0.,(depth-5.2)/1.2))
            if box.size>=.126 or box.bottom>.77:
                candidate=0.
            reason='前视跟停' if candidate<.65 else '前视减速'
            if cut:
                candidate=min(candidate,.69*cap)
                reason='侧向切入'
            if growth>.32 and box.size>.027:
                candidate=min(candidate,cap*max(0.,1.-1.45*growth))
                reason='前车接近'
            bound=approach_cap(track,v,age)
            if bound<=0:
                # A brief increase in brake pressure must not be integrated as
                # a target of zero for several seconds when the lead is moving.
                self.approach_until=sample.at+.24
            elif bound<candidate:
                candidate=bound
                reason='前车接近'
            if candidate<limit:
                limit,mode=candidate,reason
        if lead:
            self.last_lead=sample.at
            if v>1. and (limit<.65 or sample.at<self.approach_until):
                self.lead_brake=sample.at
            if self.standstill_lead is None and v<.28 and (limit<.65 or sample.at-self.lead_brake<3.):
                self.standstill_lead=lead
            anchor=self.standstill_lead
            if anchor:
                away=(lead.size<anchor.size*.95 and lead.bottom<anchor.bottom-.002
                      and lead.bottom-lead.top<(anchor.bottom-anchor.top)*.95)
                self.departing=self.departing+1 if away else 0
                if self.departing>=3:
                    self.standstill_lead=None
                    self.hold=None
                    self.lead_brake=-math.inf
                    self.departing=0
        else:
            self.departing=0
            if sample.at-self.last_lead>1.05:
                if self.standstill_lead and engaged:
                    raise ValueError('跟停目标丢失')
                self.standstill_lead=None
        if self.standstill_lead:
            limit,mode=0.,'前视跟停'
        # Hold on brief misses. Advance timers only on new images, not faster control polls.
        if self.hold is not None and sample.at<self.hold_until and self.hold<limit:
            limit,mode=self.hold,'前视保持'
        elif limit<cap:
            self.hold=limit
            self.hold_until=sample.at+(1.05 if limit<.65 else .55)
        else:
            self.hold=None
        if self.limit is not None and limit>self.limit:
            limit=min(limit,self.limit+2.2*dt)
            if limit<cap and mode=='前视试验':
                mode='前视缓释'
        self.limit,self.mode=limit,mode

    def evaluate(self,sample,now,kmh,level,engaged=None):
        problem=sample.issue(now)
        if problem:
            self._reset()
            self.summary=problem
            raise ValueError(problem)
        cap={'none':75,'off':75,'low':65,'medium':60,'normal':60,'high':55}.get(level,50)/3.6
        v=kmh/3.6
        self._update(sample,v,cap,engaged,now-sample.at)
        if self.chase and not self.tail_locked and not (engaged and self.limit==0.):
            self.summary='未锁定本车车尾，请停车保持跟车视角，或切回车头视角'
            raise ValueError(self.summary)
        if self.blocked and not (self.moving if engaged is None else engaged):
            self.summary='疑似自车或近车遮挡，请切换无遮挡车头视角'
            raise ValueError(self.summary)
        limit=min(self.limit,cap)
        brake=min(1.,max(0.,(v-limit)*.13)) if limit<v-.65 else 0.
        if limit<.1:
            brake=max(.32,brake)
        count=sum(self.zones)
        prefix='低光增强' if getattr(sample,'night',False) else '前视试验'
        self.summary=f'{prefix} · 检出 {count} 个目标'
        if self.risk>=.80:
            self.summary+=' · 注意接近或切入'
        if self.tail_locked:
            self.summary+=' · 已锁定本车车尾'
        if self.mode!='前视试验':
            self.summary+=f' · {self.mode}'
        if sample.at<self.approach_until and v>4.:
            return Plan(0,0.,1.,'前车接近',None,count)
        return Plan(0,limit,brake,self.mode,None,count)


def junction_guard(path,pose,plan,kmh):
    """No blind intersection entry, side traffic cannot be verified by a front view."""
    if getattr(path,'turnout',False):
        raise ValueError('请手动驶入道路后再确认')
    from city_noa import junction_distance
    remaining=junction_distance(path,pose.s)
    if remaining<6.:
        raise ValueError('路口需人工观察侧方来车，请手动通过')
    if remaining<90.:
        cap=math.sqrt(max(0.,2.*2.8*(remaining-11.)))
        if cap<=plan.cap:
            brake=max(plan.brake,min(1.,max(0.,kmh/3.6-cap)*.15))
            if cap<.1:
                brake=max(.32,brake)
            return Plan(0,cap,brake,'路口前停车交还',None,plan.count)
    return plan
