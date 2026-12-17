import sys, tempfile
from pathlib import Path
import unittest, math
from unittest.mock import patch
import numpy as np
sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'client'))
from test_assistant import frame,FakeWheel
from lookout import Sample
from navigation import Route
import solo,session,city_noa
from pilot import Profile

class View:
    current=Sample(0,(),0,0,0,'等待')
    def pause(self):pass
    def start(self):pass

class Noa(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path=Route(np.array([[0.,0.,float(i)] for i in range(500)]),[(180.,220.,'右转',24.)],[3,7],(0.,499.),True)
        self.wheels=[]
        def factory():
            w=FakeWheel(); self.wheels.append(w);return w
        self.s=solo.Assistant(factory,Path(tmp.name),settings=lambda:'high')
        self.s.lookout=View()
        self.lane=3
        self.angle=0.
        self.s.road_lock=city_noa.RoadLock(lambda f:(self.lane,0.,self.angle,0.))
        self.addCleanup(self.s.nav_pool.shutdown,wait=True,cancel_futures=True)
        self.addCleanup(self.s.drop,'test')
        self.enterContext(patch.object(session,'profile',return_value=Profile('test')))
        self.enterContext(patch.object(session,'installed',side_effect=ValueError('free roam')))
        self.enterContext(patch.object(solo,'directions',return_value=self.path))
        self.enterContext(patch.object(session,'directions',side_effect=AssertionError('unexpected second plan')))
        self.enterContext(patch.object(solo.evo_io,'Reader',side_effect=AssertionError('no system inputs')))
        self.now,self.packet=100.,0
        self.step()
        self.s.set_target((0.,499.))
        self.step()
        self.s.request.put(('visual',self.s.rev,True))
        self.step()

    def step(self,paint=True,fg=True,toggle=False,inc=True,dt=.10,old=False,boxes=(),**changes):
        self.now+=dt
        if inc:self.packet+=1
        f=frame()
        f.update(car='test',track='Eifel',layout='Freeroam',session_name='Free Roam',speed=25.,
                 x=0.,y=0.,z=35.,yaw=0.,packet=self.packet,gpacket=self.packet,gear=2,gas=0.,track_length=0.)
        f.update(changes)
        if not old:
            self.s.lookout.current=Sample(self.now,boxes,960,540,12,paint=paint)
        self.s.step(f,self.now,fg=fg,toggle=toggle)
        return self.s.state

    def ready(self,**changes):
        for i in range(11):s=self.step(**changes)
        self.assertTrue(s['offer'],str(s['msg'])+' '+str(s.get('vision_note')))
        self.assertFalse(s['writing'])
        return s['offer']

    def active(self):
        self.ready()
        s=self.step(toggle=True)
        self.assertTrue(s['writing'],s['msg'])
        self.assertIs(self.s.path,self.path)
        return self.wheels[0]

    def test_pause_resume_view_but_no_authority(self):
        w=self.active()
        self.assertTrue(self.step(live=False,status=3)['view_wait'])
        self.assertEqual(w.closed,1)
        for _ in range(3):self.assertFalse(self.step(live=False)['visual'])
        for _ in range(9):
            s=self.step(toggle=True)
            self.assertFalse(s['writing'] or s['offer'])
        self.assertTrue(s['visual'])
        for _ in range(12):s=self.step()
        self.assertTrue(s['offer'])
        self.assertFalse(s['writing'])
        self.assertEqual(len(self.wheels),1)

    def test_transient_frame_loss_does_not_reuse_offer(self):
        token=self.ready()
        self.step(live=False)
        self.s.confirm(token)
        for _ in range(24):s=self.step()
        self.assertTrue(s['visual'] and s['offer'])
        self.assertNotEqual(token,s['offer'])
        self.assertFalse(self.wheels)

    def test_no_auto_camera_after_long_outage(self):
        self.ready()
        self.step(live=False)
        for _ in range(36):self.step(live=False)
        for _ in range(24):s=self.step()
        self.assertFalse(s['visual'] or s['view_wait'] or s['offer'])

    def test_no_camera_restoration_in_other_session(self):
        self.ready()
        self.step(live=False,status=3)
        for _ in range(25):s=self.step(car='different')
        self.assertFalse(s['visual'] or s['view_wait'] or s['offer'])

    def test_user_can_cancel_view_during_pause(self):
        self.ready()
        self.step(live=False,status=3)
        self.s.request.put(('visual',self.s.rev,False))
        self.step(live=False,status=3)
        for _ in range(24):s=self.step()
        self.assertFalse(s['visual'] or s['view_wait'] or s['offer'])

    def test_neutral_rolling_refused_at_confirmation(self):
        self.ready(speed=6.)
        s=self.step(speed=6.,gear=0,toggle=True)
        self.assertFalse(s['writing'] or s['offer'] or self.wheels)
        for _ in range(14): self.assertFalse(self.step(speed=6.,gear=0)['offer'])
        self.assertTrue(self.step(speed=6.,gear=1)['offer'])

    def test_moving_half_pedals_withdraw_road_offer(self):
        self.ready()
        for speed,gas,brake in ((1.,.488,.512),(25.,.5,.5),(25.,.511,.489)):
            s=self.step(speed=speed,gas=gas,brake=brake)
            self.assertFalse(s['offer'] or s['writing'] or self.wheels)
            self.assertIn('50%',s['msg'])
        for gas,brake in ((.5,0.),(0.,.5),(.487,.5),(.5,.513)):
            self.assertTrue(self.step(gas=gas,brake=brake)['offer'])

    def test_moving_half_pedals_block_road_confirmation_frame(self):
        self.ready()
        s=self.step(toggle=True,gas=.5,brake=.5)
        self.assertFalse(s['writing'] or s['offer'] or self.wheels)
        self.assertIn('50%',s['msg'])
        self.ready()
        self.assertFalse(self.wheels)

    def test_moving_half_pedals_block_lap_offer_and_confirmation(self):
        from pilot import Path as Track
        pts=[(p['x'],p['y'],p['z']) for p in map(frame,range(320))]
        track=Track(pts,track='Oval',layout='Long',left=[6.]*320,right=[6.]*320)
        self.enterContext(patch.object(session,'installed',return_value=(track,None)))
        self.enterContext(patch.object(solo.starter,'lookup',return_value=None))
        bad=dict(frame(),gas=.5,brake=.5)
        s=self.step(**bad)
        self.assertEqual(s['category'],'laps')
        self.assertFalse(s['offer'])
        self.assertIn('50%',s['msg'])
        self.assertTrue(self.step(**frame())['offer'])
        s=self.step(toggle=True,**bad)
        self.assertFalse(s['writing'] or s['offer'] or self.wheels)
        self.assertIn('50%',s['msg'])

    def test_stationary_half_pedals_still_use_settling(self):
        pedals=dict(speed=0.,gas=.5,brake=.5,gear=1)
        self.ready(**pedals)
        s=self.step(toggle=True,**pedals)
        self.assertTrue(s['writing'] and self.s.settling)
        self.assertFalse(s['active'])
        self.assertEqual(self.wheels[0].writes,[(0.,0.,.6,1.,False,False)])

    def test_parking_to_road_needs_fresh_press(self):
        for i in range(15):
            s=self.step(in_box=True,pit=True,toggle=True)
            self.assertIsNone(s['offer'])
        self.assertFalse(self.step(toggle=True)['writing'])
        self.ready()
        self.assertFalse(self.wheels)
        self.assertTrue(self.step(toggle=True)['writing'])

    def test_no_paint_or_repeated_image_never_qualifies(self):
        for i in range(16):self.assertFalse(self.step(paint=False)['offer'])
        for i in range(15):self.assertFalse(self.step(old=i>0)['offer'])
        self.assertFalse(self.wheels)

    def test_started_output_released_on_lane_change(self):
        w=self.active();n=len(w.writes)
        self.lane+=1
        self.assertFalse(self.step()['writing'])
        self.assertEqual(n,len(w.writes));self.assertEqual(w.closed,1)

    def test_follow_approved_straight_connection(self):
        self.path.continuations=((37.,41.,3,7),)
        w=self.active()
        def joining(f):raise city_noa.Connector(7)
        self.s.road_lock.locate=joining
        for z in (37.,38.,39.,40.):
            self.assertTrue(self.step(z=z)['writing'])
        self.s.road_lock.locate=lambda f:(7,0.,0.,0.)
        self.assertTrue(self.step(z=41.)['writing'])
        self.assertEqual(w.closed,0)

    def test_only_approved_join_before_transition(self):
        self.path.continuations=((37.,41.,3,7),)
        def merging(f):raise city_noa.Connector(9)
        w=self.active()
        self.s.road_lock.locate=merging
        self.assertFalse(self.step(z=37.)['writing'])
        self.assertEqual(w.closed,1)

    def test_no_activation_on_connector(self):
        self.path.continuations=((37.,41.,3,7),)
        def joining(f):raise city_noa.Connector(7)
        self.s.road_lock.locate=joining
        for _ in range(18):self.assertFalse(self.step(z=38.,toggle=True)['offer'])
        self.assertFalse(self.wheels)

    def test_overshooting_a_straight_join(self):
        self.path.continuations=((100.,115.,3,7),)
        w=self.active()
        self.lane=7
        self.assertFalse(self.step(z=36.)['writing'])
        self.assertTrue(w.closed)

    def test_straight_merge_still_requires_handover(self):
        self.path.handover_zones=((50.,63.,'直行'),)
        for _ in range(14):self.assertFalse(self.step(z=35.)['offer'])
        self.assertFalse(self.wheels)

    def test_overdue_confirmation(self):
        token=self.ready()
        self.s.confirm(token)
        for i in range(17):self.step(fg=False)
        self.assertFalse(self.step()['writing'])
        self.assertFalse(self.wheels)

    def test_confirmation_not_valid_after_moving(self):
        token=self.ready()
        self.s.confirm(token)
        self.step(fg=False,z=38.)
        self.assertFalse(self.step(z=41.)['writing'])

    def test_oncoming_or_overspeed_rejected(self):
        self.angle=math.pi
        for i in range(10):self.assertFalse(self.step()['offer'])
        self.angle=0.
        for i in range(12):self.assertFalse(self.step(speed=64.)['offer'])
        self.path.turnout=True
        for i in range(3):self.assertFalse(self.step()['offer'])

    def test_intersection_full_span_and_braking_distance(self):
        for z in [153.,180.,201.,222.]:
            self.s.prev=None
            for i in range(11):
                self.assertFalse(self.step(z=z,speed=50.)['offer'])
        self.assertEqual(city_noa.junction_distance(self.path,201.),-21.)
        self.assertEqual(city_noa.junction_distance(self.path,227.),math.inf)

    def test_plateau_or_no_frame_releases(self):
        w=self.active()
        for i in range(3):s=self.step(inc=False)
        self.assertFalse(s['writing']);self.assertEqual(w.closed,1)
        self.assertFalse(self.step(old=True,dt=.6)['offer'])

    def test_city_route_supersedes_confirmation(self):
        old=self.ready()
        self.s.confirm(old)
        self.s.set_target((0.,430.))
        self.assertFalse(self.step(toggle=True)['writing'])
        self.assertFalse(self.s.pending)
        self.assertFalse(self.wheels)

    def test_no_tickets_bad_inputs(self):
        for delta in (dict(gear=-1),dict(pit=True),dict(wrong_way=True),dict(tyres_out=3),dict(online=True)):
            for i in range(10):
                self.assertFalse(self.step(toggle=True,**delta)['offer'])
        self.assertFalse(self.wheels)

    def test_short_dash_gap_then_unmarked(self):
        w=self.active()
        for i in range(4):self.assertTrue(self.step(paint=False)['writing'])
        for i in range(10):s=self.step(paint=False)
        self.assertFalse(s['writing']);self.assertEqual(w.closed,1)
        self.assertFalse(self.step()['writing'])

    def test_foreground_loss(self):
        w=self.active()
        self.assertFalse(self.step(fg=False)['writing'])
        self.assertEqual(w.closed,1)

    def virtual_log(self):
        import test_poi_events
        log=test_poi_events.LogTest()
        log.setUp()
        self.addCleanup(log.doCleanups)
        log.enter()
        self.s.events=log.follow
        self.s.places={'3':('Tankstelle',0.,0.,430.),'5':('Park',0.,0.,445.)}
        return log

    def test_native_selection_during_map_resume(self):
        log=self.virtual_log()
        w=self.active()
        self.step(status=3,live=False)
        self.assertEqual(w.closed,1)
        log.append(7.,'Navigate to poi 3 Tankstelle')
        self.step(status=2,live=False,toggle=True)
        for i in range(10):s=self.step()
        self.assertEqual(s['destination'],(0.,430.))
        self.assertEqual(s['native']['name'],'Tankstelle')
        self.assertFalse(s['writing'] or s['offer'] or s['pending'])

    def test_gap_recheck_and_changed_destination(self):
        log=self.virtual_log()
        log.append(7.,'Navigate to poi 3 Tankstelle')
        for i in range(6):s=self.step()
        self.assertEqual(s['destination'],(0.,430.))
        self.s.step(None,self.now+.01,fg=False)
        self.assertEqual(self.step()['destination'],(0.,430.))
        self.s.step(None,self.now+.01,fg=False)
        log.append(13.,'Navigate to poi 5 Park')
        s=self.step(toggle=True)
        self.assertEqual(s['destination'],(0.,445.))
        self.assertFalse(s['writing'] or self.wheels)

    def test_online_after_gap_forgets_destination(self):
        log=self.virtual_log()
        log.append(7.,'Navigate to poi 3 Tankstelle')
        for i in range(6):self.step()
        self.s.step(None,self.now+.01,fg=False)
        self.step(online=True)
        self.assertIsNone(self.step()['native'])
        self.assertFalse(self.wheels)

    def test_gap_cannot_restore_manual_override_or_cancelled_poi(self):
        log=self.virtual_log()
        log.append(7.,'Navigate to poi 3 Tankstelle')
        for i in range(6):self.step()
        self.s.set_target((0.,405.))
        self.assertEqual(self.step()['destination'],(0.,405.))
        self.s.step(None,self.now+.01,fg=False)
        self.assertIsNone(self.step()['native'])
        log.now+=4
        log.append(121.,'Navigate to poi 5 Park')
        for i in range(6):s=self.step()
        self.assertEqual(s['destination'],(0.,445.))
        self.s.step(None,self.now+.01,fg=False)
        log.append(122.,'Cancel navigation')
        self.assertIsNone(self.step()['native'])

    def short_route(self):
        section=Route(np.array([[0.,0.,float(i)] for i in range(169)]),[],[3],(0.,168.),True)
        section.turnout=False
        self.path.arrives=False
        self.path.limited=True
        self.path.turnout=False
        self.s.route(None)
        self.s.last_guide=-100.
        return section

    def test_section_requires_separate_plan_before_junction(self):
        segment=self.short_route()
        with patch('navigation.plan',return_value=segment):
            self.ready()
            self.assertTrue(self.s.path.section_only)
            self.assertEqual(self.s.destination,(0.,499.))
            self.assertEqual(self.s.path.destination,(0.,168.))
            self.assertFalse(self.path.arrives)
            self.assertIn('仅辅助当前路段',self.s.message)
            self.assertTrue(self.step(toggle=True)['writing'])

    def test_reject_replanned_wrong_lane_or_crossing(self):
        segment=self.short_route()
        segment.lanes=(20,)
        with patch('navigation.plan',return_value=segment):
            for i in range(18):self.assertFalse(self.step(toggle=True)['offer'])
            segment.lanes=(3,)
            segment.junction_spans=[(112.,122.,'转向')]
            for i in range(18):self.assertFalse(self.step(toggle=True)['offer'])
        self.assertFalse(self.wheels)

    def test_limited_path_without_clear_handover_rejected(self):
        segment=self.short_route()
        self.path.junction_spans=[]
        with patch('navigation.plan',side_effect=AssertionError('no junction')) as planner:
            for i in range(12):self.assertFalse(self.step(toggle=True)['offer'])
        self.assertFalse(planner.called)
        self.assertFalse(self.wheels)

if __name__=='__main__':
    unittest.main()
