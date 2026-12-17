"""No live process required. All log records, process IDs and times are simulated."""
from datetime import datetime
from pathlib import Path
import sys
import tempfile
import unittest

BASE = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(BASE/'client'))
from poi_events import Event, LogFollower


class LogTest(unittest.TestCase):
    DEVICE = 'ABCDEF01-2345-6789-ABCD-0123456789AB'
    OTHER = 'ABCDEF01-2345-6789-ABCD-0123456789AC'

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(dir=BASE, prefix='test-poi-')
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.start = datetime(2026, 1, 12, 11, 59, 58, 610000).timestamp()
        self.proc = 101, self.start
        self.now = self.start+120.
        self.log = self.path(self.start)
        self.follow = LogFollower(self.folder, probe=lambda:self.proc, clock=lambda:self.now)
        self.append(.2, 'Build release', 'others')

    def path(self, stamp):
        return self.folder/datetime.fromtimestamp(stamp).strftime('log-%y%m%d-%H%M%S.txt')

    def stamp(self, delay):
        return datetime.fromtimestamp(self.start+delay).isoformat(' ', timespec='milliseconds')

    def append(self, delay, text, source='gameface'):
        with self.log.open('ab') as stream:
            stream.write(f'[{self.stamp(delay)}] [{source}] [info] {text} \r\n'.encode())

    def enter(self, t=2.):
        self.append(t, 'Starting singleplayer freeroam session')
        self.append(t+.04, 'loading season Free Roam', 'gameplay')

    def restart(self, delay, guid=DEVICE, *, source='input', name='vJoy Device'):
        self.append(delay, f'REQUEST FF RESTART: {name} ({{{guid}}})', source)

    def test_ffb_distinct_times_for_same_device_and_expiry(self):
        for t in (108., 108., 115.):
            self.restart(t)
        self.restart(116., self.OTHER)
        self.assertFalse(self.follow.ffb_retry())
        self.restart(119., self.DEVICE.lower())
        self.assertTrue(self.follow.ffb_retry())
        self.now += .1
        self.assertFalse(self.follow.ffb_retry())
        self.now += 12
        self.assertFalse(self.follow.ffb_retry())

    def test_ffb_no_cross_channel_bad_device_incomplete_or_future_rows(self):
        for t in (116., 117., 118.):
            self.restart(t, source='chat')
            self.restart(t, name='Wheel')
            self.restart(t, guid='abc')
            self.restart(t + 10)
            self.append(t, 'DAMPER CREATION FAILED (0xc0110004): vJoy Device', 'input')
            self.append(t, 'REQUEST FF RESTART: vJoy Device ({' + self.DEVICE + '}) extra', 'input')
        self.restart(118.)
        self.restart(119.)
        line = f'[{self.stamp(120.)}] [input] [info] REQUEST FF RESTART: vJoy Device ({{{self.DEVICE}}})'
        with self.log.open('ab') as stream:
            stream.write(line.encode())
        self.assertFalse(self.follow.ffb_retry())
        with self.log.open('ab') as stream:
            stream.write(b'\r\n')
        self.assertTrue(self.follow.ffb_retry())

    def test_ffb_no_prior_launch_or_cross_scene_retries(self):
        for t in (110., 111., 112.):
            self.restart(t)
        self.assertTrue(self.follow.ffb_retry())
        self.proc = None
        self.assertFalse(self.follow.ffb_retry())
        self.proc = 123, self.start+.3  # same log filename, but earlier header
        self.assertFalse(self.follow.ffb_retry())
        self.proc = 101, self.start
        self.append(113., 'request made GameModeRequestExit')
        self.enter(114.)
        self.restart(115.)
        self.restart(116.)
        self.assertFalse(self.follow.ffb_retry())
        self.restart(117.)
        self.assertTrue(self.follow.ffb_retry())
        self.append(118., 'END_SESSION Free Roam', 'gameplay')
        self.assertFalse(self.follow.ffb_retry())

    def test_ffb_independent_of_navigation_and_manual_cutoff(self):
        self.enter()
        self.append(5., 'Navigate to poi 1 Park')
        self.assertEqual(self.follow.poll().poi_id, '1')
        self.append(110., 'Navigate to poi 2 Town')
        for t in (115., 116., 117.):
            self.restart(t)
        before = vars(self.follow).copy()
        self.assertTrue(self.follow.ffb_retry())
        self.assertEqual(before, vars(self.follow))
        self.assertEqual(self.follow.poll().poi_id, '2')
        self.follow.reset()
        self.assertTrue(self.follow.ffb_retry())
        self.assertIsNone(self.follow.poll())

    def test_ffb_bounded_tail_and_process_changed_while_reading(self):
        for t in (110., 111., 112.):
            self.restart(t)
        with self.log.open('ab') as stream:
            stream.write(b'x' * (256 * 1024) + b'\n')
        self.assertFalse(self.follow.ffb_retry())
        for t in (117., 118., 119.):
            self.restart(t)
        self.assertTrue(self.follow.ffb_retry())
        processes = iter((self.proc, None))
        self.follow.probe = lambda:next(processes)
        self.assertFalse(self.follow.ffb_retry())

    def test_start_replays_only_latest_valid_point_then_deltas(self):
        self.enter()
        self.append(3., 'Navigate to poi 1 Test')
        self.append(5., 'Navigate to poi 18446744073709551615 Café "Brücke"')
        self.append(6., 'Reassigned SelectedPoi')
        self.assertEqual(self.follow.poll(), Event('select', '18446744073709551615',
                                                  'Café "Brücke"', self.stamp(5.)))
        self.assertIsNone(self.follow.poll())
        self.append(7., 'Navigate to poi 509 Garage')
        self.assertEqual(self.follow.poll().poi_id, '509')
        self.assertIsNone(self.follow.poll())
        self.append(8., 'Clearing navigation sections')
        self.assertEqual(self.follow.poll(), Event('clear', stamp=self.stamp(8.)))
        self.assertIsNone(self.follow.poll())

    def test_ignore_prior_launch_even_if_recently_modified(self):
        self.enter()
        self.append(5., 'Navigate to poi 91 Garage')
        self.proc = 109, self.start+60
        self.assertIsNone(self.follow.poll())
        self.proc = None
        self.assertIsNone(self.follow.poll())
        self.proc = 999, self.start+.5
        self.assertIsNone(self.follow.poll())  # same second, header precedes launch
        self.proc = 107, self.start
        self.assertEqual(self.follow.poll().poi_id, '91')
        self.proc = None
        self.assertEqual(self.follow.poll().kind, 'clear')
        self.assertIsNone(self.follow.poll())

    def test_game_exits_session_changes_cancel_old_and_suppress_menu(self):
        self.append(1., 'Navigate to poi 100 InMenu')
        self.assertIsNone(self.follow.poll())
        self.enter()
        self.append(4., 'Navigate to poi 1 A')
        self.append(6., 'request made GameModeRequestExit')
        self.append(7., 'Navigate to poi 2 InMenu')
        self.assertIsNone(self.follow.poll())
        self.enter(8.)
        self.append(10., 'Navigate to poi 3 B')
        self.assertEqual(self.follow.poll().poi_id, '3')
        self.enter(11.)
        self.assertEqual(self.follow.poll().kind, 'clear')
        self.append(13., 'Navigate to poi 4 C')
        self.assertEqual(self.follow.poll().poi_id, '4')
        self.append(15., 'loading season Practice', 'gameplay')
        self.append(16., 'Navigate to poi 5 Invalid')
        self.assertEqual(self.follow.poll().kind, 'clear')

    def test_malformed_forged_future_and_out_of_order_messages(self):
        self.enter()
        self.append(5., 'Navigate to poi 1 InvalidChannel', 'chat')
        self.append(6., 'User: Navigate to poi 2 Text')
        self.append(7., 'Navigate to poi 18446744073709551616 BadID')
        self.append(8., 'Navigate to poi 3 Bad\tName')
        self.append(130., 'Navigate to poi 4 Future')
        self.append(5., 'Navigate to poi 5 Old')
        self.assertIsNone(self.follow.poll())
        self.append(10., 'Navigate to poi 6 Valid')
        self.assertEqual(self.follow.poll().poi_id, '6')
        self.append(11., 'Navigate to poi 0')
        self.assertEqual(self.follow.poll().kind, 'clear')

    def test_partial_non_ascii_line_and_duplicate_poll(self):
        self.enter()
        prefix = f'[{self.stamp(4.)}] [gameface] [info] Navigate to poi 2 Caf'.encode()
        with self.log.open('ab') as stream:
            stream.write(prefix+b'\xc3')
        self.assertIsNone(self.follow.poll())
        self.assertIsNone(self.follow.poll())
        with self.log.open('ab') as stream:
            stream.write(b'\xa9\r\n')
        self.assertEqual(self.follow.poll().name, 'Café')
        self.log.write_bytes(b'')
        self.assertEqual(self.follow.poll().kind, 'clear')
        self.assertIsNone(self.follow.poll())

    def test_manual_reset_suppresses_delayed_old_entries(self):
        self.enter()
        self.append(8., 'Navigate to poi 25 Old')
        self.assertEqual(self.follow.poll().poi_id, '25')
        self.follow.reset()
        self.append(60., 'Navigate to poi 26 Buffered')
        self.assertIsNone(self.follow.poll())
        self.now += 3
        self.append(121., 'Navigate to poi 27 New')
        self.assertEqual(self.follow.poll().poi_id, '27')

    def test_rollover_into_next_launch_second(self):
        target = self.path(self.start+1)
        self.log.unlink()
        self.log = target
        self.append(.7, 'Build release', 'others')
        self.enter()
        self.append(15., 'Navigate to poi 5 New')
        self.assertEqual(self.follow.poll().poi_id, '5')
        self.append(17., 'request made GameModeRequestRestartSession')
        self.assertEqual(self.follow.poll().kind, 'clear')
        self.append(18., 'Navigate to poi 6 Stale')
        self.assertIsNone(self.follow.poll())


if __name__ == '__main__':
    unittest.main()
