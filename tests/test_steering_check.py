"""Synthetic steering input loop. Never opens an EVO or vJoy handle."""
from pathlib import Path
import sys
from threading import Event
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_noa15 as fixture
import test_presented161 as presented
from steering_check import SteeringWatch, expected


class Stationary(unittest.TestCase):
    def setUp(self):
        self.rig = fixture.Noa()
        self.addCleanup(self.rig.doCleanups)
        self.rig.setUp()
        self.rig.s.verify_steering = True
        self.rig.ready(speed=0., gear=1)
        self.rig.s.car.axis_limit = 455/540
        state = self.rig.step(speed=0., gear=1, toggle=True)
        self.assertTrue(state['writing'] and not state['active'])
        self.w = self.rig.wheels[0]

    def step(self, **kwargs):
        u, g, b, clutch, up, down = self.w.writes[-1]
        if self.rig.s.probe:
            self.assertEqual((g, b, clutch, up, down), (0., .55, 1., False, False))
            self.assertLessEqual(abs(u), .28)
            self.assertFalse(self.rig.s.state['active'])
        data = dict(speed=0., gear=1, dt=.016,
                    steer=expected(u,self.rig.s.car.axis_limit), gas=g, brake=b)
        data.update(kwargs)
        return self.rig.step(**data)

    def test_no_large_probe_when_already_responsive(self):
        for _ in range(100):
            state = self.step()
            if state['active']:
                break
        self.assertTrue(state['active'], state['msg'])
        self.assertEqual(max(abs(a[0]) for a in self.w.writes), .035)
        self.assertIn(-.035, [a[0] for a in self.w.writes])
        self.assertTrue(self.rig.s.steering.verified)

    def test_initial_ignored_axis_then_unlock(self):
        awake = False
        for _ in range(130):
            awake |= self.w.writes[-1][0] >= .245
            state = self.step(**({} if awake else {'steer':0.}))
            if state['active']:
                break
        self.assertTrue(awake and state['active'], state['msg'])
        self.assertEqual(self.w.closed,0)
        sequence = [a[0] for a in self.w.writes]
        self.assertIn(-.035, sequence)
        self.assertEqual(sequence[sequence.index(-.035)-1], 0.)
        self.assertTrue(self.rig.s.steering.verified)

    def test_pedals_alone_never_allow_departure(self):
        for _ in range(100):
            state = self.step(steer=0.)
            if not state['writing']:
                break
        self.assertFalse(state['active'] or state['writing'])
        self.assertIn('转向无响应', state['msg'])
        self.assertEqual(self.w.closed,1)
        self.assertTrue(all(a[1] == 0. and not a[4] for a in self.w.writes))

    def test_wrong_direction_releases_without_throttle(self):
        for _ in range(12):
            state = self.step(steer=-self.w.writes[-1][0])
            if not state['writing']:
                break
        self.assertIn('转向方向', state['msg'])
        self.assertEqual(self.w.closed,1)

    def test_motion_during_probe(self):
        self.assertFalse(self.step(speed=.55)['writing'])
        self.assertEqual(self.w.closed,1)

    def test_duplicate_packet_timeout(self):
        for _ in range(12):
            state = self.step(inc=False)
            if not state['writing']:
                break
        self.assertEqual(self.w.closed,1)
        self.assertTrue(all(a[0] == 0. for a in self.w.writes))

    def test_brake_failure(self):
        for _ in range(32):
            state = self.step(brake=0.)
            if not state['writing']:
                break
        self.assertIn('制动无响应',state['msg'])
        self.assertEqual(self.w.closed,1)

    def test_manual_cancel(self):
        before = len(self.w.writes)
        self.assertFalse(self.step(toggle=True)['writing'])
        self.assertEqual(len(self.w.writes),before)
        self.assertEqual(self.w.closed,1)

    def test_stop_after_steering_disappears(self):
        for _ in range(60):
            state = self.step()
            if state['active']:
                break
        self.assertTrue(state['active'])
        for _ in range(18):
            state = self.step(steer=0., x=.27, speed=12.)
            if state['stopping'] or not state['writing']:
                break
        self.assertTrue(state['stopping'],state['msg'])
        self.assertEqual(state['stop_reason'],'转向无响应')
        self.assertEqual(self.w.writes[-1][0:2],(0.,0.))
        self.assertGreater(self.w.writes[-1][2],0.)


