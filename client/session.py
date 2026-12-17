"""Single output owner. UI and control run independently. Recording never claims a wheel."""
from __future__ import annotations
from collections import deque
from dataclasses import asdict
from pathlib import Path as File
import json, math, time, threading, traceback
import numpy as np
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
from fleet import profile,save_car,installed,segments,Recorder,DATA,pit_exception
from pilot import Path,Driver,Calibrator
import evo_io
import runlog
from steering_check import ParkedCheck, SteeringWatch, expected


def eligible(f):
    if not f or not f.get('live') or f.get('online') or f.get('ai'):
        return False
    if f.get('solo'):
        return True
    return bool(f.get('traffic') and f.get('opponents') and
                len(f['opponents'])+1==f.get('active_cars'))


def directions(f,car,destination):
    import navigation
    path=navigation.plan(f['x'],f['y'],f['z'],f['yaw'],destination=destination,profile=car)
    if getattr(path,'turnout',False):
        if not f.get('solo') or f.get('traffic') or f.get('online') or f.get('ai') or f['speed']>1.:
            raise ValueError('出发点仅支持单人无车流静止起步')
    return path


class Echo:
    """Require a changed input on a later physical frame before claiming active status."""
    def __init__(self,f,now,axis_limit=1.):
        self.axis_limit=axis_limit
        self.first=now
        self.initial=self.feedback(f)
        self.history=deque(maxlen=48)
        self.seen=f['packet']
        self.ok=False
        self.bad=None
        self.down_at=None
        self.blip_start=self.neutral_at=None
        self.blip_gear=None
        self.cut_throttle=False

    def shift_feedback(self,f,previous,now,recent,excess):
        """A rev match can be visible in physics before the gear changes in graphics.

        This is only a veto on acceleration. Never replace a steering/brake sample,
        extend the independent Echo timeout or send an extra paddle press.
        """
        self.cut_throttle=False
        gear=f.get('gear',-1)
        prior=previous[1].get('gear',-1) if previous and 0<=now-previous[0]<=.15 else -1
        paddle=self.down_at is not None and 0<=now-self.down_at<=.25
        automatic=f.get('auto_gear') and f.get('auto_clutch')
        # The first physics sample in N can already report zero torque,
        # before this controller has had a chance to command zero throttle.
        if (excess and automatic and gear==0 and prior>=1 and f.get('speed',0)>8.
                and self.blip_start is None and recent[-1][1]>.26 and recent[-1][2]<.02
                and f['gas']<=.02 and f['brake']<.02):
            self.cut_throttle=True
            return True
        # Verify braking at entry. During the shift the planner may already
        # have released the brake, for example just before a corner apex.
        braking=self.blip_start is not None or (recent[-1][2]>.04 and f['brake']>.025)
        eligible=(f.get('speed',0)>8 and (paddle or (automatic and braking))
                  and recent[-1][1]<=.01 and 0<=f['gas']<=.76)
        if self.blip_start is not None and (not eligible or now-self.blip_start>.24
                or now<self.blip_start or gear not in (0,self.blip_gear)
                or (self.neutral_at is not None and gear!=0)):
            self.blip_start=self.neutral_at=self.blip_gear=None
            return False
        if self.blip_start is None:
            if not eligible or prior<2 or gear not in (0,prior) or (gear and not excess):
                return False
            self.blip_start=now
            self.blip_gear=prior
        if gear==0 and self.neutral_at is None:
            self.neutral_at=now
        # Without a requested downshift the gear must actually enter N promptly.
        if self.neutral_at is None and not paddle and now-self.blip_start>.05:
            self.blip_start=self.blip_gear=None
            return False
        self.cut_throttle=True
        return True

    def feedback(self,f):
        return f['steer'],f['gas'],f['brake']

    def check(self,f,now):
        if not self.ok and now-self.first>2.25:
            raise ValueError('游戏未确认方向或踏板变化，请核对 vJoy 绑定')
        if self.seen==f['packet']:
            return
        self.seen=f['packet']
        actual=self.feedback(f)
        for stamp,request in reversed(self.history):
            if now-stamp>.32:
                break
            if min(abs(actual[0]),abs(request[0]))>.05 and actual[0]*request[0]<0:
                continue
            agree=all(abs(a-b)<e for a,b,e in zip(actual,request,(.16,.22,.22)))
            changed=any(abs(b-c)>.065 and (b-c)*(a-c)>.45*(b-c)**2
                        for a,b,c in zip(actual,request,self.initial))
            if agree and (self.ok or changed):
                self.ok=True
                self.bad=None
                return
        if self.ok:
            if self.bad is None:
                self.bad=now
            if now-self.bad>.42:
                raise ValueError('游戏与指令持续不符，已交还')

    def sent(self,cmd,now):
        if getattr(cmd,'down',False):
            self.down_at=now
        self.history.append((now,(expected(cmd.steer,self.axis_limit),cmd.gas,cmd.brake)))


