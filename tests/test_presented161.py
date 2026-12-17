"""No window API, native capture session, device or game data in these tests."""
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import numpy as np

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'client'))
import game_frames
from city_noa import RoadLock
from lookout import Sample


class FakeCapture:
    """Call the registered callbacks synchronously with generated pixels."""
    def __init__(self,**options):
        self.options=options
        self.callbacks={}
        self.control=Mock(spec=['stop'])

    def event(self,fn):
        self.callbacks[fn.__name__]=fn
        return fn

    def start_free_threaded(self):
        return self.control

    def send(self,sequence=1,width=960,height=540):
        pixels=np.full((height,width,4),(11,22,33,255),np.uint8)
        frame=SimpleNamespace(width=width,height=height,timespan=sequence,frame_buffer=pixels)
        self.callbacks['on_frame_arrived'](frame,self.control)
        return pixels

    def closed(self):
        self.callbacks['on_closed']()


class PresentedFrames(unittest.TestCase):
    def setUp(self):
        self.hwnd=901
        self.enabled=True
        self.now=30.
        self.captures=[]

        def create(**kwargs):
            result=FakeCapture(**kwargs)
            self.captures.append(result)
            return result

        self.enterContext(patch.dict(sys.modules,windows_capture=SimpleNamespace(WindowsCapture=create)))
        self.enterContext(patch.object(game_frames,'foreground',side_effect=lambda:self.hwnd))
        self.enterContext(patch.object(game_frames,'time',SimpleNamespace(monotonic=lambda:self.now)))
        self.enterContext(patch.object(game_frames.evo_io,'game_foreground',
                                       side_effect=AssertionError('real game foreground check')))
        self.p=game_frames.Presented(lambda:self.enabled)
        self.addCleanup(self.p.close)
        # No native thread is started and timeouts do not sleep.
        self.wait=self.enterContext(patch.object(self.p.pending,'wait',
                                                side_effect=lambda timeout:self.p.pending.is_set()))

    def open(self):
        with self.assertRaisesRegex(ValueError,'新画面'):
            self.p.read()
        self.wait.assert_called_with(.19)
        return self.captures[-1]

    def test_exact_window_rgb_copy_and_one_read_per_presentation(self):
        cap=self.open()
        self.assertEqual(cap.options['window_hwnd'],self.hwnd)
        self.assertFalse(cap.options['cursor_capture'])
        source=cap.send(17,1280,720)
        source[:]=0
        stamp,image,generation,sequence=self.p.read()
        self.assertEqual((stamp,generation,sequence),(self.now,self.p.generation,17))
        self.assertEqual(image.shape,(540,960,3))
        self.assertEqual(image[0,0].tolist(),[11,22,33])
        with self.assertRaisesRegex(ValueError,'新画面'):
            self.p.read()
        self.now+=.1
        cap.send(18)
        # Identical pixel content with a later presentation is a distinct frame.
        stamp,image2,_,sequence=self.p.read()
        self.assertEqual((stamp,sequence),(self.now,18))
        self.assertTrue(np.array_equal(image,image2))

    def test_duplicate_older_and_invalid_sizes_are_ignored(self):
        cap=self.open()
        cap.send(10)
        self.p.read()
        for sequence,w,h in ((9,960,540),(10,960,540),(11,620,360),
                             (12,640,320),(13,640,640),(14,1200,400)):
            with self.subTest(sequence=sequence):
                cap.send(sequence,w,h)
                with self.assertRaisesRegex(ValueError,'新画面'):
                    self.p.read()
        cap.send(15)
        cap.send(16)
        self.assertEqual(self.p.read()[-1],16)

    def test_stale_and_future_images_are_not_delivered(self):
        cap=self.open()
        for seq,age in enumerate((.205,-.01)):
            cap.send(seq+1)
            self.now+=age
            with self.assertRaisesRegex(ValueError,'过期'):
                self.p.read()
            with self.assertRaisesRegex(ValueError,'新画面'):
                self.p.read()

    def test_no_permission_or_foreground_never_starts_capture(self):
        for self.enabled,self.hwnd in ((False,901),(True,None)):
            with self.assertRaisesRegex(ValueError,'切回'):
                self.p.read()
        self.assertFalse(self.captures)

    def test_close_and_late_callbacks_cannot_replace_new_generation(self):
        old=self.open()
        old.send(20)
        previous=self.p.generation
        self.hwnd=902
        new=self.open()
        self.assertGreater(self.p.generation,previous)
        old.control.stop.assert_called_once()
        new.send(1)
        old.send(21)
        old.closed()
        self.assertEqual(self.p.handle,902)
        self.assertEqual(self.p.read()[2:],(self.p.generation,1))
        new.closed()
        self.assertIsNone(self.p.latest)
        self.assertIsNone(self.p.handle)
        self.open()
        new.control.stop.assert_called_once()

    def test_permission_revoked_with_pending_frame(self):
        cap=self.open()
        cap.send()
        self.enabled=False
        with self.assertRaisesRegex(ValueError,'切回'):
            self.p.read()
        self.assertIsNone(self.p.latest)
        self.assertFalse(self.p.pending.is_set())
        cap.control.stop.assert_called_once()
        cap.send(2)
        self.assertFalse(self.p.pending.is_set())

    def test_foreground_changed_during_conversion_or_read(self):
        cap=self.open()
        original=game_frames.cv2.resize

        def lose_focus(*args,**kwargs):
            self.hwnd=None
            return original(*args,**kwargs)

        with patch.object(game_frames.cv2,'resize',side_effect=lose_focus):
            cap.send(1)
        self.assertFalse(self.p.pending.is_set())
        self.hwnd=901
        cap.send(2)
        with patch.object(game_frames,'foreground',side_effect=[901,None]):
            with self.assertRaisesRegex(ValueError,'切回'):
                self.p.read()

    def test_foreground_changed_before_callback_stops_capture(self):
        cap=self.open()
        self.hwnd=930
        cap.send()
        cap.control.stop.assert_called_once()
        self.assertFalse(self.p.pending.is_set())


