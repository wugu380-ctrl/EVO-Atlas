"""Pure scripted EVO snapshots. This test never imports a game or device adapter."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0,str(Path(__file__).resolve().parents[1]/'client'))
from brake_hold import BrakeHold


def frame(**kw):
    f=dict(track='Eifel',layout='Freeroam',session_name='Free Roam',car='Synthetic',
           player_id=(1,2),session=3,slot=0,status=2,packet=5,active_cars=1,live=True,
           online=False,ai=False,solo=True,traffic=False,gear=2,speed=42.,x=10.,y=1.,
           z=22.,yaw=1.2,steer=.08,gas=.08,brake=0.)
    f.update(kw)
    return f


class AutomaticStop(unittest.TestCase):
    def setUp(self):
        self.hold=BrakeHold()

    def start(self,**kw):
        f=frame(**kw)
        self.assertTrue(self.hold.begin(f,10.,True,True,False))
        self.assertTrue(self.hold.active)
        return f

    def test_no_previous_confirmed_echo_no_output(self):
        for ok,fg,manual in ((False,True,False),(True,False,False),(True,True,True),
                             (None,True,False),(True,None,False),(True,True,None)):
            self.assertFalse(self.hold.begin(frame(),10.,ok,fg,manual))
            self.assertIsNone(self.hold.step(frame(),10.,True,False))

    def test_reject_bad_modes_stale_physics_and_incomplete_telemetry(self):
        for changes in (dict(online=True),dict(ai=True),dict(live=False),dict(status=3),
                        dict(session_name='Practice'),dict(track='Other'),dict(layout='Track'),
                        dict(active_cars=2),dict(solo=False),dict(gear=-1),dict(pit=True),
                        dict(control_lock_time=.4),dict(age=.21),dict(age=float('nan')),
                        dict(speed=float('nan')),dict(slot=None),dict(player_id=None),
                        dict(packet=None),dict(steer=float('nan')),dict(yaw=None),
                        dict(gas=-1.),dict(brake=1.1),dict(panic=True),dict(f10=True)):
            with self.subTest(changes=changes):
                self.assertFalse(self.hold.begin(frame(**changes),10.,True,True,False))
                self.assertFalse(self.hold.active)

    def test_first_frame_ramp_and_no_throttle_steer_or_rearm(self):
        f=self.start()
        original=f.copy()
        first=self.hold.step(f,10.,True,False)
        self.assertEqual(f,original)
        self.assertEqual((first[0],first[1],first[3]),(0.,0.,1.))
        self.assertGreater(first[2],0.)
        previous=first[2]
        for i in range(1,37):
            cmd=self.hold.step(frame(packet=5+i,speed=42.-i),10.+.05*i,True,False)
            self.assertEqual((cmd[0],cmd[1],cmd[3]),(0.,0.,1.))
            self.assertLessEqual(abs(cmd[2]-previous),.85*.05+1e-8)
            self.assertTrue(0.<cmd[2]<=1.)
            previous=cmd[2]
        self.assertGreater(previous,first[2])
        self.assertFalse(self.hold.begin(f,12.,True,True,False))
        self.assertFalse(self.hold.active)

    def test_existing_strong_braking_not_dropped_on_first_command(self):
        f=self.start(brake=.95)
        self.assertEqual(self.hold.step(f,10.,True,False),(0.,0.,.95,1.))

    def test_ai_traffic_in_single_player_and_missing_age(self):
        f=self.start(solo=False,traffic=True,active_cars=2,opponents=[dict(id=7)])
        self.assertNotIn('age',f)
        self.assertIsNotNone(self.hold.step(dict(f,packet=6),10.05,True,False))
        self.assertIsNone(self.hold.step(dict(f,packet=7,opponents=[]),10.1,True,False))

    def test_foreground_loss_manual_cancel_and_physics_interrupt_immediately(self):
        for fg,manual,f,now in ((False,False,frame(),10.),(True,True,frame(),10.),
                                (True,False,None,10.01),(True,False,frame(packet=4),10.01),
                                (True,False,frame(packet=6),10.21),(True,False,frame(),9.99),
                                (True,False,frame(),float('nan'))):
            self.start()
            self.assertIsNone(self.hold.step(f,now,fg,manual))
            self.assertFalse(self.hold.active)
            self.assertIsNone(self.hold.step(frame(packet=7),10.25,True,False))

    def test_mode_identity_switch_teleport_and_f10_abort_even_on_repeat(self):
        for changed in (dict(car='Other'),dict(session=4),dict(slot=2),dict(player_id=(4,5)),
                        dict(online=True),dict(live=False),dict(age=.3),dict(f10=True),
                        dict(panic=True),dict(z=200.,packet=6)):
            self.start()
            self.assertIsNone(self.hold.step(frame(**changed),10.04,True,False))
            self.assertFalse(self.hold.active)

    def test_repeated_poll_cannot_extend_freshness_or_advance_braking(self):
        f=self.start()
        first=self.hold.step(f,10.,True,False)
        for t in (10.02,10.05,10.09,10.1):
            self.assertEqual(self.hold.step(f,t,True,False),first)
        self.assertIsNone(self.hold.step(f,10.101,True,False))
        self.assertFalse(self.hold.active)

    def test_stationary_hill_hold_and_release(self):
        f=self.start(speed=0.)
        self.assertGreaterEqual(self.hold.step(f,10.,True,False)[2],.4)
        for i in range(1,15):
            cmd=self.hold.step(frame(packet=5+i,speed=(-1)**i*.08),10.+.1*i,True,False)
            self.assertGreaterEqual(cmd[2],.4)
        self.assertIsNone(self.hold.step(frame(packet=20,speed=0.),11.5,True,False))
        self.assertFalse(self.hold.active)

    def test_roll_resets_stop_timer_but_not_global_timeout(self):
        self.start(speed=.2)
        for i in range(1,80):
            cmd=self.hold.step(frame(packet=5+i,speed=.2 if i%5 else 2.),10.+.1*i,True,False)
            self.assertIsNotNone(cmd)
        self.assertIsNone(self.hold.step(frame(packet=90),18.,True,False))
        self.assertFalse(self.hold.active)

    def test_reset_never_resumes_without_new_begin(self):
        self.start()
        self.hold.reset()
        self.assertFalse(self.hold.active)
        self.assertIsNone(self.hold.step(frame(),10.,True,False))


if __name__=='__main__':
    unittest.main()
