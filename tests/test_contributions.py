"""Generated Practice data only. No device, saved results, maps or network."""
import json
from importlib.util import find_spec
import math
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'client'))
from contributions import Sampler, group_id


def synthetic(ms=32000):
    for i in range(-1, 321):
        p = (i%320)/320
        a = math.tau*p
        yield dict(game_version='demo', car='Example', track='Circuit', layout='Full',
                   session=0, session_name='Practice', solo=True, live=True, status=2,
                   source='evo', online=False, ai=False, traffic=False, active_cars=1,
                   player_id=(555, 777), packet=i+10, gpacket=i+100, track_length=100*math.tau,
                   x=100*math.cos(a), y=2., z=100*math.sin(a), progress=p,
                   gear=2, tyres_out=0, wrong_way=False, pit=False, invalid=False,
                   gas=int(p*64)/100, brake=(63-int(p*64))/100, speed=70.4,
                   lap=i//320+1, lap_ms=int(ms*p), last_ms=ms if i==320 else 0)


def play(rows, main=None, assist=None, cut=None):
    s = Sampler()
    results = []
    for i, f in enumerate(rows):
        if i == cut:
            s.reset()
        result = s.feed(f, main, i==assist)
        if result:
            results.append(result)
    return results


class Contributions(unittest.TestCase):
    def test_schema_privacy_and_portability(self):
        rows = list(synthetic())
        with patch('builtins.open', side_effect=AssertionError('unexpected I/O')):
            result, = play(rows)
        self.assertEqual(json.loads(json.dumps(result)), result)
        self.assertRegex(result['group'], r'^[0-9a-f]{64}$')
        self.assertEqual(result, dict(schema=1, group=group_id(rows[0]), ms=32000,
                                      v=[70]*64, throttle=list(range(64)),
                                      brake=list(reversed(range(64))), source='manual'))
        other, = play([dict(r, player_id=(321, 900), slot=7) for r in rows])
        self.assertEqual(other, result)

    def test_groups(self):
        f = next(synthetic())
        for k, v in dict(game_version='other', car='new', track='different',
                         layout='Club', rain=True, wiper=1).items():
            self.assertNotEqual(group_id(f), group_id(dict(f, **{k:v})))
        for s in ['Practice', 'Free Practice', 'Time Attack', 'Hotlap']:
            self.assertEqual(len(play([dict(f, session_name=s) for f in synthetic()])), 1)

    def test_disqualifying_frame(self):
        for k,v in dict(online=True, solo=False, ai=True, traffic=True, active_cars=2,
                        replay=True, status=1, source='sim', live=False, session_name='Race',
                        player_id=(88, 11), session=2, game_version='new', wiper=1,
                        packet=0, gpacket=0, pit=True, invalid=True, tyres_out=3, gear=-1,
                        wrong_way=True, assisted=True, control_lock_time=.8, age=.6,
                        brake=-2, gas=1.4, speed=math.nan, x=300., y=math.nan, progress=.06,
                        lap_ms=0, track_length=400).items():
            with self.subTest(field=k):
                rows = list(synthetic())
                rows[130][k] = v
                self.assertFalse(play(rows))
        self.assertFalse(play(synthetic(), assist=90))
        self.assertFalse(play(synthetic(), cut=80))

    def test_gaps_and_impossible_speed_or_length(self):
        rows = list(synthetic())
        self.assertFalse(play(rows[1:]))
        self.assertFalse(play(rows[:-1]))
        self.assertFalse(play(rows[:21]+rows[26:]))
        for changes in [dict(track_length=None),dict(track_length=880.),dict(speed=10),
                        dict(lap_ms=0),dict(last_ms=32000),dict(gear=0)]:
            self.assertFalse(play([dict(f, **changes) for f in rows]))
        times = [0.]*100 + [2.]*(len(rows)-100)
        with patch('contributions.time.monotonic', side_effect=times):
            self.assertFalse(play(rows))

    def test_delayed_early_and_repeated_packets(self):
        rows = list(synthetic())
        end = rows[-1]
        later = dict(end, packet=331, gpacket=421)
        self.assertEqual(len(play(rows[:-1]+[dict(end, lap=1,last_ms=0),later,later])), 1)
        rows[-2].update(lap=2, last_ms=32000, lap_ms=0)
        self.assertEqual(len(play(rows)), 1)
        second = list(synthetic(33000))[2:]
        for f in second:
            f.update(packet=f['packet']+320, gpacket=f['gpacket']+320,
                     lap=f['lap']+1,last_ms=f['last_ms'] or 32000)
        self.assertEqual([r['ms'] for r in play(rows+second)], [32000,33000])

    def test_late_reset_of_previous_timer_and_stale_result(self):
        rows = list(synthetic())
        rows[1]['lap_ms'] = 38000
        self.assertEqual(len(play(rows)), 1)
        for frame in rows[2:]:
            frame['last_ms'] = 32000
        self.assertFalse(play(rows))

    @unittest.skipUnless(find_spec('numpy') and find_spec('scipy'), 'optional mapped client')
    def test_optional_reference_geometry(self):
        from pilot import Path as Route
        rows = list(synthetic())
        route = Route([(f['x'],f['y'],f['z']) for f in rows[1:-1]], track='Circuit', layout='Full')
        self.assertEqual(play(rows, route), play(rows))
        self.assertFalse(play([dict(f, y=9.) for f in rows], route))
        self.assertFalse(play([dict(f, z=-f['z']) for f in rows], route))


if __name__=='__main__':
    unittest.main()
