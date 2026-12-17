"""Offline regression for the solo reader, actual RoadLock, Echo and BrakeHold.

Run with python -B tests/test_hold_integration.py -v.
All positions, presentation timestamps, consent and wheel feedback are synthetic.
"""
from functools import partial
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parent))
import test_noa15 as fixture


class HoldIntegration(unittest.TestCase):
    def setUp(self):
        for name in ('Wheel','game_foreground','key_down'):
            self.enterContext(patch.object(fixture.solo.evo_io,name,
                                           side_effect=AssertionError('unexpected hardware call')))
        self.rig=fixture.Noa()
        self.addCleanup(self.rig.doCleanups)
        self.rig.setUp()
        self.wheel=self.rig.active()
        self.assertEqual(len(self.rig.wheels),1)
        self.assertFalse(self.rig.s.echo.ok)
        self.z=35.

    def echo(self,*,presented=True,speed=25.,dt=.1,**changes):
        # Apply the previous in-memory command to the next physical sample.
        self.z+=speed/3.6*dt
        data=dict(zip(('steer','gas','brake'),self.wheel.writes[-1][:3]))
        data.update(speed=speed,z=self.z,paint=False,dt=dt)
        data.update(changes)
        with patch.object(fixture,'Sample',partial(fixture.Sample,presented=presented)):
            return self.rig.step(**data)

    def verified(self):
        # Let the last visible stripe age out while presented frames keep arriving.
        for _ in range(15):
            state=self.echo()
            self.assertTrue(state['writing'],state['msg'])
        self.assertTrue(self.rig.s.echo.ok and state['active'])
        self.assertTrue(state['map_lock'])
        self.assertFalse(state['marked'] or state['stopping'])
        self.assertGreater(self.wheel.writes[-1][1],0.)

    def interrupt_map(self):
        self.verified()
        state=self.echo(presented=False)
        self.assertFalse(state['map_lock'] or state['marked'])
        self.assertTrue(state['writing'] and state['stopping'],state['msg'])
        self.assertIs(self.rig.s.wheel,self.wheel)
        self.assertFalse(state['pending'] or state['offer'])
        self.check_brake()

    def check_brake(self):
        steer,gas,brake,clutch,up,down=self.wheel.writes[-1]
        self.assertEqual((steer,gas,clutch,up,down),(0.,0.,1.,False,False))
        self.assertTrue(0.<brake<=1.)
        self.assertEqual(len(self.rig.wheels),1)

    def released(self,state,before):
        self.assertFalse(state['writing'] or state['stopping'] or state['active'],state['msg'])
        self.assertEqual(len(self.wheel.writes),before)
        self.assertEqual(self.wheel.closed,1)
        self.assertIsNone(self.rig.s.wheel)
        self.assertFalse(self.rig.s.stopping.active)

    def test_map_loss_brakes_until_stop_and_never_auto_resumes(self):
        self.interrupt_map()
        speed=25.
        stopped_at=None
        # Returning both map frames and stripes cannot automatically resume steering.
        for _ in range(75):
            previous=self.wheel.writes[-1][2]
            speed=max(0.,speed-previous*6.5*.1*3.6)
            before=len(self.wheel.writes)
            state=self.echo(speed=speed,paint=True)
            if speed<=.5 and stopped_at is None:
                stopped_at=self.rig.now
            if not state['writing']:
                self.released(state,before)
                break
            self.assertTrue(state['stopping'])
            self.assertFalse(state['offer'])
            self.check_brake()
            self.assertLessEqual(abs(self.wheel.writes[-1][2]-previous),.086)
        else:
            self.fail('hold did not expire')
        self.assertEqual(speed,0.)
        self.assertIsNotNone(stopped_at)
        self.assertGreaterEqual(self.rig.now-stopped_at,1.49)
        for _ in range(18):
            self.assertFalse(self.rig.step(z=self.z,speed=0.)['writing'])
        self.assertEqual(len(self.rig.wheels),1)

    def test_no_hold_before_first_real_echo(self):
        before=len(self.wheel.writes)
        self.rig.lane+=1
        self.released(self.rig.step(),before)

    def test_manual_takeover_on_loss_frame_preempts_brake(self):
        self.verified()
        before=len(self.wheel.writes)
        self.released(self.echo(presented=False,steer=.92),before)

    def test_f10_on_next_poll(self):
        self.interrupt_map()
        before=len(self.wheel.writes)
        # The reader passes F10 to Assistant.step as panic, not as telemetry.
        f=dict(self.rig.s.last_f,packet=self.rig.packet+1,gpacket=self.rig.packet+1)
        self.rig.s.step(f,self.rig.now+.05,fg=True,panic=True)
        self.released(self.rig.s.state,before)

    def test_release_event_before_next_command(self):
        self.interrupt_map()
        before=len(self.wheel.writes)
        self.rig.s.release.set()
        self.released(self.echo(),before)

    def test_manual_signal(self):
        self.interrupt_map()
        before=len(self.wheel.writes)
        self.released(self.echo(manual=True),before)

    def test_manual_pedal_differs_from_recent_outputs(self):
        self.interrupt_map()
        before=len(self.wheel.writes)
        self.released(self.echo(brake=.94),before)

    def test_foreground_loss(self):
        self.interrupt_map()
        before=len(self.wheel.writes)
        self.released(self.echo(fg=False),before)

    def test_repeated_physics_times_out(self):
        self.interrupt_map()
        self.assertTrue(self.echo(inc=False,dt=.06)['stopping'])
        before=len(self.wheel.writes)
        self.released(self.echo(inc=False,dt=.06),before)

    def test_session_identity_changes(self):
        self.interrupt_map()
        before=len(self.wheel.writes)
        self.released(self.echo(car='another'),before)

    def test_pause_or_disconnection(self):
        self.interrupt_map()
        before=len(self.wheel.writes)
        self.released(self.echo(live=False,status=3),before)

    def test_online_transition(self):
        self.interrupt_map()
        before=len(self.wheel.writes)
        self.released(self.echo(online=True),before)


if __name__=='__main__':
    unittest.main()