class Rolling(unittest.TestCase):
    def test_front_primary_waits_for_driver_confirmation_with_or_without_traffic(self):
        from copilot import primary, hud_text
        for empty,visual in ((True,False),(False,False),(False,True)):
            with self.subTest(empty=empty,visual=visual):
                state=dict(frame=dict(live=True,online=False,ai=False),category='road',
                           destination=(10.,12.),fg=True,empty_road=empty,visual=visual)
                self.assertEqual(primary(state)[0],'')
                self.assertTrue(primary(state)[1].startswith('等待'))
                self.assertNotIn('开启前视',hud_text(state))
                ready=dict(state,offer=('fresh',))
                self.assertEqual(primary(ready),('confirm','确认辅助驾驶     Ctrl + F7'))
                for change in (dict(view_wait=True),dict(paused=True),dict(destination=None)):
                    self.assertEqual(primary(dict(ready,**change))[0],'')
                for change in (dict(writing=True),dict(pending=True)):
                    self.assertEqual(primary(dict(ready,**change)),('cancel','交还驾驶     F10'))
        self.assertEqual(primary(dict(category='laps',offer=('lap',))),
                         ('confirm','确认刷圈     Ctrl + F7'))

    def test_rolling_no_probe_no_throttle_before_echo(self):
        rig = fixture.Noa()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        rig.s.verify_steering = True
        w = rig.active()
        self.assertIsNone(rig.s.probe)
        for _ in range(8):
            self.assertEqual(w.writes[-1][:3],(0.,0.,0.))
            state = rig.step(dt=.02)
            self.assertFalse(state['active'])
        for _ in range(16):
            state = rig.step(dt=.02, x=.32, steer=w.writes[-1][0], gas=w.writes[-1][1])
            if state['active']:
                break
        self.assertTrue(state['active'],state['msg'])

    def test_lag_is_not_loss(self):
        watch = SteeringWatch()
        for i in range(60):
            t = i*.016
            self.assertTrue(watch.check(dict(steer=.02 if i>4 else 0., packet=i),t))
            watch.sent(.02,t)
        self.assertTrue(watch.verified)

    def test_high_refresh_does_not_erase_map_lock(self):
        for rate in (30,60,90,144,240):
            with self.subTest(hz=rate):
                rig = presented.PresentedLane()
                rig.setUp()
                for _ in range(rate*2):
                    rig.step(dt=1/rate)
                self.assertTrue(rig.lock.map_lock and rig.lock.ready)

    def test_expired_sample_and_lateral_error_are_distinct(self):
        rig = presented.PresentedLane()
        rig.setUp()
        rig.align()
        stamp = rig.now
        rig.step(dt=.16,stamp=stamp,engaged=True)
        self.assertFalse(rig.step(dt=.16,stamp=stamp,engaged=True))
        self.assertEqual(rig.lock.reason,'前视延迟')
        rig.align()
        rig.position = (523,1.16,.01,.4)
        self.assertFalse(rig.step(engaged=True))
        self.assertEqual(rig.lock.reason,'偏离车道')


