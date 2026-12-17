"""End-to-end consent and confirmation tests using generated frames only."""
import json
import math
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import Mock, patch

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE/'client'))

import evorecords
import exchange
import lapdesk
import session
import solo
from pilot import Path as Route, Profile


class FakeWheel:
    def __init__(self):
        self.closed = 0
        self.writes = []

    def apply(self, steer, gas, brake, clutch, up, down):
        if self.closed:
            raise AssertionError('output after release')
        self.writes.append((steer, gas, brake, clutch, up, down))

    def close(self):
        self.closed += 1


def frame(i=0, ms=32000, lap=1):
    progress = (i%320)/320
    angle = math.tau*progress
    return dict(car='Simulated', track='Oval', layout='Long', session_name='Practice',
                session=0, game_version='test', status=2, live=True, active_cars=1,
                solo=True, traffic=False, opponents=[], online=False, ai=False,
                player_id=(111,222), slot=0, gear=2, rpm=3000, auto_gear=True,
                steer=0., gas=.1, brake=0., speed=70.4, yaw=angle,
                x=100*math.cos(angle), y=2., z=100*math.sin(angle),
                track_length=100*math.tau, progress=progress, tyres_out=0,
                pit=False, in_box=False, invalid=False, wrong_way=False,
                lap=lap+i//320, lap_ms=int(ms*progress), last_ms=ms if i==320 else 0)


class AssistantTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory(dir=BASE, prefix='test-assistant-')
        self.addCleanup(temp.cleanup)
        self.storage = Path(temp.name)
        pts = [(f['x'], f['y'], f['z']) for f in map(frame, range(320))]
        self.main = Route(pts, track='Oval', layout='Long', left=[6.]*320, right=[6.]*320)
        self.now = 100.
        self.packet = 0
        self.wheels = []
        self.forbidden = []

        # Permit only the generated reference line, nominal car and model clock.
        self.enterContext(patch.object(session, 'installed', return_value=(self.main, None)))
        self.profiles = self.enterContext(patch.object(session, 'profile', side_effect=self.profile))
        self.enterContext(patch.object(solo.starter, 'lookup',
                                       return_value=dict(ms=34567, optimized=False)))
        self.external = self.enterContext(patch.object(lapdesk, 'other_output', return_value=False))
        for module in (solo, lapdesk):
            clock = self.enterContext(patch.object(module, 'time'))
            clock.monotonic.side_effect = lambda: self.now
        for module, names in ((session, ('segments', 'save_car', 'Recorder')),
                              (session.runlog, ('row',)), (evorecords, ('best_time',)),
                              (exchange.Exchange, ('send',)),
                              (solo.evo_io, ('Reader', 'Wheel', 'game_foreground', 'key_down'))):
            for name in names:
                self.forbidden.append(self.enterContext(patch.object(
                    module, name, side_effect=AssertionError('forbidden call: '+name))))
        self.history = Mock(side_effect=AssertionError('player history'))
        self.forbidden.append(self.history)
        self.s = solo.Assistant(self.create, self.storage, settings=lambda: '?', history=self.history)
        self.addCleanup(self.s.nav_pool.shutdown, wait=True, cancel_futures=True)
        self.addCleanup(self.s.drop, 'test finished')
        self.vault = self.s.notebook.vault

    def tearDown(self):
        for forbidden in self.forbidden:
            forbidden.assert_not_called()
        self.assertIsNone(self.s.recording_log)
        for folder in ('sessions', 'roads', 'cars', 'receipts'):
            self.assertFalse((self.storage/folder).exists(), folder)

    def profile(self, name, *, measured, data):
        self.assertIs(measured, False)
        self.assertEqual(data, self.storage)
        return Profile(name)

    def create(self):
        wheel = FakeWheel()
        self.wheels.append(wheel)
        return wheel

    def tick(self, i=0, *, lap=1, ms=32000, toggle=False, echo=False, fg=True, dt=.1, **changes):
        self.now += dt
        self.packet += 1
        f = frame(i, ms, lap)
        f.update(packet=self.packet, gpacket=self.packet)
        if echo:
            f.update(zip(('steer','gas','brake'),self.wheels[-1].writes[-1][:3]))
        f.update(changes)
        self.s.step(f, self.now, fg=fg, toggle=toggle)
        return self.s.state

    def consent(self, value):
        self.s.notebook.enable(value)
        state = self.tick()
        self.assertEqual(self.s.learning, value)
        self.assertFalse(state['writing'])
        self.assertIsNone(state['offer'])

    def drive(self, ms=32000):
        for i in range(-1,321):
            s = self.tick(i, ms=ms)
            self.assertTrue(s['connected'], s['msg'])
            self.assertFalse(s['writing'])
        return s

    def activate(self):
        first = self.tick()
        self.assertIsNotNone(first['offer'], first['msg'])
        self.s.confirm(first['offer'])
        start = self.tick()
        self.assertTrue(start['writing'], start['msg'])
        self.assertFalse(start['active'])
        ready = self.tick(echo=True)
        self.assertTrue(ready['active'], ready['msg'])
        return self.wheels[-1]

    def assert_private(self):
        self.assertIsNone(self.vault.latest)
        self.assertIsNone(self.vault.fastest)
        self.assertIsNone(self.s.best)
        self.assertFalse(list(self.storage.rglob('*.lap')))
        self.assertFalse((self.storage/'best').exists())

    def forbid_learning(self):
        for obj, methods in ((self.s.book, ('feed', 'best')), (self.s.notebook, ('step',)),
                             (self.vault, ('add', 'choose')), (session.Calibrator, ('update',))):
            for method in methods:
                self.forbidden.append(self.enterContext(patch.object(
                    obj, method, side_effect=AssertionError('learning is disabled'))))

    def test_default_no_personal_io_or_calibration_even_when_assisting(self):
        self.assertFalse(self.s.learning)
        self.forbid_learning()
        with patch.object(Path, 'open', side_effect=AssertionError('unexpected file I/O')) as opened:
            state = self.drive()
            self.assertIsNone(state['record'])
            self.assertEqual(state['pb'], 34567)
            self.assertIs(state['path'], self.main)
            self.tick(online=True)
            w = self.activate()
            self.tick(toggle=True)
            self.s.save()
            opened.assert_not_called()
        self.assertEqual(w.closed, 1)
        self.assertGreaterEqual(self.profiles.call_count, 2)
        self.assert_private()
        self.assertEqual(list(self.storage.iterdir()), [])

    def test_new_manual_line_and_anonymous_64_segment_preview(self):
        self.consent(True)
        state = self.drive()
        self.assertEqual(state['record'], 32000)
        self.assertEqual(state['pb'], 34567)
        self.assertEqual(state['path'].personal_ms, 32000)
        self.assertIs(state['path'], self.s.best[0])
        self.assertEqual(len(list(self.storage.rglob('*.lap'))), 1)
        data = json.loads(exchange.wire(self.vault.latest))
        self.assertEqual(data, dict(schema=1, group=self.vault.group, ms=32000,
                                    source='manual', v=[70]*64, throttle=[10]*64, brake=[0]*64))
        self.assertEqual(data, self.vault.fastest)
        self.assertEqual(json.loads(self.vault.file(data['group']).read_bytes()), data)
        self.assertFalse(self.wheels)
        self.tick(online=True)
        self.assertEqual(self.tick()['path'].personal_ms, 32000)

    def test_withdrawal_keeps_existing_files_but_stops_all_personal_access(self):
        self.consent(True)
        self.assertEqual(self.drive()['record'], 32000)
        saved = {f:f.read_bytes() for f in self.storage.rglob('*') if f.is_file() and
                 f.name != 'learning.json'}
        self.assertEqual(len(saved), 2)
        self.consent(False)
        self.forbid_learning()
        with patch.object(Path, 'open', side_effect=AssertionError('no lap I/O')) as opened:
            state = self.drive(ms=31000)
            self.assertIsNone(state['record'])
            self.assertIs(state['path'], self.main)
            self.assertIsNone(self.vault.latest)
            self.assertIsNone(self.vault.fastest)
            self.assertIsNone(self.vault.group)
            self.assertIsNone(self.s.best)
            self.s.save()
            opened.assert_not_called()
        self.assertEqual(saved, {f:f.read_bytes() for f in self.storage.rglob('*')
                                if f.is_file() and f.name != 'learning.json'})

    def test_consent_midlap_requires_two_new_crossings(self):
        for i in range(-1,115):
            self.tick(i)
        self.consent(True)
        for i in range(115,321):
            self.tick(i)
        self.assert_private()
        for i in range(1,321):
            self.tick(i, lap=2, ms=31000)
        self.assertEqual(self.vault.latest['ms'], 31000)
        self.assertEqual(self.s.state['record'], 31000)

    def test_assisted_and_partially_assisted_laps_never_enter_vault(self):
        self.consent(True)
        w = self.activate()
        for lap in (1,2):
            for i in range(1,321):
                state = self.tick(i, lap=lap, echo=True)
                self.assertTrue(state['active'], state['msg'])
        self.assertEqual(state['completed'], 1)
        self.assert_private()
        self.tick(1, lap=3, toggle=True)
        self.assertEqual(w.closed, 1)
        for i in range(2,321):
            self.tick(i, lap=3)
        self.assert_private()
        self.tick(1, lap=4)
        self.assertTrue(self.tick(2, lap=4, toggle=True)['writing'])
        self.tick(3, lap=4, toggle=True)
        for i in range(4,321):
            self.tick(i, lap=4, ms=31000)
        self.assert_private()

    def test_changing_consent_cancels_pending_or_active_takeover(self):
        token = self.tick()['offer']
        self.s.confirm(token)
        self.assertTrue(self.tick(fg=False)['pending'])
        self.consent(True)
        self.assertIsNone(self.s.pending)
        self.s.confirm(token)
        self.assertFalse(self.tick()['writing'])
        self.assertFalse(self.wheels)
        wheel = self.activate()
        count = len(wheel.writes)
        self.consent(False)
        self.assertEqual(wheel.closed, 1)
        self.assertEqual(len(wheel.writes), count)
        self.assertFalse(self.tick()['writing'])
        self.assert_private()

    def test_later_faster_assisted_lap_does_not_overwrite_manual_best(self):
        self.consent(True)
        self.drive()
        line, = self.storage.rglob('*.lap')
        summary = self.vault.file(self.vault.group)
        original = line.read_bytes(), summary.read_bytes()
        self.tick(online=True)
        self.activate()
        for i in range(1,321):
            state = self.tick(i, ms=31000, echo=True)
            self.assertTrue(state['active'], state['msg'])
        self.tick(lap=2, toggle=True)
        self.assertEqual(self.vault.fastest['ms'], 32000)
        self.assertEqual(self.s.state['record'], 32000)
        self.assertEqual(original, (line.read_bytes(), summary.read_bytes()))
        self.assertEqual(list(self.storage.rglob('*.lap')), [line])

    def test_other_output_invalid_or_disconnected_frame_invalidates_whole_lap(self):
        self.consent(True)
        self.s.live_clock = True
        for bad in ({'invalid':True}, {'live':False}, {'ai':True}, {'online':True},
                    {'session_name':'Race'}, {'active_cars':2}, {'external':True}):
            with self.subTest(frame=bad):
                self.tick(online=True)
                for i in range(-1,321):
                    self.external.return_value = (i==160 and 'external' in bad)
                    self.tick(i, **(bad if i==160 and 'external' not in bad else {}))
                self.assert_private()
        self.assertTrue(self.external.called)

    def test_no_takeover_from_unapproved_stale_online_or_race_offer(self):
        initial = self.tick(toggle=True)
        self.assertIsNotNone(initial['offer'])
        self.assertFalse(initial['writing'])
        self.s.confirm(initial['offer'])
        self.assertTrue(self.tick(fg=False)['pending'])
        self.assertFalse(self.tick(dt=10.5)['writing'])
        for changes in (dict(session_name='Race'), dict(online=True),
                        dict(online=True, session_name='Free Roam', track='Eifel', layout='Freeroam'),
                        dict(solo=False, active_cars=2, traffic=True, opponents=[{}])):
            offer = self.tick()['offer']
            self.s.confirm(offer)
            denied = self.tick(toggle=True, **changes)
            self.assertFalse(denied['connected'])
            self.assertIsNone(denied['offer'])
            self.s.confirm(offer)
            self.assertFalse(self.tick()['writing'])
        self.assertFalse(self.wheels)
        w = self.activate()
        before = len(w.writes)
        self.assertFalse(self.tick(online=True)['writing'])
        self.assertEqual(len(w.writes), before)
        self.assertEqual(w.closed, 1)
        self.assertFalse(self.tick()['writing'])


if __name__ == '__main__':
    unittest.main()
