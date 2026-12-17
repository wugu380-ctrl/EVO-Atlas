"""Solo release channel. Every output request is tied to a currently displayed offer."""
from __future__ import annotations
import json, math, time, re, queue
from pathlib import Path
import evo_io
from controls import Controls
from fleet import DATA,ROOT,write_json
from lapbook import LapBook
import starter
import native_nav
import around_view
import city_noa
from poi_events import LogFollower
from startgate import Gate
from lapdesk import Notebook
from lookout import Following
from brake_hold import BrakeHold
from pilot import Demand
from traffic import Plan
from session import Session, eligible, check_pose, directions, project


def normal(s):
    return re.sub(r'[\s_-]', '', str(s)).casefold()


def mode(f):
    if not f or f.get('online') is not False or f.get('ai') is not False:
        return ''
    if not eligible(f) or f.get('control_lock_time',0)>.01:
        return ''
    name=normal(f.get('session_name'))
    if name=='freeroam' and normal(f.get('layout'))=='freeroam' and normal(f.get('track'))=='eifel':
        return 'road'
    if name in ('practice','freepractice','hotlap','timeattack') and f.get('solo') and not f.get('traffic') and f.get('active_cars')==1:
        return 'laps'
    return ''


def density(file=None):
    """Read only the setting from ACE. A single car slot does not prove an empty road."""
    file=file or Path.home()/'Saved Games/ACE/last_season.seasondefinition.json'
    try:
        if file.stat().st_size > 4_000_000:
            return '?'
        doc=json.loads(file.read_text(encoding='utf-8-sig'))
        if doc['gamemode_type']!='GameModeType_FREEROAM':
            return '?'
        values=[r['specialization']['base']['traffic_quantity'] for event in doc['event_map'].values()
                for r in event['session_map'].values()]
        if len(values)!=1 or not values[0].startswith('FreeRoamTrafficQuantity_'):
            return '?'
        return values[0].split('_')[-1].casefold()
    except (OSError,AttributeError,ValueError,KeyError,IndexError,TypeError):
        return '?'


def traffic_label(value):
    return {'?':'车流未知','none':'无车流','off':'无车流','low':'低车流','medium':'中车流',
            'normal':'正常车流','high':'高车流','veryhigh':'极高车流','max':'最高车流'}.get(value,'车流 · '+value)


def empty_road(f,level):
    return bool(level in ('none','off') and mode(f)=='road' and f.get('solo') is True
                and f.get('active_cars')==1 and f.get('traffic') is False and not f.get('opponents'))


def road_block(f,value):
    if value=='?':
        return '无法核对当前单人车流设置，仅预览'
    if f.get('traffic'):
        if (not eligible(f) or f.get('solo') or value in ('none','off') or
            any(not (isinstance(c.get('age'),(int,float)) and 0<=c['age']<=.25)
                for c in f.get('opponents',()))):
            return '周边车辆定位不完整，仅预览'
        return ''
    if value not in ('none','off'):
        return '未收到路上车辆的位置，仅预览'
    return ''


def lap_time(ms):
    if not ms or ms<1:
        return '—'
    return f'{ms//60000}:{ms//1000%60:02}.{ms%1000:03}'


class Chord:
    def __init__(self):
        self.released=False

    def poll(self,fg,ctrl,f7):
        event=bool(fg and self.released and ctrl and f7)
        self.released=bool(fg and not f7)
        return event


