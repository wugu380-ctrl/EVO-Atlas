"""Synthetic single-player journeys without traffic. No captures or device calls."""
from pathlib import Path
import sys
import unittest
import numpy as np
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_noa15 as fixture
from city_noa import empty_trip, empty_section, RoadLock, Connector, junction_distance
from navigation import Route
from pilot import Driver, Profile
import solo


def road():
    path=Route(np.array([[0.,0.,i] for i in range(301)]),[(100.,125.,'右转',24.)],
               (12,13),(0.,300.),True)
    path.connections=((100.,125.,12,13),)
    return path


class ClearRoad(unittest.TestCase):
    def test_body_tracking_on_both_turn_directions(self):
        import math
        radius=10.
        arc=np.linspace(0.,math.pi/2,65)
        finish=35.+radius*math.pi/2
        for direction in (-1,1):
            points=[(0.,0.,z) for z in range(35)]
            points.extend((direction*radius*(1.-math.cos(a)),0.,35.+radius*math.sin(a))
                          for a in arc)
            points.extend((direction*(radius+x),0.,35.+radius) for x in range(1,61))
            route=Route(np.array(points),[(35.,finish,'turn',14.)],(1,2),points[-1][::2],True)
            route.connections=((35.,finish,1,2),)
            car=Profile('test')
            driver=Driver(empty_trip(route,car),car,.90)
            x=yaw=angle=peak=0.
            z=6.
            dt=.02
            speed=3.5
            for i in range(1100):
                f=dict(x=x,y=0.,z=z,yaw=yaw,speed=3.6*speed,gear=1)
                cmd=driver.step(f,i*dt)
                peak=max(peak,abs(driver.pose.error))
                angle+=(cmd.steer*car.gain(speed)-angle)*dt/.08
                slip=math.atan(.5*math.tan(angle))
                rotation=speed*dt*math.cos(slip)*math.tan(angle)/car.base
                x-=speed*dt*math.sin(yaw+.5*rotation+slip)
                z+=speed*dt*math.cos(yaw+.5*rotation+slip)
                yaw+=rotation
            self.assertGreater(driver.pose.s,80.)
            self.assertLess(peak,.53)

    def test_checked_connectors_keep_corner_speed_limits(self):
        path=road()
        p=Profile('test')
        self.assertLess(junction_distance(path,90.),20.)
        empty_trip(path,p)
        self.assertTrue(path.empty_only)
        self.assertTrue(np.isinf(junction_distance(path,90.)))
        self.assertLessEqual(path.plan(p,.90)[np.searchsorted(path.s,105.)]*3.6,21.61)
        self.assertGreater(path.plan(p,.90)[np.searchsorted(path.s,185.)]*3.6,50.)

    def test_reject_broken_and_unmatched_joins(self):
        for attr,value in (('connections',()),('connections',((100.,125.,12,99),)),
                ('connections',((101.,125.,12,13),)),('connections',((125.,100.,12,13),)),
                ('turnout',True),('limited',True),('arrives',False),('display_only',True)):
            path=road()
            setattr(path,attr,value)
            with self.subTest(attr=attr),self.assertRaises(ValueError):
                empty_trip(path,Profile('test'))
        for attr,value in (('grade',.22),('curve_abs',.175),('heading',.65)):
            path=road()
            getattr(path,attr)[66]=value
            with self.assertRaises(ValueError):
                empty_trip(path,Profile('test'))

    def test_empty_prefix_replanned_before_unreachable_turn(self):
        preview=road()
        preview.limited,preview.arrives=True,False
        preview.overview=object()
        start=dict(x=0.,y=0.,z=15.,yaw=0.)
        p=Profile('test')
        def new_route():
            q=Route(np.array([[0.,0.,i] for i in range(291)]),[(100.,125.,'右转',24.)],
                    (12,13),(0.,290.),True)
            q.connections=((100.,125.,12,13),)
            return q
        with patch('navigation.plan',return_value=new_route()) as plan:
            q=empty_section(preview,start,p)
            plan.assert_called_once()
            self.assertTrue(q.section_only and q.empty_only and q.arrives)
            self.assertIs(q.overview,preview.overview)
            self.assertEqual(q.continuations,preview.connections)
            self.assertTrue(preview.limited and not preview.arrives)
            self.assertEqual(q.plan(p)[-1],0.)
        for attr,value in (('lanes',(12,77)),('destination',(95.,290.)),
                           ('connections',((100.,286.,12,13),))):
            route=new_route()
            setattr(route,attr,value)
            with self.subTest(attr=attr),patch('navigation.plan',return_value=route):
                self.assertIsNone(empty_section(preview,start,p))
        with patch('navigation.plan',side_effect=AssertionError('invalid start')):
            self.assertIsNone(empty_section(preview,dict(start,z=272.),p))
            self.assertIsNone(empty_section(preview,dict(start,yaw=2.),p))
            preview.display_only=True
            self.assertIsNone(empty_section(preview,start,p))

    def test_empty_road_needs_verified_session(self):
        f=fixture.frame()
        f.update(track='Eifel',layout='Freeroam',session_name='Free Roam')
        self.assertTrue(solo.empty_road(f,'off'))
        for change in (dict(online=True),dict(ai=True),dict(session_name='Practice'),
                       dict(active_cars=2),dict(traffic=True),dict(solo=False),
                       dict(opponents=[{}]),dict(live=False)):
            self.assertFalse(solo.empty_road(dict(f,**change),'off'))
        for level in ('?','high','normal','low'):
            self.assertFalse(solo.empty_road(f,level))

    def test_confirm_once_no_fake_view_and_cancel_on_traffic_change(self):
        r=fixture.Noa()
        self.addCleanup(r.doCleanups)
        r.setUp()
        r.s.pause_camera()
        r.s.settings=lambda:'off'
        r.s.check_at=-1.
        r.path.connections=((180.,220.,3,7),)
        r.s.lookout.start=lambda: self.fail('camera attempted on empty road')
        for _ in range(15):
            s=r.step(paint=False)
        self.assertTrue(s['offer'] and s['telemetry_lock'],s['msg'])
        self.assertFalse(s['visual'] or s['writing'])
        self.assertTrue(r.step(toggle=True,paint=False)['writing'])
        r.s.settings=lambda:'high'
        r.s.check_at=-1.
        s=r.step(paint=False)
        self.assertFalse(s['writing'] or s['offer'])
        self.assertEqual(r.wheels[0].closed,1)
        self.assertFalse(r.s.road_lock.telemetry_lock)

    def test_no_camera_switch_or_output_for_live_high_traffic(self):
        r=fixture.Noa()
        self.addCleanup(r.doCleanups)
        r.setUp()
        r.s.pause_camera()
        r.s.live_clock=True
        with patch.object(r.s.lookout,'start') as start:
            r.step(fg=False)
            start.assert_not_called()
            for _ in range(15):s=r.step()
            start.assert_called_once()
        self.assertTrue(s['visual'] and s['offer'])
        self.assertFalse(s['writing'] or s['telemetry_lock'] or r.wheels)

    def test_overlap_at_fork_uses_only_approved_path(self):
        path=empty_trip(road(),Profile('test'))
        def locate(f):
            if 100<=f['z']<=125:
                raise Connector(55)
            return (12 if f['z']<100 else 13,0.,0.,0.)
        lock=RoadLock(locate)
        def step(i,z,engaged=True,x=0.):
            f=dict(live=True,online=False,ai=False,status=2,gear=1,x=x,y=0.,z=z,yaw=0.,
                   speed=26.,packet=i,solo=True,traffic=False,active_cars=1,opponents=[])
            lock.observe(f,i*.1,None,engaged,path,z-1.,empty_road=True)
            return lock.ready
        for i in range(10):step(i,90+i,False)
        self.assertTrue(lock.telemetry_lock)
        for i in range(10,37):self.assertTrue(step(i,90+i))
        self.assertEqual(lock.lane,13)
        lock.reset()
        for i in range(10):step(i,90+i,False)
        self.assertFalse(step(10,100,x=1.5))
        self.assertFalse(step(11,101,False))