class OfferClick(unittest.TestCase):
    """Purely synthetic window list. Never query a running desktop or EVO."""
    def setUp(self):
        import copilot
        self.ui=copilot
        self.u=Mock()
        self.front=111
        self.windows={111:7,222:42,333:99}
        self.hidden=set()
        self.game=(42,Path('game')/'assettocorsaevo.exe')
        self.token=('route',4)
        def enumerate_visible(callback,context):
            return all(callback(h,context) for h in self.windows)
        def read_pid(hwnd,out):
            out._obj.value=self.windows.get(hwnd,0)
            return 1
        def size(hwnd,out):
            out._obj.right,out._obj.bottom=1920,1080
            return True
        def activate(hwnd):
            self.front=hwnd
            return True
        self.u.GetForegroundWindow.side_effect=lambda:self.front
        self.u.GetAncestor.return_value=111
        self.u.EnumWindows.side_effect=enumerate_visible
        self.u.IsWindowVisible.side_effect=lambda h:h not in self.hidden
        self.u.IsIconic.return_value=False
        self.u.IsWindowEnabled.return_value=True
        self.u.GetWindow.return_value=0
        self.u.GetClientRect.side_effect=size
        self.u.GetWindowThreadProcessId.side_effect=read_pid
        self.u.SetForegroundWindow.side_effect=activate
        self.locate=Mock(return_value=self.game)
        for obj,key,value in ((copilot,'_window_api',Mock(return_value=self.u)),
                              (copilot.startgate,'locate',self.locate),
                              (copilot.evo_io,'game_foreground',lambda:self.front==222),
                              (copilot.time,'monotonic',lambda:10.)):
            p=patch.object(obj,key,value)
            p.start()
            self.addCleanup(p.stop)
        self.session=SimpleNamespace(game=self.game,check_time=9.99,pending=None,stop=Event(),
            release=Event(),confirm=Mock(),ticket=self.token,state=dict(
                connected=True,offer=self.token,fg=False,category='road',destination=(1.,2.)))
        self.panel=p=object.__new__(copilot.Panel)
        p.root=Mock()
        p.root.winfo_id.return_value=110
        p.action='confirm'
        p.demo=None
        p.stop=False
        p.ticket=self.token
        p.offer_game=self.game
        p.error=''
        p.session=self.session
        p.arm_click(None)

    def test_panel_click_returns_only_to_verified_game_before_confirming(self):
        self.session.confirm.side_effect=lambda token:self.assertEqual(self.front,222)
        self.panel.press()
        self.u.SetForegroundWindow.assert_called_once_with(222)
        self.session.confirm.assert_called_once_with(self.token)
        self.panel.root.iconify.assert_not_called()
        self.panel.press()
        self.session.confirm.assert_called_once_with(self.token)

    def test_no_focus_or_consent_for_other_window_owner_or_ambiguous_target(self):
        self.front=333
        self.panel.press()
        self.front=111
        self.windows[444]=42
        self.panel.arm_click(None)
        self.panel.press()
        self.hidden.update((222,444))
        self.panel.arm_click(None)
        self.panel.press()
        self.hidden.clear()
        del self.windows[444]
        self.u.IsIconic.return_value=True
        self.panel.arm_click(None)
        self.panel.press()
        self.u.IsIconic.return_value=False
        self.locate.return_value=(123,self.game[1])
        self.panel.arm_click(None)
        self.panel.press()
        self.locate.return_value=(42,Path('other')/self.game[1].name)
        self.panel.arm_click(None)
        self.panel.press()
        self.u.SetForegroundWindow.assert_not_called()
        self.session.confirm.assert_not_called()

    def test_no_transfer_for_invalid_ticket_cancel_or_wait(self):
        for change in (dict(offer=None),dict(offer=('route',5)),dict(pending=True),
                       dict(writing=True),dict(paused=True),dict(connected=False)):
            old=self.session.state
            self.session.state=dict(old,**change)
            self.panel.arm_click(None)
            self.panel.press()
            self.session.state=old
        self.panel.arm_click(None)
        self.panel.ticket=self.session.ticket=self.session.state['offer']=('route',6)
        self.panel.press()
        self.session.check_time=8.
        self.panel.arm_click(None)
        self.panel.press()
        self.session.check_time=9.99
        for action in ('','cancel'):
            self.panel.action=action
            self.panel.arm_click(None)
            self.panel.press()
        self.assertTrue(self.session.release.is_set())
        self.locate.assert_not_called()
        self.u.SetForegroundWindow.assert_not_called()
        self.session.confirm.assert_not_called()

    def test_focus_changed_during_enumeration(self):
        def switched():
            self.front=333
            return self.game
        self.locate.side_effect=switched
        self.panel.press()
        self.u.SetForegroundWindow.assert_not_called()
        self.session.confirm.assert_not_called()

    def test_denied_switch_or_lost_ticket_never_queues_consent(self):
        self.u.SetForegroundWindow.side_effect=lambda h:False
        self.panel.press()
        self.u.SetForegroundWindow.side_effect=lambda h:True  # foreground unchanged
        self.panel.arm_click(None)
        self.panel.press()
        def revoked(h):
            self.front=h
            self.session.ticket=None
            return True
        self.u.SetForegroundWindow.side_effect=revoked
        self.panel.arm_click(None)
        self.panel.press()
        self.assertEqual(self.u.SetForegroundWindow.call_count,3)
        self.session.confirm.assert_not_called()

    def test_hud_only_uses_foreground_offer_without_switching(self):
        overlay=object.__new__(self.ui.Overlay)
        overlay.app=self.panel
        overlay.shown=True
        overlay.token=self.token
        self.session.state['fg']=True
        overlay.click(None)  # Actual foreground does not match cached state.
        self.session.confirm.assert_not_called()
        self.front=222
        overlay.token=None
        overlay.click(None)
        self.session.confirm.assert_not_called()
        overlay.token=self.token
        overlay.click(None)
        overlay.click(None)
        self.session.confirm.assert_called_once_with(self.token)
        self.u.SetForegroundWindow.assert_not_called()
        self.panel.root.winfo_id.assert_not_called()

    def test_hud_style_is_non_activating_even_when_clickable(self):
        overlay=object.__new__(self.ui.Overlay)
        overlay.top=Mock()
        flags=[0x80000]
        self.u.GetWindowLongW.side_effect=lambda h,index:flags[0]
        self.u.SetWindowLongW.side_effect=lambda h,index,value:flags.__setitem__(0,value)
        for enabled in (False,True,False):
            self.assertTrue(overlay.style(enabled))
            self.assertTrue(flags[0]&0x08000000)
            self.assertEqual(bool(flags[0]&0x20),not enabled)
        self.u.SetForegroundWindow.assert_not_called()

    def test_hud_show_hide_never_deiconifies_or_focuses(self):
        o=object.__new__(self.ui.Overlay)
        o.app=self.panel
        o.token=o.last_text=None
        o.shown=False
        o.top,o.info,o.accept=Mock(),Mock(),Mock()
        o.style=Mock(return_value=True)
        o.accept.winfo_manager.return_value=''
        o.top.winfo_reqwidth.return_value=300
        o.top.winfo_screenwidth.return_value=1920
        self.front=222
        ready=dict(self.session.state,fg=True)
        o.sync(ready)
        self.assertTrue(o.shown)
        self.assertEqual(o.token,self.token)
        o.accept.pack.assert_called_once()
        o.style.assert_called_with(True)
        o.top.attributes.assert_called_with('-alpha',.95)
        o.accept.winfo_manager.return_value='pack'
        o.sync(dict(ready,pending=True))
        self.assertIsNone(o.token)
        o.style.assert_called_with(False)
        o.accept.pack_forget.assert_called_once()
        self.front=333
        o.sync(ready)
        o.top.attributes.assert_called_with('-alpha',0.)
        self.assertFalse(o.shown)
        o.top.deiconify.assert_not_called()
        o.top.focus_force.assert_not_called()
        self.u.SetForegroundWindow.assert_not_called()
        self.session.confirm.assert_not_called()


if __name__ == '__main__':
    unittest.main()