class PresentedLane(unittest.TestCase):
    def setUp(self):
        self.now=100.
        self.packet=0
        self.position=(523,.28,.003,.51)
        self.lock=RoadLock(lambda f:self.position)
        self.route=SimpleNamespace(lanes=(523,),arrives=True,turnout=False,limited=False)

    def step(self,*,presented=True,paint=False,dt=.1,stamp=None,inc=True,engaged=False,
             reason='',good=8,**changes):
        self.now+=dt
        self.packet+=int(inc)
        f=dict(live=True,online=False,ai=False,status=2,gear=1,x=0.,y=0.,z=42.,
               yaw=0.,speed=0.,packet=self.packet)
        f.update(changes)
        s=Sample(self.now if stamp is None else stamp,(),960,540,good,
                 reason=reason,paint=paint,presented=presented)
        self.lock.observe(f,self.now,s,engaged=engaged,path=self.route)
        return self.lock.ready

    def align(self):
        for _ in range(12):
            self.step()
        self.assertTrue(self.lock.aligned and self.lock.ready and self.lock.map_lock)
        self.assertFalse(self.lock.marked)

    def test_stationary_no_paint_matching_directed_lane(self):
        for _ in range(7):
            self.assertFalse(self.step())
        self.align()
        self.assertEqual(self.lock.lane,523)
        self.assertTrue(self.step(speed=32.,engaged=True))

    def test_no_blank_gdi_fallback_but_real_paint_still_works(self):
        for _ in range(20):
            self.assertFalse(self.step(presented=False))
        self.assertFalse(self.lock.map_lock)
        for _ in range(4):
            self.step(presented=False,paint=True)
        self.assertTrue(self.lock.marked and self.lock.ready)
        self.assertFalse(self.lock.map_lock)

    def test_switch_to_gdi_flushes_prior_window_evidence(self):
        self.align()
        self.assertFalse(self.step(presented=False))
        self.assertFalse(self.lock.map_images)
        for _ in range(5):
            self.assertFalse(self.step())
        self.assertTrue(self.step())

    def test_same_image_and_too_short_burst_cannot_build_lock(self):
        for _ in range(10):
            self.step(presented=False)
        stamp=self.now+.01
        for _ in range(10):
            self.assertFalse(self.step(dt=.02,stamp=stamp))
        self.assertEqual(len(self.lock.map_images),1)
        self.step(presented=False)
        for _ in range(8):
            self.assertFalse(self.step(dt=.04))
        self.assertTrue(self.step(dt=.14))

    def test_wrong_lane_and_unverified_route_never_grant_map_lock(self):
        for change in (dict(lanes=(525,)),dict(lanes=()),dict(arrives=False),
                       dict(turnout=True),dict(limited=True)):
            with self.subTest(change=change):
                self.lock.reset()
                original=self.route
                self.route=SimpleNamespace(**{**vars(original),**change})
                for _ in range(14):
                    self.assertFalse(self.step())
                self.assertFalse(self.lock.map_images)
                self.route=original

    def test_stricter_map_tolerances_and_lane_change(self):
        self.align()
        for pos in ((523,.86,0.,0.),(523,0.,.18,0.),(523,0.,0.,1.26),(525,0.,0.,0.)):
            with self.subTest(pos=pos):
                self.position=pos
                for _ in range(10):
                    self.assertFalse(self.step())
                self.assertFalse(self.lock.map_lock)
        self.position=(523,.2,.01,.4)
        self.align()
        self.position=(525,.2,.01,.4)
        self.assertFalse(self.step(engaged=True))
        self.assertIsNone(self.lock.lane)

    def test_delayed_regressed_failed_or_missing_frames(self):
        for kind in ('delay','expired','regression','too_few','capture_error','missing'):
            with self.subTest(kind=kind):
                self.align()
                if kind=='delay':
                    old=self.now
                    self.step(stamp=old,dt=.16)
                    self.step(stamp=old,dt=.16)
                elif kind=='expired':
                    self.step(stamp=self.now-.3)
                elif kind=='regression':
                    self.step(stamp=self.now-.01)
                elif kind=='too_few':
                    self.step(good=3)
                elif kind=='capture_error':
                    self.step(reason='模拟采集异常')
                else:
                    self.now+=.1
                    self.packet+=1
                    f=dict(live=True,online=False,ai=False,status=2,gear=1,x=0.,y=0.,
                           z=42.,yaw=0.,speed=0.,packet=self.packet)
                    self.lock.observe(f,self.now,None,path=self.route)
                self.assertFalse(self.lock.ready or self.lock.map_lock)

    def test_telemetry_timeout_repeat_and_wrong_session_clear_map_history(self):
        for options in (dict(dt=.31),dict(online=True),dict(status=3),dict(ai=True),
                        dict(inc=False,dt=.24),dict(pit=True),dict(wrong_way=True)):
            with self.subTest(options=options):
                self.align()
                self.assertFalse(self.step(**options))
                self.assertFalse(self.lock.map_images or self.lock.ready)


if __name__=='__main__':
    unittest.main()
