"""Synthetic manual laps, temporary local receipt files and in-memory loopback server."""
import hashlib
import importlib.util
import json
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch


BASE = Path(__file__).resolve().parents[1]
GROUP = "ab" * 32
OTHER = "cd" * 32


def module(folder, name):
    spec = importlib.util.spec_from_file_location(name, BASE / folder / (name + ".py"))
    obj = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(obj)
    return obj


client = module("client", "exchange")
backend = module("server", "atlas_server")


def lap(i=0):
    return dict(schema=1, group=GROUP, source="manual", ms=95000 - i * 300,
                v=[100 + j + i for j in range(64)], throttle=[50 + i] * 64,
                brake=[j + i for j in range(64)])


def approval(body):
    return hashlib.sha256(body).hexdigest()


class VaultTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=BASE, prefix="exchange-test-")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.vault = client.Vault(self.folder)

    def test_disabled_fresh_session_and_after_restart(self):
        v = self.vault
        self.assertFalse(v.learning)
        self.assertFalse(v.add(lap()))
        self.assertEqual(list(self.folder.iterdir()), [])
        v.enable(True)
        self.assertTrue(v.add(lap(2)))
        old = v.generation
        best = v.file(GROUP)
        before = best.read_bytes()
        v.enable(False)
        self.assertGreater(v.generation, old)
        for disabled in (v, client.Vault(self.folder)):
            self.assertFalse(disabled.learning)
            disabled.choose(GROUP)
            self.assertFalse(disabled.add(lap(4)))
            self.assertIsNone(disabled.latest)
            self.assertIsNone(disabled.fastest)
            self.assertIsNone(disabled.group)
        self.assertEqual(best.read_bytes(), before)
        self.assertFalse((self.folder / "receipts").exists())

    def test_local_best_latest_group_isolation_and_bad_cache(self):
        v = self.vault
        v.enable(True)
        data = lap(2)
        self.assertTrue(v.add(data))
        data["v"][0] = 0
        self.assertFalse(v.add(lap(1)))
        self.assertEqual((v.latest, v.fastest), (lap(1), lap(2)))
        other = dict(lap(4), group=OTHER)
        self.assertTrue(v.add(other))
        self.assertEqual(v.fastest, other)
        restarted = client.Vault(self.folder)
        restarted.choose(GROUP)
        self.assertEqual(restarted.fastest, lap(2))
        self.assertIsNone(restarted.latest)
        v.file(OTHER).write_bytes(client.wire(lap()))
        restarted.choose(OTHER)
        self.assertIsNone(restarted.fastest)
        with self.assertRaises(ValueError):
            restarted.file("../x")

    def test_bad_manual_data_rejected_before_file_or_network(self):
        self.vault.enable(True)
        for invalid in (dict(lap(), name="example"), dict(lap(), schema=True),
                        dict(lap(), ms=2000.0), dict(lap(), source="auto"),
                        dict(lap(), group=GROUP.upper()), dict(lap(), v=[0] * 63),
                        dict(lap(), brake=[True] * 64), dict(lap(), throttle=[101] * 64)):
            with self.assertRaises(ValueError):
                self.vault.add(invalid)
        self.assertFalse((self.folder / "best").exists())
        self.assertIsNone(self.vault.latest)

    def test_no_default_endpoint_or_external_http(self):
        self.assertIsNone(client.configured(self.folder))
        cfg = self.folder / "community.json"
        for invalid in ("http://bad.invalid", "http://127.0.0.1:0", "https://bad.invalid/a",
                        "http://example@127.0.0.1", "http://127.0.0.1?x=1"):
            cfg.write_text(json.dumps({"origin": invalid}), encoding="utf-8")
            self.assertIsNone(client.configured(self.folder))
        cfg.write_text('{"origin":"http://127.0.0.1:8765"}', encoding="utf-8")
        self.assertEqual(client.configured(self.folder), "http://127.0.0.1:8765")


class ExchangeTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(dir=BASE, prefix="exchange-test-")
        self.addCleanup(self.temp.cleanup)
        self.folder = Path(self.temp.name)
        self.server = backend.make_server(":memory:")
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.01,))
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.shutdown)
        self.url = "http://127.0.0.1:" + str(self.server.server_port)
        self.x = client.Exchange(self.folder, self.url)

    def submit(self, data):
        body = client.wire(data)
        return self.x.submit(body, approval(body))

    def test_vault_to_five_laps_reference_and_withdraw_after_restart(self):
        vault = client.Vault(self.folder)
        vault.enable(True)
        names = []
        for i in range(5):
            self.assertTrue(vault.add(lap(i)))
            self.assertEqual(self.x.reference(GROUP)["count"], i)  # No submission on local learning.
            names.append(self.submit(vault.latest))
            if i < 4:
                self.assertEqual(self.x.reference(GROUP), dict(
                    schema=1, group=GROUP, count=i + 1, ms=None, v=None, brake=None))
        self.assertEqual(self.x.reference(GROUP), dict(
            schema=1, group=GROUP, count=5, ms=lap(2)["ms"], v=lap(2)["v"], brake=lap(2)["brake"]))
        self.assertEqual(self.x.reference(OTHER)["count"], 0)
        self.assertEqual(len(set(names)), 5)
        with self.assertRaises(ValueError):
            self.submit(lap(1))
        vault.enable(False)
        restarted = client.Exchange(self.folder, self.url)
        self.assertEqual({name for _, _, name in restarted.sent()}, set(names))
        for i, name in enumerate(names):
            path = restarted.receipts / name
            self.assertEqual(set(client.read(path)), {"receipt", "at", "ms"})
            self.assertTrue(restarted.withdraw(name))
            self.assertFalse(path.exists())
            self.assertEqual(restarted.reference(GROUP), dict(
                schema=1, group=GROUP, count=4 - i, ms=None, v=None, brake=None))
        self.assertEqual(restarted.sent(), [])

    def test_no_transmission_on_changed_approval_or_unknown_keys(self):
        original = client.wire(lap())
        modified = client.wire(lap(1))
        extra = json.dumps(dict(lap(), x=0)).encode()
        with patch.object(self.x, "send") as send:
            for body, stamp in ((original, ""), (modified, approval(original)), (extra, approval(extra))):
                with self.assertRaises(ValueError):
                    self.x.submit(body, stamp)
            with self.assertRaises(ValueError):
                self.x.reference("invalid")
            send.assert_not_called()
        self.assertEqual(self.x.sent(), [])
        self.assertEqual(self.x.reference(GROUP)["count"], 0)

    def test_unreachable_server_keeps_existing_receipt_and_no_retry(self):
        name = self.submit(lap())
        path = self.x.receipts / name
        data = path.read_bytes()
        with patch.object(client.http.client.HTTPConnection, "connect",
                          side_effect=ConnectionRefusedError) as connect:
            with self.assertRaises(ConnectionRefusedError):
                self.submit(lap(1))
            with self.assertRaises(ConnectionRefusedError):
                self.x.reference(GROUP)
            with self.assertRaises(ConnectionRefusedError):
                self.x.withdraw(name)
            self.assertEqual(connect.call_count, 3)
        self.assertEqual(path.read_bytes(), data)
        self.assertEqual(len(self.x.sent()), 1)
        self.assertEqual(self.x.reference(GROUP)["count"], 1)
        self.assertTrue(self.x.withdraw(name))

    def test_wrong_receipt_missing_field_and_malformed_credential(self):
        name = self.submit(lap())
        path = self.x.receipts / name
        valid = client.read(path)
        with patch.object(self.x, "send") as send:
            with self.assertRaises(ValueError):
                self.x.withdraw("../" + name)
            for bad in (dict(valid, receipt="a" * 64), dict(valid, receipt=123), {}, [], None):
                path.write_text(json.dumps(bad), encoding="utf-8")
                self.assertEqual(self.x.sent(), [])
                with self.assertRaises(ValueError):
                    self.x.withdraw(name)
                self.assertTrue(path.exists())
            send.assert_not_called()
        path.write_text(json.dumps(valid), encoding="utf-8")
        self.assertTrue(self.x.withdraw(name))
        path.write_text(json.dumps(valid), encoding="utf-8")
        with self.assertRaises(ValueError):  # Unknown to the server, so preserve the local evidence.
            self.x.withdraw(name)
        self.assertTrue(path.exists())

    def test_failed_save_withdraws_the_new_lap(self):
        with patch.object(client, "write", side_effect=OSError("synthetic write failure")):
            with self.assertRaises(ValueError):
                self.submit(lap())
        self.assertEqual(self.x.reference(GROUP)["count"], 0)
        self.assertEqual(self.x.sent(), [])

    def test_invalid_server_receipt_and_reference_shape_rejected(self):
        for bad in ({"receipt": "1" * 63, "accepted": True}, {"accepted": True},
                    {"receipt": "a" * 64, "accepted": 1}):
            with patch.object(self.x, "send", return_value=bad), self.assertRaises(ValueError):
                self.submit(lap())
        self.assertEqual(self.x.sent(), [])
        ref = dict(schema=1, group=GROUP, count=5, ms=95000, v=lap()["v"], brake=lap()["brake"])
        for changes in (dict(schema=True), dict(schema=1.0), dict(group=OTHER),
                        dict(count=4), dict(count=True), dict(ms=False), dict(brake=[101] * 64),
                        dict(steer=[0] * 64), dict(v=[500] * 65)):
            with patch.object(self.x, "send", return_value=dict(ref, **changes)):
                with self.assertRaises(ValueError):
                    self.x.reference(GROUP)


if __name__ == "__main__":
    unittest.main()