class ShiftFeedback(unittest.TestCase):
    def setUp(self):
        r=self.r=fixture.Noa()
        self.addCleanup(r.doCleanups)
        r.setUp()
        self.wheel=r.active()
        r.s.echo.ok=True
        r.s.steering=fixture.session.SteeringWatch(verified=True)
        r.s.echo.history.clear()
        for n in range(10):
            r.s.echo.history.append((r.now-.016*(9-n),(-.012,0.,.2)))
        self.f=dict(gear=0,auto_gear=True,auto_clutch=True,gas=.68,
                    steer=-.012,brake=.20,speed=41.)

    def override(self,elapsed,**change):
        now=self.r.now+elapsed
        f=dict(self.f,**change)
        result=self.r.s.driver_override(f,now)
        self.r.s.prev=(now,f)
        return result

    def test_auto_blip_before_neutral_then_first(self):
        self.assertFalse(self.override(.016,gear=2))
        self.assertTrue(self.r.s.echo.cut_throttle)
        for n in range(2,13):
            self.assertFalse(self.override(.016*n))
            self.assertTrue(self.r.s.echo.cut_throttle)
        self.assertFalse(self.override(.216,gear=1,gas=0.))
        self.assertFalse(self.r.s.echo.cut_throttle)

    def test_auto_upshift_actual_cut_precedes_first_zero_command(self):
        r=self.r
        r.s.prev=(r.now,dict(r.s.prev[1],gear=1))
        r.s.echo.history.clear()
        r.s.echo.history.append((r.now,(0.,.57,0.)))
        state=r.step(dt=.016,gear=0,gas=0.,brake=0.,speed=54.,auto_clutch=True)
        self.assertTrue(state['writing'],state['msg'])
        self.assertTrue(r.s.echo.cut_throttle)
        self.assertEqual(self.wheel.writes[-1][1:],(0.,0.,0.,False,False))
        state=r.step(dt=.016,gear=2,gas=0.,brake=0.,speed=54.,auto_clutch=True)
        self.assertTrue(state['writing'])
        self.assertFalse(r.s.echo.cut_throttle)

    def test_cut_requires_neutral_transition_and_no_brake(self):
        r=self.r
        r.s.echo.history.clear()
        r.s.echo.history.append((r.now,(0.,.57,0.)))
        for change in (dict(gear=1),dict(brake=.08),dict(gas=.22),dict(auto_clutch=False),
                       dict(auto_gear=False),dict(steer=-.33),dict(speed=3.)):
            r.s.prev=(r.now,dict(gear=1))
            with self.subTest(change=change):
                self.assertTrue(self.override(.016,**dict(dict(gas=0.,brake=0.),**change)))

    def test_partial_pedal_without_shift_does_not_extend_timeout(self):
        self.assertFalse(self.override(.01,gear=2))
        self.assertTrue(self.override(.071,gear=2))
        self.assertEqual(self.r.s.exit_code,'throttle')

    def test_sustained_pedal_in_neutral(self):
        self.assertFalse(self.override(.016))
        self.assertFalse(self.override(.124))
        self.r.s.echo.history.append((self.r.now+.22,(-.012,0.,.2)))
        self.assertTrue(self.override(.261))

    def test_paddle_request_needed_in_manual_mode(self):
        self.assertTrue(self.override(.012,gear=2,auto_gear=False))
        self.r.s.echo.sent(solo.Demand(-.012,0.,.2,down=True),self.r.now+.014)
        self.assertFalse(self.override(.023,auto_gear=False))

    def test_no_exemption_for_player_brake_steer_or_cancel(self):
        for change in (dict(brake=.75),dict(steer=.4),dict(manual=True),
                       dict(gas=.95),dict(gear=1),dict(speed=2.),dict(brake=0.)):
            self.r.s.prev=self.r.now,dict(gear=2)
            with self.subTest(change=change):
                self.assertTrue(self.override(.016,**change))
        self.r.s.release.set()
        self.assertTrue(self.override(.02))

    def test_rolling_neutral_holds_line_without_launch_braking(self):
        r=self.r
        for i in range(10):
            state=r.step(dt=.016,z=35.+.18*i,x=.12,**self.f)
            self.assertTrue(state['writing'],state['msg'])
            steer,gas,brake,clutch,up,down=self.wheel.writes[-1]
            self.assertEqual((gas,clutch,up,down),(0.,0.,False,False))
            self.assertLess(brake,.24)
        self.assertNotEqual(steer,0.)
        state=r.step(dt=.016,z=36.8,gear=1,auto_clutch=True,gas=0.,speed=40.)
        self.assertTrue(state['writing'],state['msg'])
        self.assertFalse(r.s.echo.cut_throttle)
        self.assertEqual(self.wheel.closed,0)

    def test_cancel_during_blip_releases_once_and_logs_only_category(self):
        self.assertFalse(self.override(.016))
        self.r.s.live_clock=True
        state=self.r.step(toggle=True,**self.f)
        self.assertFalse(state['writing'])
        self.assertEqual(self.wheel.closed,1)
        import json
        record=json.loads((self.r.s.storage/'last_exit.json').read_text(encoding='utf-8'))
        self.assertEqual(record,{'reason':'cancel'})


if __name__=='__main__':
    unittest.main()