def project(path,f,hint=None):
    return path.locate(f['x'],f['y'],f['z'],f['yaw'],hint)


def check_pose(f,pose,starting=False):
    if f.get('in_box'):
        raise ValueError('请先驶出车库，沿维修通道摆正')
    if f['gear']<0 or f.get('wrong_way'):
        raise ValueError('倒挡或逆行，已交还')
    if f['speed']>10 and f['gear']==0 and starting:
        raise ValueError('请先挂前进挡')
    if f['tyres_out']>=(2 if starting else 4) and not f.get('pit'):
        raise ValueError('当前车轮已越界')
    if pose.dist>(6.2 if starting else 8.8) or abs(pose.yaw_error)>(.69 if starting else 1.0):
        raise ValueError('当前车位或朝向与路线不符')


class Session:
    def __init__(self,wheel_factory=evo_io.Wheel,storage=DATA):
        self.factory=wheel_factory
        self.storage=storage
        self.message='等待 EVO 本地驾驶'
        self.car=self.driver=self.rec=self.wheel=self.uid=self.path=None
        self.main=self.pit=self.learn=self.prev=None
        self.custom=[]
        self.road_guide=False
        self.echo=None
        self.verify_steering=wheel_factory is evo_io.Wheel
        self.probe=self.steering=None
        self.settling=False
        self.pace=.86
        self.use_wet=False
        self.use_custom=False
        self.background=False
        self.road_assist=False
        self.cruise_limit=48.
        self.destination=None
        self.target_used=None
        self.nav_pool=ThreadPoolExecutor(max_workers=1,thread_name_prefix='Atlas route')
        self.future=None
        self.nav_stamp=-100.
        self.replans=0
        self.race_assist=True
        self.attack=False
        self.attack_info=None
        self.chosen=None
        self.last_mode=None
        self.eifel=False
        self.next_note=''
        self.pit_manual=None
        self.state={}
        self.saved_at=0.
        self.planned=0.
        self.connected=False
        self.stop=threading.Event()
        self.release=threading.Event()
        self.heartbeat=time.monotonic()
        self.last_guide=0.
        self.stationary=None
        self.recording_log=None
        self.measurement=False
        self.started_at=0.
        self.progress=None
        self.pending_lap=None

    def save(self):
        pass

    def drop(self,msg):
        if self.future:
            self.future.cancel()
            self.future=None
        wheel,self.wheel=self.wheel,None
        self.echo=None
        self.probe=self.steering=None
        self.message=msg
        if self.driver:
            self.driver.demand=None
            self.driver.reset_launch()
        self.settling=False
        try:
            if wheel is not None:
                wheel.close()
        except Exception as e:
            self.message='请检查方向盘释放状态 · '+str(e)
        finally:
            if self.recording_log:
                self.recording_log.close()
                self.recording_log=None

    def route(self,path,guide=False):
        self.path=path
        self.road_guide=guide
        self.driver=Driver(path,self.car,self.pace,self.use_wet) if path else None
        self.pit_manual=pit_exception(self.driver) if path and path.pit else None
        if self.driver:
            self.driver.cruise_limit=self.cruise_limit
        self.target_used=self.destination if guide else None
        self.next_note=''

    def refresh_route(self,f,now,pose):
        """Continue the same trip. Swap a plan only where both routes agree with the car."""
        p=self.path
        dest=self.destination
        changed=self.target_used!=dest
        far=pose.dist>1.55 or abs(pose.yaw_error)>.37
        need=changed or far or (dest is None and p.length-pose.s<210 and getattr(p,'extendable',True))
        if self.future and self.future.done():
            future,self.future=self.future,None
            if self.request_dest!=dest:
                return
            try:
                fresh=future.result()
                match=project(fresh,f)
                if match.dist>1.85 or abs(match.yaw_error)>.39:
                    raise ValueError('新路线与当前位置不符')
                if not changed and not far and fresh.length-match.s<=p.length-pose.s+30:
                    self.next_note='前方路线中断，将在终点停车'
                    return
                prev=self.driver
                self.route(fresh,True)
                self.driver.demand=prev.demand
                self.driver.last=prev.last
                self.driver.shift=prev.shift
                self.driver.down=prev.down
                self.driver.launch=prev.launch
                for key in ('armed','neutral_tries','neutral_time','neutral_packet','neutral_start','neutral_pulse'):
                    setattr(self.driver,key,getattr(prev,key))
                self.driver.pose=match
                self.planned=-100.
                self.replans+=1
            except Exception as exc:
                if changed or far:
                    raise ValueError('重规划失败，已交还 · '+str(exc))
                self.next_note='前方不能续接，将停车交还'
            return
        if need and not self.future and now-self.nav_stamp>(.45 if changed or far else 5.):
            self.request_dest=dest
            self.nav_stamp=now
            self.future=self.nav_pool.submit(directions,dict(f),deepcopy(self.car),dest)

    def connect(self,f,uid,now):
        self.drop('已识别新场次')
        self.save()
        self.uid=uid
        self.rec=self.pending_lap=self.prev=self.progress=None
        self.main=self.pit=None
        self.last_mode=self.chosen=self.attack_info=None
        self.route(None)
        self.car=profile(f['car'],measured=False,data=self.storage)
        self.learn=Calibrator(self.car)
        self.custom=[]
        self.eifel='eifel' in f['track'].lower() or 'freeroam' in f['layout'].lower().replace(' ','')
        try:
            self.main,self.pit=installed(f['track'],f['layout'])
            if f.get('track_length') and abs(self.main.length/f['track_length']-1)>.09:
                self.main=self.pit=None
                raise ValueError('游戏标称长度与路线不符')
            self.message='已加载本地赛道，按 F9 接管'
        except (OSError,LookupError,ValueError) as e:
            self.message=f'{e} · F8 可录制道路'
        self.saved_at=now
        self.last_guide=-1000.

    def pick(self,f,now):
        if self.rec:
            return
        if self.custom and (self.use_custom or not self.main and not self.eifel):
            options=[]
            for p in self.custom:
                a=project(p,f)
                if a.dist<7 and abs(a.yaw_error)<.75 and (p.closed or p.length-a.s>6):
                    options.append((a.dist+4*abs(a.yaw_error),p))
            if options:
                p=min(options,key=lambda z:z[0])[1]
                if self.path is not p:
                    self.route(p)
                    self.message='已匹配自录路线，F9 可接管'
                return
            if self.use_custom:
                self.route(None)
                self.message='请回到已录路段，或取消优先自录'
                return
        if self.main:
            mode=self.attack,self.pace,bool(self.use_wet or f.get('wiper') or f.get('rain'))
            if mode!=self.last_mode:
                self.chosen=self.main
                self.attack_info=None
                if self.attack and self.main.closed and self.main.width is not None:
                    import attack
                    self.chosen,self.attack_info=attack.optimize(self.main,self.car,mode[1],mode[2])
                self.last_mode=mode
            path=self.pit if f['pit'] else self.chosen
            if self.path is not path:
                self.route(path)
                self.message='等待驶入已测通道' if not path else '路线已就绪，F9 可接管'
            return
        if self.eifel:
            if self.path and self.road_guide and self.target_used==self.destination:
                pose=project(self.path,f)
                if pose.dist<4 and (self.destination is not None or self.path.length-pose.s>90) and abs(pose.yaw_error)<.8:
                    return
            if self.path and self.target_used!=self.destination:
                self.last_guide=-100.
            self.route(None)
            if now-self.last_guide>2.:
                self.last_guide=now
                try:
                    self.route(directions(f,None,self.destination),True)
                    self.message='已定位 · F9 开始巡航' if self.road_assist else '已定位 · 打开「公路巡航」后按 F9'
                    if self.road_assist and getattr(self.path,'turnout',False):
                        self.message='出发点左转 · 确认无车流后按 F9'
                except (ValueError,LookupError,OSError,ImportError) as e:
                    self.message='路网未定位 · '+str(e)
        else:
            self.route(None)

    def capture(self,f,now,mark):
        if f.get('traffic'):
            self.rec=self.pending_lap=None
            if mark:
                self.message='录制个人道路请使用本地单车'
            return
        if mark:
            self.pending_lap=None
            if self.rec:
                r,self.rec=self.rec,None
                p=r.finish(self.storage)
                self.custom.insert(0,p)
                self.route(None)
                self.message=f'已保存 {p.length:.0f} 米自录路线'
            else:
                self.rec=Recorder(f)
                self.route(None)
                self.message='正在录制 · F8 保存，F10 取消'
        if self.rec:
            self.rec.add(f,now)
            if self.rec.bad:
                self.rec=None
                self.message='车位跳变或驶出道路，本段已取消'
            return
        # For a future unknown lap layout, learn only a full, clean, continuous crossing.
        progress=f.get('progress')
        if not self.main and not self.eifel and not self.custom and progress is not None:
            crossing=self.progress is not None and self.progress>.96 and progress<.04
            if crossing:
                old,self.pending_lap=self.pending_lap,Recorder(f)
                if old and not old.bad and old.travel>250:
                    old.add(f,now)
                    p=old.finish(self.storage,closed=True)
                    self.custom.insert(0,p)
                    self.pending_lap=None
                    self.message='已建立本地完整圈'
            if self.pending_lap:
                self.pending_lap.add(f,now)
                if f['pit'] or f.get('invalid') and .02<progress<.99:
                    self.pending_lap.bad=True
            self.progress=progress

    def activate(self,f,pose,now,fg):
        if not fg:
            raise ValueError('请在 EVO 驾驶画面按 F9')
        if self.road_guide and not self.road_assist:
            raise ValueError('请先在驾驶台开启「公路巡航」')
        if self.road_guide and not getattr(self,'confirmed_road_path',False):
            trial=directions(f,self.car,self.destination)
            pose=project(trial,f)
            if abs(pose.error)>1.2 or pose.dist>2.1 or abs(pose.yaw_error)>.35 or f['speed']>65:
                raise ValueError('请先对正当前车道并降至 65 km/h 以下')
            if trial.length-pose.s < 15+(f['speed']/3.6)**2/(2*min(3.2,self.car.braking*.61)):
                raise ValueError('前方连续道路不足以减速')
            self.route(trial,True)
        if self.rec or not self.driver:
            raise ValueError('没有已匹配的路线')
        if not eligible(f):
            raise ValueError('未确认本地玩家与车辆位置')
        if f.get('traffic') and not self.race_assist:
            raise ValueError('本地 AI 辅助未开启')
        if f.get('traffic') and f.get('control_lock_time',0)>.01:
            raise ValueError('发车锁定尚未结束，解锁后按 F9')
        check_pose(f,pose,True)
        if f['pit'] and not (self.path.pit or self.path in self.custom):
            raise ValueError('维修区路线未确认')
        if not self.path.closed and self.path.length-pose.s<8:
            raise ValueError('距离路段终点太近')
        self.driver.demand=self.driver.last=None
        self.stationary=None
        self.driver.reset_launch(armed=True)
        self.settling=(f['speed']<1 and abs(f['gas']-.5)<.012 and abs(f['brake']-.5)<.012)
        self.echo=Echo(f,now,self.car.axis_limit)
        if self.verify_steering or getattr(self,'live_clock',False):
            self.steering=SteeringWatch()
            if abs(f['speed'])<=.45:
                self.probe=ParkedCheck(self.car.axis_limit)
        self.before_output(now)
        self.wheel=self.factory()
        self.message='核对 EVO 实际输入…'

    def before_output(self,now):
        pass

    def tick(self,f,now,*,toggle=False,panic=False,mark=False,fg=True):
        if panic or (toggle and self.wheel):
            self.rec=self.pending_lap=None
            self.drop('已交还驾驶')
            return
        if not eligible(f):
            if self.connected:
                self.drop('实时遥测中断或场次变化，已交还')
                self.save()
            self.connected=False
            self.rec=self.pending_lap=self.prev=self.progress=self.uid=None
            self.route(None)
            if f and not f.get('solo'):
                self.message='联机场次不输出' if f.get('online') else f.get('traffic_error') or '尚未核实本地车辆位置'
            return
        uid=(f['track'],f['layout'],f['car'],f['player_id'],f.get('session'),f.get('session_name'),bool(f.get('traffic')),f.get('slot'))
        if self.uid!=uid:
            self.connect(f,uid,now)
            toggle=False
        self.connected=True
        if self.wheel and not (fg or self.background):
            self.drop('游戏失去前台，已交还')
            return
        if self.wheel and self.road_guide and not self.road_assist:
            self.drop('已关闭路网辅助')
            return
        if self.wheel and f.get('traffic') and (not self.race_assist or f.get('control_lock_time',0)>.01):
            self.drop('人机驾驶已关闭或游戏已锁定驾驶')
            return
        if self.prev is not None:
            when,old=self.prev
            if math.dist([f[k] for k in 'xyz'],[old[k] for k in 'xyz'])>5+max(f['speed'],old['speed'])/3.6*max(0,now-when):
                self.prev=self.rec=self.pending_lap=None
                self.progress=None
                if self.driver:
                    self.driver.pose=None
                raise ValueError('车辆位置跳变，已交还')
        self.prev=now,f
        if getattr(self,"learning",False) and not self.wheel:
            self.learn.update(f,now)
        if not self.wheel:
            self.capture(f,now,mark and fg)
            self.pick(f,now)
            if now-self.saved_at>45:
                self.save()
                self.saved_at=now
        if not self.driver:
            if toggle:
                self.message='尚无可用路线 · F8 录制起点和终点'
            return
        d=self.driver
        pose=project(self.path,f,d.pose.s if d.pose and d.pose.dist<6 else None)
        if self.wheel and self.road_guide:
            self.refresh_route(f,now,pose)
            if d is not self.driver:
                d=self.driver
                pose=d.pose
        d.cruise_limit=self.cruise_limit
        wet=self.use_wet or bool(f.get('rain') or f.get('wiper'))
        if now-self.planned>2. or d.pace!=self.pace or d.wet!=wet:
            changed=d.pace!=self.pace or d.wet!=wet
            d.pace,d.wet=self.pace,wet
            d.v=self.path.plan(self.car,self.pace,wet)
            if changed and not self.wheel and self.path.pit:
                self.pit_manual=pit_exception(d)
            self.planned=now
        if self.pit_manual:
            a,b=self.pit_manual
            if a<=pose.s<=b:
                self.drop(f'维修区急弯需手动通过，{b:.0f} 米后可重新接管')
                d.pose=pose
                return
        if toggle:
            self.activate(f,pose,now,fg)
            if self.driver is not d:
                d=self.driver
                pose=project(self.path,f)
                d.wet=wet
                d.v=self.path.plan(self.car,self.pace,wet)
        if not self.wheel:
            d.step(f,now,pose)
            return
        if self.path.pit and not f['pit'] and self.path.length-pose.s<95 and self.main:
            a=project(self.main,f)
            if a.dist<4.5 and abs(a.yaw_error)<.38:
                self.route(self.main)
                d=self.driver
                pose=a
        if f['pit'] and self.path in (self.main,self.chosen):
            raise ValueError('已进入维修区，请在通道上重新按 F9')
        check_pose(f,pose)
        if self.path.pit and abs(pose.error)>2.3:
            raise ValueError('偏离维修区通道，已交还')
        if self.road_guide and pose.dist>2.5:
            raise ValueError('车辆已偏离当前车道，交还驾驶')
        if self.echo.ok and not self.settling and f['speed']<.45 and self.path.length-pose.s>6 and not (d.race and d.race.cap<1.):
            self.stationary=self.stationary or now
            if now-self.stationary>4:
                raise ValueError('未确认起步，已交还')
        else:
            self.stationary=None
        if not self.path.closed and self.path.length-pose.s<5. and f['speed']<.7:
            self.drop(('到达本段交还点，请手动通过路口' if getattr(self.path,'section_only',False) else
                       '到达目的地' if getattr(self.path,'arrives',False) else '到达可用路段终点')+'，已交还')
            return
        fresh=self.echo.seen!=f['packet']
        if self.settling or not self.probe:
            self.echo.check(f,now)
        if self.settling:
            if now-self.echo.first>7. or f['speed']>1.:
                raise ValueError('踏板或转速未复位，已交还')
            if not (fresh and self.echo.ok and f['gas']<.02 and .54<f['brake']<.66
                    and f.get('rpm',0)<max(1800,self.car.redline*.32)):
                from pilot import Demand
                cmd=Demand(0.,0.,.6,1.)
                self.message='复位初始半踏板，等待发动机回落'
                if self.stop.is_set() or self.release.is_set():
                    self.drop('已交还驾驶')
                    return
                self.before_output(now)
                self.wheel.apply(0.,0.,.6,1.,False,False)
                self.echo.sent(cmd,now)
                return
            self.settling=False
            self.echo=Echo(f,now,self.car.axis_limit)
        if self.probe:
            u=self.probe.step(f,now)
            if u is not None:
                self.message='校验转向'
                if self.stop.is_set() or self.release.is_set():
                    self.drop('已交还驾驶')
                    return
                self.before_output(now)
                self.wheel.apply(u,0.,self.probe.BRAKE,1.,False,False)
                return
            self.probe=None
            self.steering.verified=True
            self.echo=Echo(f,now,self.car.axis_limit)
            self.message='核对踏板'
        if self.steering and not self.steering.check(f,now):
            raise ValueError('转向无响应，已交还')
        cmd=d.step(f,now,pose)
        if self.echo.cut_throttle:
            cmd.gas=0.
            cmd.up=cmd.down=False
        if self.steering and not self.steering.verified:
            # Moving activation may only use the planned path for a test.
            # Do not accelerate or change gear until a real correction is echoed.
            cmd.gas=0.
            cmd.up=cmd.down=False
            self.message='核对转向'
        if self.stop.is_set() or self.release.is_set():
            self.drop('已交还驾驶')
            return
        self.before_output(now)
        self.wheel.apply(cmd.steer,cmd.gas,cmd.brake,cmd.clutch,cmd.up,cmd.down)
        self.echo.sent(cmd,now)
        if self.steering:
            self.steering.sent(self.echo.history[-1][1][0],now)
        if self.echo.ok and (not self.steering or self.steering.verified):
            self.message='辅助驾驶中 · F9 / F10 交还'
            if self.road_guide:
                self.message=self.next_note or ('公路巡航 · 规划中' if self.future else '公路巡航 · '+('前往目的地' if self.destination else '沿路行驶'))
            if d.race:
                self.message+='   /   '+d.race.mode
            if self.pit_manual and 0<self.pit_manual[0]-pose.s<120:
                self.message=f'前方 {self.pit_manual[0]-pose.s:.0f} 米将交还，请手动通过维修区急弯'
        if self.recording_log:
            self.recording_log.write(runlog.row(f,d,pose,cmd,now-self.started_at,self.measurement,self.echo.ok))

    def step(self,f,now,**kw):
        try:
            self.tick(f,now,**kw)
        except Exception as e:
            self.drop(str(e))
        d=self.driver
        self.state=dict(frame=f if self.connected else None,path=self.path,driver=d,pose=d.pose if d else None,
                        cmd=d.demand if d else None,car=self.car,msg=self.message,guide=self.road_guide,pit_manual=self.pit_manual,
                        race=d.race if d else None,attack_info=self.attack_info,replans=self.replans,
                        active=bool(self.wheel and self.echo and self.echo.ok and not self.settling and
                                    (not self.steering or self.steering.verified)),writing=bool(self.wheel),
                        recording=self.rec.travel if self.rec else None)

    def run(self):
        reader=evo_io.Reader()
        self.measurement=True
        old={k:evo_io.key_down(k) for k in [119,120]}
        try:
            while not self.stop.is_set():
                now=time.monotonic()
                f=reader.read()
                held={k:evo_io.key_down(k) for k in old}
                panic=evo_io.key_down(121) or self.release.is_set() or now-self.heartbeat>1.8
                self.release.clear()
                self.step(f,now,mark=held[119] and not old[119],toggle=held[120] and not old[120],
                          panic=panic,fg=bool(f and f['live'] and evo_io.game_foreground()))
                old=held
                self.stop.wait(max(.001,(.016 if self.connected else .08)-(time.monotonic()-now)))
        finally:
            self.measurement=False
            self.drop('驾驶台已关闭')
            self.nav_pool.shutdown(wait=False,cancel_futures=True)
            reader.close()
            self.save()
