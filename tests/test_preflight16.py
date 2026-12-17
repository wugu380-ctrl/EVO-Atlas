"""Synthetic single-player road frames only. No game, capture or input device."""
from copy import deepcopy
from dataclasses import replace
from pathlib import Path
import sys
import unittest

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'client'))
from navigation import Route
from pilot import Driver, Profile
from traffic import Plan, preflight


class TrafficPreflight(unittest.TestCase):
    def setUp(self):
        xyz = np.zeros((500, 3))
        xyz[:, 2] = np.arange(500)
        self.path = Route(xyz, [], [3], (0., 499.), True)
        self.pose = self.path.locate(0., 0., 35., 0.)
        self.driver = Driver(self.path, Profile('test'), .90)
        self.front = Plan(0., 55./3.6, 0., '前视畅通', None, 0)

    def frame(self, gap=35., speed=28.):
        other = dict(id=456, x=0., y=0., z=35.+gap, age=0.,
                     velocity=(0., 0., 0.), yaw=0.)
        return dict(x=0., y=0., z=35., yaw=0., speed=speed, gear=2,
                    traffic=True, online=False, solo=False, active_cars=2,
                    opponents=[other], front_guard=self.front)

    def check(self, f, now=100.):
        return preflight(f, self.pose, now, self.driver)

    def test_current_frame_replaces_earlier_clear_offer(self):
        clear = self.frame()
        self.driver.step(clear, 99.9, self.pose)
        self.assertEqual('', self.check(clear, 99.9))
        previous = self.driver.race
        self.assertGreater(previous.cap * 3.6, 28.)
        self.assertIn('紧急制动', self.check(self.frame(6.)))
        self.assertIs(self.driver.race, previous)
        self.assertIn('停车等待', self.check(self.frame(6., 0.)))
        self.assertIn('减速', self.check(self.frame(35., 45.)))

    def test_visual_can_only_restrict(self):
        f = self.frame()
        self.assertEqual('', self.check(f))
        f['front_guard'] = replace(self.front, cap=10./3.6)
        self.assertIn('减速', self.check(f))
        f['front_guard'] = replace(self.front, brake=.85)
        self.assertIn('紧急制动', self.check(f))
        f['front_guard'] = replace(self.front, cap=0.)
        self.assertIn('停车等待', self.check(f))

    def test_read_only_before_and_after_driver_step(self):
        reference = Driver(self.path, Profile('test'), .90)
        for i, gap in enumerate((35., 31., 6., 28., 35.)):
            t = 100.+i*.1
            f = self.frame(gap)
            before = deepcopy(f)
            history = self.driver.traffic
            hints, motion = history.hints, history.motion
            self.check(f, t)
            self.check(f, t)
            self.assertIs(history.hints, hints)
            self.assertIs(history.motion, motion)
            self.assertEqual(vars(history), vars(reference.traffic))
            self.assertEqual(f, before)
            self.driver.step(f, t, self.pose)
            reference.step(before, t, self.pose)
            self.check(f, t)
            self.assertEqual(vars(history), vars(reference.traffic))
            self.assertEqual(self.driver.race, reference.race)

    def test_invalid_traffic_never_uses_clear_visual_as_fallback(self):
        f = self.frame()
        for changed in (dict(online=True), dict(active_cars=3), dict(opponents=[]),
                        dict(front_guard=None), dict(front_guard=replace(self.front, cap=float('nan')))):
            with self.subTest(changed=changed):
                self.assertTrue(self.check(dict(f, **changed)))
        f['opponents'][0]['age'] = .26
        self.assertTrue(self.check(f))
        del f['opponents'][0]['age']
        self.assertTrue(self.check(f))
        self.assertIsNone(self.driver.traffic.time)

    def test_without_ai_leaves_visual_checks_to_caller(self):
        self.assertEqual('', self.check(dict(traffic=False)))


if __name__ == '__main__':
    unittest.main()
