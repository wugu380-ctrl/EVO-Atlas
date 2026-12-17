"""Synthetic directed roads. No game, local files, telemetry or devices."""
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'client'))
import city_noa
import navigation as nav
import pilot


def network():
    # The first crossing requires handover. The second is a tight 3 m radius
    # turn and the sole onward route. A long straight continues after it.
    def line(a, b):
        return np.linspace(a, b, int(np.linalg.norm(np.subtract(b, a)))+1)
    lanes = [line((0, 0, 0), (0, 0, 180)), line((0, 0, 220), (0, 0, 400)),
             line((3, 0, 403), (205, 0, 403))]
    theta = np.linspace(0, np.pi/2, 12)
    turn = np.c_[3-3*np.cos(theta), theta*0, 400+3*np.sin(theta)]
    crossing = line(lanes[0][-1], lanes[1][0])
    net = SimpleNamespace(paths=lanes, ids=[11, 12, 13], nroads=3,
                          ds=[np.arange(len(p), dtype=float) for p in lanes],
                          nav_adj={0: [(1., 1, crossing)], 1: [(0., 2, turn)]},
                          match=lambda pos, yaw: (0, int(pos[2])))
    return nav._Graph(net)


class NavigationOverview(unittest.TestCase):
    def setUp(self):
        mock = patch.object(nav, '_graph', return_value=network())
        mock.start()
        self.addCleanup(mock.stop)
        self.start = (0., 0., 15., 0.)
        self.frame = dict(zip(('x', 'y', 'z', 'yaw'), self.start))
        self.destination = (180., 403.)
        self.car = pilot.Profile('synthetic')
        self.short = nav.plan(*self.start, self.destination, self.car)

    def test_original_geometry_and_handovers_preserved(self):
        full = nav.plan(*self.start, self.destination)
        self.assertTrue(full.arrives)
        self.assertIsNone(full.overview)
        self.assertTrue(self.short.limited)
        self.assertFalse(self.short.arrives)
        view = self.short.overview
        self.assertGreater(view.length, self.short.length+150.)
        self.assertEqual(view.length, full.length)
        self.assertEqual(view.destination, self.destination)
        self.assertEqual(view.lanes, full.lanes)
        self.assertEqual(view.junctions, tuple(full.junctions))
        self.assertEqual(view.junction_spans, tuple(full.junction_spans))
        self.assertEqual(view.handover_zones, full.handover_zones)
        self.assertEqual(len(view.handover_zones), 2)
        self.assertEqual(len(self.short.handover_zones), 1)
        np.testing.assert_array_equal(view.xyz, full.xyz)
        np.testing.assert_array_equal(view.s, full.s)

    def test_overview_cannot_authorize_or_supply_a_plan(self):
        pose = self.short.locate(*self.start)
        view = self.short.overview
        self.assertNotIsInstance(view, pilot.Path)
        self.assertFalse(hasattr(view, 'plan'))
        self.assertFalse(hasattr(view, 'locate'))
        self.assertIsNone(city_noa.road_section(view, self.frame, self.car))
        for path in (self.short, view):
            self.assertTrue(city_noa.route_check(path, pose, 0.))
        for data in (view.xyz, view.s):
            self.assertFalse(data.flags.writeable)
            with self.assertRaises(ValueError):
                data.setflags(write=True)

    def test_section_limits_unchanged_and_overview_propagated(self):
        section = city_noa.road_section(self.short, self.frame, self.car)
        self.assertTrue(section.section_only)
        self.assertIs(section.overview, self.short.overview)
        self.assertTrue(section.arrives)
        self.assertFalse(section.limited)
        self.assertFalse(section.handover_zones)
        self.assertEqual(section.lanes, (0,))
        self.assertEqual(section.destination, (0., 168.))
        self.assertEqual(section.overview.destination, self.destination)
        self.assertEqual(city_noa.route_check(section, section.locate(*self.start), 0.), '')
        driver = pilot.Driver(section, self.car)
        self.assertIs(driver.path, section)
        self.assertEqual(driver.speed_at(section.length), 0.)
        self.assertLess(section.length, self.short.handover_zones[0][0])

    def test_too_close_to_crossing_still_rejected(self):
        self.assertIsNone(city_noa.road_section(self.short, dict(self.frame, z=152.), self.car))
        self.assertIsNone(city_noa.road_section(self.short, dict(self.frame, x=3.), self.car))


if __name__ == '__main__':
    unittest.main()
