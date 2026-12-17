"""All data is synthetic. Temporary databases and reports stay in the project test directory."""
from contextlib import redirect_stdout
import importlib.util
import io
import json
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch


BASE = Path(__file__).resolve().parents[1]


def load(name):
    spec = importlib.util.spec_from_file_location(name, BASE / "server" / (name + ".py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


server = load("atlas_server")
training = load("train_reference")
GROUP = "a" * 64


def make_lap(i, group=GROUP):
    fast = i < 15
    return dict(schema=1, source="manual", group=group, ms=90000 + i * 100,
                v=[100 + j + 20 * fast for j in range(64)],
                throttle=[i] * 64, brake=[j + 10 * (not fast) for j in range(64)])


class TrainingTest(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix="training-测试-", dir=BASE)
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)
        self.path = self.folder / "practice.sqlite3"
        self.output = self.folder / "research_candidates.json"
        self.store = server._Store(self.path)
        self.addCleanup(self.store.db.close)

    def read(self):
        return json.loads(self.output.read_text("utf-8"))

    def test_cli_valid_candidate_holdout_isolation_and_no_raw_data(self):
        tokens = [self.store.add(make_lap(i)) for i in range(30)]
        db_before = self.path.read_bytes()
        with patch.object(training, "_fit", wraps=training._fit) as fit, \
             patch.object(training, "_errors", wraps=training._errors) as errors, \
             patch.object(sys, "argv", ["train_reference.py", "--database", str(self.path)]), \
             redirect_stdout(io.StringIO()):
            training.main()
        used = fit.call_args.args[0]
        held = errors.call_args_list[0].args[1]
        self.assertEqual(errors.call_args_list[1].args[1], held)
        self.assertEqual((len(used), len(held)), (24, 6))
        self.assertFalse(set(used) & set(held))
        self.assertEqual(len(set(used) | set(held)), 30)
        report = self.read()
        self.assertEqual(report["status"], "complete")
        one, = report["candidates"]
        self.assertEqual(one["group"], GROUP)
        self.assertEqual(one["target_ms"], round(training.median(sorted(r[0] for r in used)[:12])))
        self.assertEqual(one["speed_kmh"], make_lap(0)["v"])
        self.assertEqual(one["brake_percent"], make_lap(0)["brake"])
        for channel in ("speed_kmh", "brake_points"):
            self.assertLess(one["validation_mae"][channel], one["baseline_mae"][channel])
        serialized = self.output.read_text("utf-8")
        for name in ["receipt", "fingerprint", "throttle", *tokens]:
            self.assertNotIn(name, serialized)
        self.assertEqual(self.path.read_bytes(), db_before)
        self.assertEqual(training.train(self.path), report)
        self.assertEqual(set(self.folder.iterdir()), {self.path, self.output})

    def test_withdrawal_rebuild_drops_old_group_without_archives(self):
        tokens = [self.store.add(make_lap(i)) for i in range(30)]
        self.assertEqual(len(training.train(self.path)["candidates"]), 1)
        self.assertTrue(self.store.remove(tokens[0]))
        report = training.train(self.path)
        self.assertEqual(report["candidates"], [])
        self.assertEqual(report["rejected"]["too_few"], 1)
        self.assertNotIn(GROUP, self.output.read_text("utf-8"))
        for receipt in tokens[1:]:
            self.assertTrue(self.store.remove(receipt))
        empty = training.train(self.path)
        self.assertEqual(sum(empty["rejected"].values()), 0)
        self.assertEqual(empty["candidates"], [])
        self.assertEqual(set(self.folder.iterdir()), {self.path, self.output})

    def test_group_separation_and_throttle_only_duplicates(self):
        for i in range(29):
            self.store.add(make_lap(i))
        self.store.add(dict(make_lap(0), throttle=[99] * 64))
        self.store.add(make_lap(29, "b" * 64))
        report = training.train(self.path)
        self.assertEqual(report["rejected"]["too_few"], 2)
        self.assertEqual(report["candidates"], [])

    def test_constant_series_ties_are_rejected(self):
        for i in range(30):
            self.store.add(dict(make_lap(i), v=[70] * 64, brake=[5] * 64))
        report = training.train(self.path)
        self.assertEqual(report["candidates"], [])
        self.assertEqual(report["rejected"]["no_improvement"], 1)

    def test_outlier_and_one_worse_channel(self):
        # 24 training laps, one extreme point very close to the target pace.
        rows = [(90000 + i * 100, (120 if i < 10 else 100,) * 64,
                 (0 if i < 10 else 10,) * 64) for i in range(24)]
        rows[5] = (90500, (550,) * 64, (100,) * 64)
        target, proposal, _ = training._fit(rows)
        self.assertEqual((target, proposal[0][0], proposal[1][0]), (90550, 120, 0))
        # Better speed predictions do not compensate for worse braking predictions.
        held = [(90100, (120,) * 64, (10,) * 64)] * 6
        self.assertIsNone(training._evaluate(GROUP, rows, held))
        self.assertIsNone(training._evaluate(GROUP, rows, rows[-6:]))

    def test_bad_rows_invalidate_previous_report(self):
        for i in range(30):
            self.store.add(make_lap(i))
        self.assertTrue(training.train(self.path)["candidates"])
        with self.store.db:
            self.store.db.execute("UPDATE laps SET brake=? WHERE ms=90000", (b"\xff" * 64,))
        with self.assertRaises(ValueError):
            training.train(self.path)
        self.assertEqual(self.read(), {"format": training.FORMAT, "status": "incomplete", "candidates": []})
        self.assertNotIn(GROUP, self.output.read_text("utf-8"))

    def test_no_implicit_db_creation_or_overwrite_of_foreign_report(self):
        absent = self.folder / "absent.db"
        with self.assertRaises(FileNotFoundError):
            training.train(absent)
        self.assertFalse(absent.exists())
        self.output.write_text('{"unrelated":true}', encoding="utf-8")
        with self.assertRaises(ValueError):
            training.train(self.path)
        self.assertEqual(self.read(), {"unrelated": True})


if __name__ == "__main__":
    unittest.main()
