"""Synthetic image and box observations. No game, window, controls or screenshots."""
from pathlib import Path
from types import SimpleNamespace
import sys
import unittest
from unittest.mock import Mock

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
from lookout import Following, Sample, junction_guard
from traffic import Plan
from traffic_vision import Detector


def car(center=500, width=60, bottom=260, score=.8):
    return ("car", score, center-width//2, bottom-round(width*.75), center+width//2, bottom)


def frame(t, *boxes, **kw):
    return Sample(t, tuple(boxes), 1000, 500, 12, **kw)


class FrontTraffic(unittest.TestCase):
    def setUp(self):
        self.f = Following()
        self.base = 55/3.6

    def plan(self, t, *boxes, kmh=50, **kw):
        return self.f.evaluate(frame(t, *boxes), t+.015, kmh, "high", **kw)

    def test_empty_and_side_lane(self):
        for i in range(10):
            plan = self.plan(1+.1*i, car(200), car(800), car(score=.27))
            self.assertEqual((plan.cap, plan.offset, plan.brake), (self.base, 0, 0))
        self.assertIn("检出", self.f.summary)
        self.assertNotIn("安全", self.f.summary)

    def test_cut_in_from_either_side_before_crossing(self):
        for sign in (-1, 1):
            self.f = Following()
            plans = [self.plan(1+.1*i, car(500+sign*delta, 48, 235))
                     for i, delta in enumerate((234, 205, 176))]
            self.assertEqual(plans[1].cap, self.base)
            self.assertEqual(plans[2].mode, "侧向切入")
            self.assertGreater(plans[2].brake, 0)
            self.assertEqual(plans[2].offset, 0)

    def test_going_away_and_reordered_detections(self):
        for i in range(6):
            boxes = (car(675+20*i, 48, 235), car(325-20*i, 48, 235))
            plan = self.plan(1+.1*i, *(boxes[::-1] if i%2 else boxes))
            self.assertEqual(plan.cap, self.base)

    def test_decelerating_lead_brakes_earlier_than_same_size_static(self):
        for i, size in enumerate((32, 36, 40)):
            approaching = self.plan(1+.1*i, car(width=size))
        still = Following().evaluate(frame(1.2, car(width=40)), 1.21, 50, "high")
        self.assertLess(approaching.cap, still.cap)
        self.assertGreater(approaching.brake, still.brake)
        self.assertEqual(approaching.mode, "前车接近")

    def test_one_noisy_box_is_not_expansion(self):
        for i, size in enumerate((32, 42, 40)):
            plan = self.plan(1+.1*i, car(width=size))
            self.assertNotEqual(plan.mode, "前车接近")

    def test_stop_misses_and_gradual_release(self):
        self.assertEqual(self.plan(1., car(width=132)).cap, 0)
        for i in range(1, 11):
            plan = self.plan(1+.1*i, kmh=0)
            self.assertEqual(plan.cap, 0)
            self.assertGreaterEqual(plan.brake, .3)
        first = self.plan(2.1, kmh=0)
        self.assertGreater(first.cap, 0)
        self.assertLess(first.cap, .3)
        for i in range(1, 80):
            update = self.plan(2.1+.1*i, kmh=0)
            self.assertLessEqual(update.cap-first.cap, .221)
            first = update
        self.assertAlmostEqual(first.cap, self.base)

    def test_no_repeat_poll_clock_and_no_stale_pedal(self):
        stop = frame(1., car(width=130))
        initial = self.f.evaluate(stop, 1., 50, "high")
        until = self.f.hold_until
        for i in range(1, 13):
            p = self.f.evaluate(stop, 1.+.01*i, 0, "high")
            self.assertEqual(self.f.hold_until, until)
            self.assertEqual(len(self.f.tracks[0]), 1)
            self.assertLess(p.brake, initial.brake)
        self.assertGreaterEqual(p.brake, .3)

    def test_suspected_chase_view_blocks_offer_but_not_emergency_braking(self):
        large = ("car", .58, 380, 252, 561, 432)
        for speed in (0, 38):
            self.f = Following()
            with self.assertRaisesRegex(ValueError, "车头视角"):
                self.plan(1., large, kmh=speed, engaged=False)
            with self.assertRaisesRegex(ValueError, "车头视角"):
                self.plan(1.1, kmh=speed, engaged=False)
        self.f = Following()
        command = self.plan(1., large, engaged=True)
        self.assertEqual(command.cap, 0.)
        self.assertEqual(command.brake, 1.)
        self.assertGreaterEqual(self.plan(1.1, large, kmh=0, engaged=True).brake, .3)

    def test_expired_frames_camera_errors_and_unsupported_boxes(self):
        for sample in (frame(1.), frame(2.), Sample(1.55, (), 960, 540, 3),
                       Sample(1.55, (), 960, 540, 8, "遮挡"), frame(1.55, car(score=float("nan"))),
                       frame(1.55, ("car", .9, 320, 100, 300, 110))):
            with self.assertRaises(ValueError):
                self.f.evaluate(sample, 1.6, 40, "high")
        self.assertEqual(self.plan(2., car(width=140)).cap, 0)
        with self.assertRaisesRegex(ValueError, "时间异常"):
            self.plan(1.95)

    def test_low_light_summary(self):
        sample = frame(2., car(width=132), night=True)
        self.f.evaluate(sample, 2.02, 35, "high")
        self.assertIn("低光增强", self.f.summary)
        self.assertIn("1 个目标", self.f.summary)
        self.assertIn("跟停", self.f.summary)


class RoadImage(unittest.TestCase):
    def test_night_crop_exposure_and_coordinate_reprojection(self):
        full = np.full((500, 1000, 3), 24, np.uint8)
        detector = object.__new__(Detector)
        detector._cv = SimpleNamespace(LUT=lambda crop, lut: lut[crop])
        original = ("car", .73, 440, 220, 480, 250)
        extra = [("car", .84, 241, 94, 281, 126),  # duplicate at full-frame position
                 ("car", .67, 310, 89, 352, 129),
                 ("bus", .9, 0, 50, 155, 139),  # truncated edge
                 ("truck", .92, 60, 55, 245, 191),  # near object
                 ("car", .32, 190, 70, 212, 91)]  # weak
        detector.detect = Mock(side_effect=[[original], extra])
        boxes = detector.detect_road(full, night=True)
        self.assertEqual(boxes, [original, ("car", .67, 510, 214, 552, 254)])
        crop = detector.detect.call_args.args[0]
        self.assertEqual(crop.shape, (250, 600, 3))
        self.assertGreater(int(crop[0,0,0]), 24)
        self.assertTrue((full == 24).all())

    def test_daytime_single_inference(self):
        detector = object.__new__(Detector)
        detector.detect = Mock(return_value=[car()])
        self.assertEqual(detector.detect_road(np.zeros((500, 1000, 3), np.uint8)), [car()])
        self.assertEqual(detector.detect.call_count, 1)


class RoadGuard(unittest.TestCase):
    def check(self, pos, plan, turnout=False):
        route = SimpleNamespace(junctions=[(157, "far"), (104, "near")], turnout=turnout)
        return junction_guard(route, SimpleNamespace(s=pos), plan, 20.)

    def test_parking_and_crossing_require_player(self):
        plan = Plan(0, 15., 0., "前视试验", None, 0)
        with self.assertRaisesRegex(ValueError, "手动驶入"):
            self.check(10, plan, True)
        with self.assertRaisesRegex(ValueError, "手动通过"):
            self.check(99, plan)
        self.assertIs(self.check(10, plan), plan)

    def test_nearest_junction_and_stop_precedence(self):
        plan = Plan(0, 15., .8, "前视减速", None, 1)
        p = self.check(90, plan)
        self.assertLess(p.cap, 5.)
        self.assertGreaterEqual(p.brake, .8)
        stop = self.check(94, Plan(0, 0., .5, "前视跟停", None, 1))
        self.assertEqual((stop.mode, stop.cap), ("路口前停车交还", 0.))
        self.assertGreaterEqual(stop.brake, .5)


if __name__ == "__main__":
    unittest.main()