class Assistant(Session):
    solo_mode=True
    # Keep the exact plan which the player just approved, including junction limits.
    confirmed_road_path=True

    def __init__(self,wheel_factory=evo_io.Wheel,storage=DATA,*,settings=density,history=None):
        super().__init__(wheel_factory,storage)
        self.pace=.90
        self.cruise_limit=65.
        self.attack=True
        self.book=LapBook(storage)
        self.notebook=Notebook(storage,ROOT)
        self.generation=self.notebook.vault.generation
        self.baseline=None
        self.load_game=None
        self.game=None
        self.keys=Controls(storage)
        self.chord=Chord()
        self.map_chord=Chord()
        self.map_requested=0
        self.road_lock=city_noa.RoadLock()
        self.stopping=BrakeHold()
        self.exit_code=''
        self.stop_reason=''
        self.pending_at=None
        self.road_issue=''
        self.settings=settings
        self.density='?'
        self.check_at=-1.
        self.category=''
        self.request=queue.SimpleQueue()
        self.ticket=self.pending=self.best=self.pb=None
        self.rev=0
        self.note=''
        self.shown_until=-1.
        self.last_f=None
        self.allow=None
        self.live_clock=False
        self.race_assist=False
        self.start_lap=None
        self.seen_lap=None
        self.completed=0
        self.latest_lap=None
        self.spoiled=False
        self.lookout=None
        self.follow=Following()
        self.chase=False
        self.visual=False
        self.vision_note=''
        self.surround=''
        self.paused=False
        # The live program attaches the follower only after finding EVO.
        self.events=None
        self.places={}
        self.next_nav=0.
        self.native=self.preview=None
        self.nav_notice=''
        self.preview_origin=None
        self.recover_nav=None
        self.resume_view=None
        self.view_after=None
        self.check_time=0.

    def clear_native(self,invalidate=False):
        if invalidate and self.events:
            self.events.reset()
        self.native=self.preview=self.preview_origin=None
        self.nav_notice=''

    def sync_native(self,now):
        if not self.events or not self.eifel or now<self.next_nav:
            return
        self.next_nav=now+.35
        event=self.events.poll()
        if event is None:
            return
        if event.kind=='clear' and self.native is None and not self.nav_notice:
            return
        # A new POI always voids the old route and any outstanding permission.
        # No request is made for wheel ownership here.
        self.drop('游戏导航已更改，请重新确认')
        self.route(None)
        self.clear_native()
        self.destination=None
        self.last_guide=-100.
        self.note=''
        self.native=native_nav.lookup(event,self.places)
        if self.native:
            self.destination=self.native['point']
        elif event.kind=='select':
            self.nav_notice='游戏地点未匹配，已停用旧路线，请在插件地图选择'
        else:
            self.nav_notice='已清除游戏导航，请重新选择地点'

    # Map can only submit a proposal. All mutations occur in the reader thread.
    def set_target(self,point):
        self.request.put(('map',self.rev,point))

    def confirm(self,offer):
        self.request.put(('confirm',offer,time.monotonic()))

    def reset_offer(self):
        self.ticket=self.pending=None
        self.pending_at=None
        self.rev+=1

    @property
    def learning(self):
        return self.notebook.enabled

    def interrupt_lap(self):
        self.notebook.reset()
        self.book.reset()

    def drop(self,msg):
        exiting=bool(self.wheel and self.live_clock)
        code=self.exit_code
        self.exit_code=''
        self.stopping.reset()
        self.stop_reason=''
        self.road_lock.reset()
        self.reset_offer()
        self.interrupt_lap()
        self.allow=None
        self.start_lap=None
        super().drop(msg)
        if exiting:
            # One diagnostic category only, written after relinquishing the device.
            # Never persist an exception, identifier, location, route or frame.
            if not code:
                code=next((name for word,name in (
                    ('前台','focus'),('超时','timeout'),('暂停','paused'),('遥测','telemetry'),
                    ('转向','steering'),('车流','traffic'),('车道','lane'),('前视','view'),
                    ('目的地','destination'),('路口','junction'),('到达','arrival'),
                    ('持续不符','feedback'),('vJoy','device'),('关闭','closed'),
                    ('路线','path'),('等待 EVO','session')) if word in msg),'other')
            try:
                write_json(self.storage/'last_exit.json',{'reason':code})
            except OSError:
                pass

    def disconnect(self,reason,*,gap=None):
        self.pause_camera()
        if gap is not None and self.connected and self.eifel and self.events and self.uid:
            self.recover_nav=(self.uid,gap+3.)
        elif gap is None and self.recover_nav:
            self.recover_nav=None
            self.clear_native(True)
        self.clear_native(self.connected and self.eifel and not self.recover_nav)
        if self.connected or self.uid or self.wheel:
            self.drop(reason)
            self.save()
        self.ticket=self.pending=self.uid=self.prev=None
        self.main=self.pit=self.car=self.best=self.pb=None
        self.baseline=None
        self.connected=self.eifel=False
        self.paused=False
        self.destination=None
        self.category=''
        self.route(None)
        self.book.reset()
        self.message=reason

    def connect(self,f,uid,now):
        if self.recover_nav:
            identity,expiry=self.recover_nav
            self.recover_nav=None
            if self.events and identity==uid and now<=expiry and mode(f)=='road':
                self.events.replay()
            else:
                self.clear_native(True)
        self.clear_native(self.connected and self.eifel and self.uid!=uid)
        self.pause_camera()
        self.book.reset()
        self.best=self.pb=None
        self.baseline=None
        self.destination=None
        self.completed=0
        self.latest_lap=None
        self.seen_lap=f.get('lap')
        self.check_at=-1.
        super().connect(f,uid,now)
        self.category=mode(f)
        self.custom=[]
        self.eifel=self.category=='road'
        if self.eifel:
            self.main=self.pit=None
            self.update_settings(f,now)
            self.next_nav=0.
            self.sync_native(now)
        elif self.main and self.main.closed and not self.main.road:
            self.baseline=starter.lookup(self.car,self.main)
            if self.learning:
                self.best=self.book.best(f['car'],f['track'],f['layout'],self.main)
        else:
            self.main=self.pit=None
        self.message='等待选择目的地' if self.eifel else '等待匹配闭合赛道'
        self.note=''

    def pause_camera(self):
        self.surround=''
        self.resume_view=self.view_after=None
        self.road_lock.reset()
        if self.visual and self.lookout:
            self.lookout.pause()
        self.visual=False
        self.vision_note=''
        self.follow=Following() if self.eifel else self.follow

    def suspend_view(self,f,now):
        was_enabled=self.visual
        self.pause_camera()
        if was_enabled and self.uid and self.lookout:
            duration=120. if f.get('status')==3 else 3.
            self.resume_view=(self.uid,now+duration,f.get('packet'),self.game)

    def restore_view(self,f,now,fg):
        if not self.resume_view:
            return
        uid,expires,packet,game=self.resume_view
        if (now>expires or game!=self.game or uid!=self.uid or not self.lookout or
            uid!=tuple(f.get(k) for k in ('track','layout','car','player_id','session','session_name'))+
                 (bool(f.get('traffic')),f.get('slot')) or
            packet is None or (f.get('packet') or 0)<packet):
            self.resume_view=self.view_after=None
            return
        if not fg:
            self.view_after=None
            return
        if self.view_after is None:
            self.view_after=now+.75
        if now>=self.view_after:
            self.resume_view=self.view_after=None
            self.road_lock.reset()
            self.lookout.start()
            self.visual=True

    def road_reason(self,f):
        if not self.road_lock.ready:
            return self.road_lock.reason or '请手动驶上有标线的道路'
        if self.path and getattr(self.path,'turnout',False):
            return '请手动汇入同向公路'
        if self.path and getattr(self.path,'lanes',()) and self.road_lock.lane not in self.path.lanes:
            return '车道与导航不符，请重新定位'
        if (self.road_lock.telemetry_lock and not self.visual and empty_road(f,self.density)
                and f.get('front_guard') is not None):
            return ''
        if not self.visual or not self.lookout or f.get('front_guard') is None:
            return self.vision_note or '请开启前视感知'
        if self.density not in ('none','off','low','medium','normal','high','veryhigh','max'):
            return '无法确认车流设置，仅预览'
        if f.get('traffic'):
            return road_block(f,self.density)
        return ''

    def driver_override(self,f,now):
        if self.release.is_set() or self.stop.is_set() or f.get('manual'):
            self.exit_code='manual'
            return True
        if self.live_clock:
            if time.monotonic()-now>.2:
                self.exit_code='timeout'
                return True
            if not evo_io.game_foreground():
                self.exit_code='focus'
                return True
            if any(evo_io.key_down(k) for k in (121,27,65,68,87,83)):
                self.exit_code='key'
                return True
        if self.echo and self.echo.ok and self.echo.history:
            actual=self.echo.feedback(f)
            # Allow for the normal delay between a command and its game acknowledgement.
            recent=[cmd for t,cmd in self.echo.history if 0<=now-t<=.25]
            if not recent:
                self.exit_code='late_feedback'
                return True
            steer,gas,brake=(all(abs(actual[i]-cmd[i])>threshold for cmd in recent)
                             for i,threshold in enumerate((.20,.26,.26)))
            if steer or brake:
                self.exit_code='brake' if brake else 'steering'
                return True
            shifting=(not self.stopping.active and not self.probe and not self.settling and
                      self.echo.shift_feedback(f,self.prev,now,recent,gas))
            if gas and not shifting:
                self.exit_code='throttle'
                return True
        return False

    def roll_to_stop(self,f,now,fg,why):
        """Keep the existing device for braking only; never acquire one or resume steering."""
        manual=self.driver_override(f,now)
        if not self.stopping.active:
            verified=bool(self.wheel and self.echo and self.echo.ok and not self.settling and not self.probe and self.prev
                          and 0<now-self.prev[0]<=.20 and self.target_used==self.destination and self.destination
                          and math.dist([f[k] for k in 'xyz'],[self.prev[1][k] for k in 'xyz'])<=
                              5.+max(self.prev[1]['speed'],f['speed'])*(now-self.prev[0])/3.6)
            if not self.stopping.begin(f,now,verified,fg,manual):
                self.drop('已交还 · '+why)
                return
            self.stop_reason=why
            self.reset_offer()
            self.allow=None
            self.road_lock.reset()
        values=self.stopping.step(f,now,fg,manual)
        if not values or not self.wheel or self.stop.is_set() or self.release.is_set():
            self.drop((self.stop_reason+' · ' if self.stop_reason else '')+'已交还驾驶')
            return
        self.echo.check(f,now)
        cmd=Demand(*values)
        self.wheel.apply(*values,False,False)
        self.echo.sent(cmd,now)
        self.driver.demand=cmd
        self.prev=(now,f)
        self.message='已停稳' if abs(f['speed'])<=.10 else '正在减速'

    def update_settings(self,f,now,fg=False):
        if now>=self.check_at:
            self.check_at=now+.6
            value=self.settings()
            if value!=self.density:
                if self.wheel:
                    self.drop('车流设置变化，已交还')
                if self.eifel and self.path:
                    self.route(None)
                    self.last_guide=-100.
                self.reset_offer()
                self.density=value
        if self.live_clock and self.lookout and self.eifel:
            want=bool(self.destination and not empty_road(f,self.density) and mode(f)=='road')
            if self.visual and not want:
                self.pause_camera()
            elif want and fg and not self.visual and not self.resume_view and not self.wheel:
                self.lookout.start()
                self.visual=True
        sample=self.lookout.current if self.visual and self.lookout else None
        self.surround=''
        hint=self.driver.pose.s if self.wheel and self.driver and self.driver.pose else None
        empty=not self.visual and empty_road(f,self.density)
        self.road_lock.observe(f,now,sample,bool(self.wheel),self.path,hint,empty_road=empty)
        if empty:
            self.vision_note=''
            if self.road_lock.telemetry_lock:
                f['front_guard']=Plan(0.,self.cruise_limit/3.6,0.,'地图巡航',None,0)
        if sample is not None:
            self.lookout.moving=f['speed']>=1.
            self.follow.chase=self.chase
            try:
                f['front_guard']=self.follow.evaluate(sample,now,f['speed'],self.density,engaged=bool(self.wheel))
                self.vision_note=self.follow.summary
                left,front,right=self.follow.zones
                mirror=getattr(sample,'mirror',None)
                self.surround=around_view.relative(f) or f'左 {left} · 前 {front} · 右 {right} · 镜 {mirror if mirror is not None else "—"}'
            except ValueError as e:
                self.vision_note=str(e)
        blocked=self.road_reason(f)
        self.road_issue=blocked
        self.road_assist=not blocked
        self.race_assist=bool(not blocked and f.get('traffic') and mode(f)=='road')
        if blocked and self.wheel:
            self.roll_to_stop(f,now,fg,blocked)
            return False
        return True

    def capture(self,f,now,mark):
        # Never use a sample from a partially assisted lap in the manual store.
        if self.category!='laps' or not self.main or not self.learning:
            self.interrupt_lap()
            return
        with self.notebook.lock:
            if self.learning and self.notebook.vault.generation==self.generation:
                self.notebook.step(f,self.main,check_output=self.live_clock)
                if self.notebook.blocked:
                    self.book.reset()
                    return
                if self.book.feed(f,self.main):
                    self.best=self.book.best(f['car'],f['track'],f['layout'],self.main)
                    self.reset_offer()
                    self.last_mode=None

    def pick(self,f,now):
        if self.eifel:
            if self.destination is None:
                self.route(None)
                self.message=self.nav_notice or '在游戏地图选择地标，或在插件地图选点'
                return
            if (self.path and self.target_used==self.destination and
                    not (getattr(self.path,'turnout',False) and self.road_lock.aligned) and
                    not (self.road_lock.aligned and getattr(self.path,'lanes',()) and
                         self.road_lock.lane not in self.path.lanes)):
                p=project(self.path,f)
                if p.dist<2.1 and abs(p.yaw_error)<.35:
                    return
            self.route(None)
            here=tuple(f[k] for k in ('x','y','z','yaw'))
            if self.preview_origin and (math.dist(here[:3],self.preview_origin[:3])>3. or
                                         abs(here[3]-self.preview_origin[3])>.20):
                self.preview=self.preview_origin=None
                self.last_guide=-100.
            if now-self.last_guide>=1.4:
                self.last_guide=now
                try:
                    p=None
                    clear=empty_road(f,self.density)
                    if clear:
                        try:
                            p=city_noa.empty_trip(directions(f,None,self.destination),self.car)
                        except (LookupError,ValueError):
                            p=None
                    if p is None:
                        p=directions(f,self.car,self.destination)
                        if clear:
                            try:
                                if getattr(p,'limited',False):
                                    p=city_noa.empty_section(p,f,self.car) or p
                                else:
                                    p=city_noa.empty_trip(p,self.car)
                            except (LookupError,ValueError):
                                # Leave the conservative junction rules in force.
                                pass
                    self.preview=self.preview_origin=None
                    if getattr(p,'limited',False):
                        p=city_noa.road_section(p,f,self.car)
                        if not p:
                            raise ValueError('前方路段未通过核验，请手动通过后再试')
                    if not getattr(p,'arrives',False) or getattr(p,'limited',False):
                        raise ValueError('路线不能完整到达，请换个终点')
                    self.route(p,True)
                    self.message='路线已就绪'
                except (ValueError,LookupError,OSError) as exc:
                    self.message=str(exc)
                    if not self.preview and f.get('speed',99.)<8.:
                        try:
                            self.preview=native_nav.preview(f,self.destination,self.car)
                            if self.preview:
                                self.preview_origin=here
                        except (ValueError,LookupError,OSError):
                            pass
            return
        if not self.main or f.get('pit') or f.get('in_box'):
            self.route(None)
            self.message='请先手动驶出维修区' if self.main else '未匹配到可连续刷圈的闭合布局'
            return
        if self.best and self.learning:
            self.chosen=self.best[0]
            self.attack_info=None
            self.last_mode=(self.attack,self.pace,bool(self.use_wet or f.get('rain') or f.get('wiper')))
        elif (self.baseline and self.pace==.90 and not self.baseline['optimized'] and
              not (self.use_wet or f.get('rain') or f.get('wiper') or self.car.observations)):
            # The dry simulation had no faster feasible line. Skip its ten searches.
            self.chosen=self.main
            self.attack_info=None
            self.last_mode=(self.attack,self.pace,False)
        super().pick(f,now)
        self.message='赛道走线已就绪'

    def reason(self,f,pose):
        # Initial virtual pedal values can be reset only while stationary.
        if f['speed']>=1. and .488<=f['gas']<=.512 and .488<=f['brake']<=.512:
            return '油门和刹车均约 50%，请先停车并检查踏板输入'
        if self.eifel:
            if not self.destination:
                return self.nav_notice or '在游戏地图选择地标，或在插件地图选点'
            if self.preview and not self.path:
                return f"仅预览 · 请手动驶上有标线的公路，距候选点约 {self.preview['first_m']:.0f} 米"
            if not self.road_lock.aligned:
                return self.road_lock.reason
            if not self.path:
                return self.message
            denied=self.road_reason(f)
            if denied:
                return denied
            issue=city_noa.route_check(self.path,pose,f['speed'])
            if issue:
                return issue
            if f['gear']==0 and f['speed']>=3.6:
                return '空挡滑行，请先挂入前进挡'
            if f.get('traffic'):
                from traffic import preflight
                issue=preflight(f,pose,self.check_time,self.driver)
                if issue:
                    return issue
            safe=min(65.,self.cruise_limit,self.driver.speed_at(pose.s)*3.6,f['front_guard'].cap*3.6)
            if safe<3:
                return '前方有障碍或已接近终点，请手动驾驶'
            if f['speed']>safe+2.:
                return f'请先减速到 {safe:.0f} km/h 以内'
        if not self.driver or not self.path or not pose:
            return self.message
        if self.category=='laps' and (not self.path.closed or self.path.road or f.get('pit')):
            return '仅可在闭合赛道的主线上开启'
        try:
            check_pose(f,pose,True)
        except ValueError as e:
            return str(e)
        if self.eifel and (self.target_used!=self.destination or abs(pose.error)>1.2
                or pose.dist>2.1 or abs(pose.yaw_error)>.35 or f['speed']>65):
            return '请对正车道并降至 65 km/h 以内'
        if self.eifel and self.path.length-pose.s < 15+(f['speed']/3.6)**2/(2*min(3.2,self.car.braking*.61)):
            if getattr(self.path,'section_only',False):
                return '即将到达本段交还点，请手动通过路口'
            return '已到达目的地' if self.path.length-pose.s<5 and f['speed']<.7 else '终点太近，前方没有足够的减速距离'
        return ''

    def scope(self):
        return (self.rev,self.uid,self.category,self.destination,self.density,
                self.path,self.pace,self.cruise_limit if self.eifel else None)

    def before_output(self,now):
        if self.stop.is_set() or self.release.is_set():
            raise ValueError('已取消辅助驾驶')
        if self.live_clock and (time.monotonic()-now>.22 or not evo_io.game_foreground()):
            raise ValueError('游戏不在前台或计算超时，已交还')
        if self.eifel and (not getattr(self.path,'arrives',False) or getattr(self.path,'limited',False)):
            raise ValueError('路线不能完整到达，已交还')
        mapped=(self.road_lock.telemetry_lock and not self.visual and self.density in ('none','off'))
        if self.eifel and (not self.road_lock.ready or (not mapped and (not self.visual or not self.lookout)) or
                           self.road_issue or getattr(self.path,'turnout',False)):
            raise ValueError('公路或标线未确认，已交还')
        if self.eifel and self.visual and self.live_clock and self.lookout.current.issue(time.monotonic()):
            raise ValueError('前视中断，已交还')

    def activate(self,f,pose,now,fg):
        if not self.allow or self.allow!=self.scope() or mode(f)!=self.category:
            raise ValueError('路线或场次已改变，请重新确认')
        issue=self.reason(f,pose)
        if issue:
            raise ValueError(issue)
        if self.live_clock and (time.monotonic()-now>.22 or not evo_io.game_foreground()):
            raise ValueError('请回到游戏，等待新一帧再确认')
        self.interrupt_lap()
        super().activate(f,pose,now,fg)
        if self.eifel and (not getattr(self.path,'arrives',False) or getattr(self.path,'limited',False)):
            raise ValueError('终点已不可达，已交还')
        self.start_lap=self.seen_lap=f.get('lap')
        self.spoiled=True
        self.completed=0
        self.latest_lap=None
        self.ticket=self.pending=self.allow=None

    def refresh_route(self,f,now,pose):
        if self.eifel:
            if self.target_used!=self.destination or self.destination is None:
                raise ValueError('目的地已变化，请重新确认')
            issue=city_noa.route_check(self.path,pose,f['speed'],engaged=True)
            if issue:
                raise ValueError('已交还 · '+issue)
            # Never substitute a new trajectory under an old confirmation.
            self.next_note=(f'距本段交还点 {max(0.,self.path.length-pose.s):.0f} 米，请手动通过路口'
                           if getattr(self.path,'section_only',False) else '')
            remaining=city_noa.junction_distance(self.path,pose.s)
            if remaining<=95:
                self.next_note=f'前方 {remaining:.0f} 米路口，请准备接管'
            return
        super().refresh_route(f,now,pose)
        if not getattr(self.path,'arrives',False) or getattr(self.path,'limited',False):
            raise ValueError('前方路线不能到达目的地，已交还')

    def _requests(self,now):
        while not self.request.empty():
            kind,token,data=self.request.get()
            if kind=='map' and token==self.rev and self.eifel:
                self.drop('目的地已更改，请重新确认')
                self.clear_native(True)
                self.destination=data
                self.route(None)
                self.last_guide=-100.
            elif kind=='chase' and token==self.rev and self.eifel and not self.pending and not self.wheel:
                if self.last_f and self.last_f.get('speed',99)<1.:
                    self.drop('视角已更改，请重新确认')
                    self.chase=bool(data)
                    self.follow=Following(chase=self.chase)
            elif kind=='visual' and token==self.rev and self.eifel and self.lookout:
                self.drop('前视状态已改变，请重新确认')
                self.pause_camera()
                if data:
                    self.visual=True
                    self.lookout.start()
            elif (kind=='confirm' and token and token==self.ticket and not self.wheel and
                  0<=(time.monotonic() if self.live_clock else now)-data<1.5):
                self.pending=(token,data+(1.5 if self.eifel else 10.))
                self.pending_at=tuple(self.last_f[k] for k in 'xyz') if self.eifel and self.last_f else None

    def tick(self,f,now,*,toggle=False,panic=False,fg=True,**unused):
        self.check_time=now
        if self.generation!=self.notebook.vault.generation:
            self.generation=self.notebook.vault.generation
            self.disconnect('学习设置已变更，请重新确认')
            return
        previous=self.ticket
        m=mode(f)
        if self.connected and self.eifel and m=='road':
            self.sync_native(now)
        self._requests(now)
        if not m:
            # On leaving the map the first status=2 frame cannot be live yet.
            # Both telemetry counters must advance before inputs may be armed.
            # Reset driving permission, not the log cutoff for this very POI.
            if (f and self.connected and self.eifel and
                (f.get('status')==3 or (f.get('status')==2 and not f.get('live'))) and
                f.get('online') is False and f.get('ai') is False and self.uid and
                self.uid[:6]==tuple(f.get(k) for k in ('track','layout','car','player_id','session','session_name'))
                and f.get('slot')==self.uid[-1] and all(f.get(k) is not None for k in ('x','y','z','yaw'))):
                if not self.paused:
                    self.drop('游戏暂停，已交还')
                    self.suspend_view(f,now)
                    self.book.reset()
                    self.prev=None
                    self.paused=True
                self.view_after=None
                if self.resume_view and (now>self.resume_view[1] or panic):
                    self.pause_camera()
                self.sync_native(now)
                self.message=('游戏暂停，可预览地图，恢复后请重新确认' if f['status']==3
                              else '正在恢复遥测，辅助已退出，请重新确认')
                self.ticket=self.pending=None
                return
            why=('联机模式已停用' if f and f.get('online') else
                 '仅限单人练习和单人自由驾驶' if f and f.get('live') else '等待 EVO 单人驾驶画面')
            self.disconnect(why,gap=now if f is None else None)
            return
        self.paused=False
        if panic or (toggle and self.wheel):
            self.resume_view=self.view_after=None
            self.exit_code='cancel'
            self.drop('已交还驾驶')
            self.book.reset()
            self.prev=None
            return
        if self.prev and f.get('packet',0)<self.prev[1].get('packet',0):
            self.disconnect('物理帧已重置，请重新确认')
            return
        if self.wheel:
            self.book.reset()
            if not fg:
                self.drop('游戏失去前台，已交还')
                return
            if self.probe and self.driver_override(f,now):
                self.drop('已交还驾驶')
                return
            self.spoiled |= bool(f.get('invalid') or f.get('pit') or f.get('tyres_out',0)>2)
            if f.get('lap',0)<(self.seen_lap or 0):
                self.drop('圈次已重置，请重新确认')
                return
        if self.eifel and m=='road':
            if self.wheel:
                identity=tuple(f[k] for k in ('track','layout','car','player_id','session','session_name'))+(bool(f.get('traffic')),f.get('slot'))
                if identity!=self.uid:
                    self.exit_code='session'
                    self.drop('已交还驾驶')
                    return
                if self.driver_override(f,now):
                    self.drop('已交还驾驶')
                    return
                if self.stopping.active:
                    self.roll_to_stop(f,now,fg,'减速停车')
                    return
                if self.steering and not self.probe and not self.steering.check(f,now):
                    self.roll_to_stop(f,now,fg,'转向无响应')
                    return
            self.restore_view(f,now,fg)
            f=dict(f)
            f.pop('front_guard',None)
            if not self.update_settings(f,now,fg):
                return
            if self.wheel and self.path and self.driver:
                hint=self.driver.pose.s if self.driver.pose else None
                pose=project(self.path,f,hint)
                status=city_noa.route_check(self.path,pose,f['speed'],engaged=True)
                if status:
                    self.roll_to_stop(f,now,fg,status)
                    return
                if self.path.length-pose.s<5. and f['speed']<.7:
                    self.roll_to_stop(f,now,fg,'到达本段交还点' if getattr(self.path,'section_only',False)
                                      else '到达地标附近公路' if self.native else '到达目的地')
                    return
                if self.driver.race and self.driver.race.mode=='路口前停车交还' and f['speed']<.6:
                    self.roll_to_stop(f,now,fg,'到达路口')
                    return
        if self.pending and (now>self.pending[1] or self.pending[0]!=self.scope() or
                 (self.eifel and (self.pending_at is None or math.dist(self.pending_at,tuple(f[k] for k in 'xyz'))>5.))):
            self.pending=None
        action=bool(fg and previous and previous==self.ticket==self.scope() and (toggle or self.pending))
        self.allow=previous if action else None
        if action:
            self.pending=None
        held=bool(self.wheel)
        super().tick(f,now,toggle=action,fg=fg)
        self.allow=None
        if held and not self.wheel:
            return
        if held and self.wheel and m=='laps' and self.seen_lap is not None and f.get('lap',0)>self.seen_lap:
            if self.seen_lap!=self.start_lap and f['lap']==self.seen_lap+1 and f.get('last_ms',0)>0 and not self.spoiled:
                self.completed+=1
                self.latest_lap=f['last_ms']
            self.spoiled=bool(f.get('invalid'))
            self.seen_lap=f['lap']
        if self.wheel:
            self.ticket=self.pending=None
            return
        why=self.reason(f,self.driver.pose if self.driver else None)
        if why or not self.connected:
            if self.ticket:
                self.reset_offer()
            self.message=why or '正在定位'
            return
        if self.ticket!=self.scope():
            self.reset_offer()
            self.ticket=self.scope()
        self.message='返回游戏即可开启' if self.pending else '开启领航？' if self.eifel else '是否开启辅助驾驶？'
        if not self.pending and self.eifel and getattr(self.path,'section_only',False):
            self.message=f'仅辅助当前路段，约 {self.path.length-self.driver.pose.s:.0f} 米后交还，是否开启？'

    def step(self,f,now,**kw):
        was=bool(self.wheel)
        before=self.rev
        super().step(f,now,**kw)
        s=self.state
        if (was and not self.wheel or (not self.wheel and before!=self.rev and not self.ticket and
                self.connected and self.driver and not self.message.startswith('等待'))):
            self.note=self.message.replace('F9','Ctrl + F7')
            self.shown_until=now+5.
        s.update(offer=self.ticket,pending=self.pending,category=self.category,density=self.density,
                 lane_ok=self.road_lock.aligned,marked=self.road_lock.marked,road_issue=self.road_issue,
                 lane_id=self.road_lock.lane,map_requested=self.map_requested,chase=self.chase,
                 map_lock=self.road_lock.map_lock,surround=self.surround,stopping=self.stopping.active,
                 empty_road=empty_road(f,self.density),telemetry_lock=self.road_lock.telemetry_lock,
                 stop_reason=self.stop_reason,axis=self.echo.history[-1][1][0] if self.echo and self.echo.history else None,
                 native=self.native,preview=self.preview,nav_notice=self.nav_notice,destination=self.destination,
                 visual=self.visual,view_wait=bool(self.resume_view),vision_note=self.vision_note,rev=self.rev,paused=self.paused,
                 record=self.best[1] if self.best and self.learning else None,pb=self.baseline['ms'] if self.baseline else None,completed=self.completed,
                 last=self.latest_lap,fg=kw.get('fg',True),note=self.note if now<self.shown_until and not self.wheel and not self.ticket else '',
                 msg=self.message.replace('F9','Ctrl + F7'),connected=self.connected)
        self.last_f=f

    def run(self):
        reader=evo_io.Reader()
        gate=Gate()
        attempted=None
        self.live_clock=True
        self.measurement=True
        try:
            while not self.stop.is_set():
                t=time.monotonic()
                if self.load_game:
                    found=gate.poll(t)
                    if attempted!=found:
                        attempted=found
                        self.step(None,t,fg=False)
                        self.game=None
                        self.events=None
                        reader.close()
                        if found and self.load_game(found[1]):
                            self.game=found
                            self.events=LogFollower()
                            self.chord=Chord()
                    if not self.game:
                        self.keys.poll(False)
                        self.stop.wait(.12)
                        continue
                f=reader.read()
                fg=bool(f and f.get('live') and evo_io.game_foreground())
                key=self.chord.poll(fg,evo_io.key_down(17),evo_io.key_down(118))
                if (self.map_chord.poll(fg,evo_io.key_down(17),evo_io.key_down(119))
                    and self.eifel and mode(f)=='road' and not self.wheel and not self.pending and f['speed']<1.):
                    self.map_requested+=1
                button=self.keys.poll(fg)=='toggle'
                panic=evo_io.key_down(121) or self.release.is_set() or t-self.heartbeat>1.8
                self.release.clear()
                self.step(f,t,fg=fg,toggle=button or key,panic=panic)
                self.stop.wait(max(.001,(.016 if self.connected else .08)-(time.monotonic()-t)))
        finally:
            if self.lookout:
                self.lookout.end.set()
            self.drop('驾驶台已关闭')
            self.nav_pool.shutdown(wait=False,cancel_futures=True)
            reader.close()
            self.save()
