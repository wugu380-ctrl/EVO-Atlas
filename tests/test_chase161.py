"""Generated boxes and timestamps only. No camera, detector, game or controls."""
from pathlib import Path
from functools import partial
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'client'))
from lookout import Following, Sample, chase_candidate


def tail(x=500, width=340, top=281, bottom=498, score=.92, label='car'):
    return label, score, x-width//2, top, x+width//2, bottom


def image(t, *boxes):
    return Sample(t, boxes, 1000, 500, 12, paint=True)


class ChaseView(unittest.TestCase):
    def setUp(self):
        self.follow = Following(chase=True)
        self.at = 100.

    def step(self, *boxes, dt=.1, kmh=0., engaged=False):
        self.at += dt
        return self.follow.evaluate(image(self.at,*boxes),self.at,kmh,'high',engaged=engaged)

    def calibrate(self):
        # Preserve the normal brake hold and gradual release after the first
        # (as yet unverified) obstruction. Never reset traffic history on lock.
        for i in range(100):
            self.follow.chase = True
            try:
                plan = self.step(tail(x=500+i%3,top=281+i%2))
            except ValueError:
                self.assertLess(i, 16)
        self.assertTrue(self.follow.tail_locked)
        self.assertEqual((plan.cap,plan.brake,plan.count),(55./3.6,0.,0))
        self.assertIn('已锁定本车车尾',self.follow.summary)

    def test_off_by_default_even_for_perfect_silhouette(self):
        self.follow = Following()
        for _ in range(18):
            with self.assertRaisesRegex(ValueError,'车头视角'):
                self.step(tail())
        self.assertFalse(self.follow.tail_locked)
        plan = self.step(tail(),kmh=42.,engaged=True)
        self.assertEqual((plan.cap,plan.brake),(0.,1.))

    def test_no_single_image_or_repeated_poll_lock(self):
        for i in range(40):
            with self.assertRaises(ValueError):
                self.step(tail(),dt=.1 if i==0 else 0.)
        self.assertFalse(self.follow.tail_locked)
        for _ in range(12):
            with self.assertRaises(ValueError):
                self.step(tail(),dt=.035)
        self.assertFalse(self.follow.tail_locked)

    def test_minimum_distinct_frames_and_time(self):
        for _ in range(7):
            with self.assertRaises(ValueError):
                self.step(tail(),dt=.13)
            self.assertFalse(self.follow.tail_locked)
        with self.assertRaises(ValueError):
            self.step(tail(),dt=.13)
        self.assertTrue(self.follow.tail_locked)
        self.assertEqual(self.follow.limit,0.)

    def test_never_calibrate_while_moving_or_already_engaged(self):
        for _ in range(24):
            with self.assertRaises(ValueError):
                self.step(tail(),kmh=1.)
        for _ in range(24):
            plan = self.step(tail(),kmh=0.,engaged=True)
            self.assertEqual(plan.cap,0.)
            self.assertGreater(plan.brake,.3)
        self.assertFalse(self.follow.tail_locked)

    def test_reject_near_weak_shifted_small_or_ambiguous_boxes(self):
        wrong = [tail(score=.69),tail(label='bus'),tail(label='truck'),tail(bottom=480),
                 tail(x=535),tail(width=270),tail(top=193),tail(top=341),tail(width=660),
                 ('car',.94,380,252,561,432)]
        for box in wrong:
            with self.subTest(box=box):
                self.assertFalse(chase_candidate(box,1000,500))
                for _ in range(12):
                    with self.assertRaises(ValueError):
                        self.step(box)
                self.assertFalse(self.follow.tail_locked)
        for _ in range(15):
            with self.assertRaises(ValueError):
                self.step(tail(),tail(x=503))
        self.assertFalse(self.follow.tail_locked)

    def test_drift_not_compared_just_to_previous_frame(self):
        for i in range(21):
            with self.assertRaises(ValueError):
                self.step(tail(width=290+4*i))
            self.assertFalse(self.follow.tail_locked)

    def test_upper_vehicle_kept_in_either_detection_order(self):
        self.calibrate()
        # A real lead above the player's roof must still influence the planner.
        far = ('car',.86,470,182,530,243)
        for pair in ((far,tail()),(tail(),far)):
            plan = self.step(*pair,kmh=48.,engaged=True)
            self.assertTrue(self.follow.tail_locked)
            self.assertEqual(plan.count,1)
            self.assertGreater(plan.cap,0.)
            self.assertLess(plan.cap,55./3.6)
            self.assertGreater(plan.brake,0.)
        close = ('car',.91,421,159,579,277)
        plan = self.step(tail(),close,kmh=48.,engaged=True)
        self.assertEqual((plan.cap,plan.brake,plan.count),(0.,1.,1))
        self.assertEqual(self.step(tail(),kmh=48.,engaged=True).cap,0.)

    def test_new_large_lead_cannot_replace_locked_tail(self):
        self.calibrate()
        for _ in range(14):
            plan = self.step(tail(width=410),kmh=40.,engaged=True)
            self.assertFalse(self.follow.tail_locked)
            self.assertEqual((plan.cap,plan.brake),(0.,1.))

    def test_disappearance_gap_invalid_sample_and_switch_require_fresh_evidence(self):
        for case in ('miss','gap','expired','malformed','conflict','switch'):
            with self.subTest(case=case):
                self.follow = Following(chase=True)
                self.calibrate()
                if case=='miss':
                    with self.assertRaises(ValueError):
                        self.step()
                elif case=='gap':
                    with self.assertRaises(ValueError):
                        self.step(tail(),dt=.25)
                elif case=='expired':
                    with self.assertRaises(ValueError):
                        self.follow.evaluate(image(self.at-1.,tail()),self.at,0.,'high')
                elif case=='malformed':
                    with self.assertRaises(ValueError):
                        self.step(tail(),tail(score=float('nan')))
                elif case=='conflict':
                    with self.assertRaises(ValueError):
                        self.step(tail(),tail(width=220),dt=0.)
                else:
                    self.follow.chase = False
                    self.follow.chase = True
                self.assertTrue(self.follow.chase)
                self.assertFalse(self.follow.tail_locked)
                with self.assertRaises(ValueError):
                    self.step(tail())

    def test_solo_mode_still_requires_view_choice_and_confirmation(self):
        import test_noa15
        rig = test_noa15.Noa()
        self.addCleanup(rig.doCleanups)
        rig.setUp()
        self.enterContext(patch.object(test_noa15,'Sample',partial(Sample,presented=True)))
        f = dict(boxes=(tail(x=480,bottom=540),),paint=False,speed=0.,gear=1)
        for _ in range(24):
            self.assertFalse(rig.step(**f)['offer'])
        self.assertFalse(rig.wheels)
        rig.s.request.put(('chase',rig.s.rev,True))
        for i in range(36):
            state = rig.step(**f)
            if state['offer']:
                break
        self.assertGreaterEqual(i,7)
        self.assertTrue(state['map_lock'] and state['offer'],state['msg'])
        self.assertFalse(state['marked'] or rig.wheels)
        self.assertTrue(rig.step(toggle=True,**f)['writing'])
        self.assertEqual(len(rig.wheels),1)
        self.assertTrue(rig.wheels[0].writes)


if __name__ == '__main__':
    unittest.main()
