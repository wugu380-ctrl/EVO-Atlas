"""Check the synthetic demo and the deliberately restricted source release."""
from pathlib import Path
import sys
import unittest
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "client"))
import copilot
import fleet


class SourceRelease(unittest.TestCase):
    def test_demo_runs_one_lap_without_display_or_device(self):
        with patch.object(copilot, "Assistant", side_effect=AssertionError("No devices")), \
                patch.object(copilot.tk, "Tk", side_effect=AssertionError("No GUI")):
            demo = copilot.Demo()
            demo.toggle()
            for _ in range(1800):
                demo.advance()
                if not demo.active:
                    break
            self.assertEqual(demo.laps, 1)
            self.assertFalse(demo.active)

    def test_pit_assistance_is_disabled(self):
        with self.assertRaisesRegex(ValueError, "维修区"):
            fleet.pit_exception(SimpleNamespace(path=SimpleNamespace(pit=True)))
