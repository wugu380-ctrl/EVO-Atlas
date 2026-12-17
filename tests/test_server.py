"""Ephemeral loopback tests with generated samples. No saved laps or external services."""
import concurrent.futures
import contextlib
import http.client
import importlib.util
import io
import json
from pathlib import Path
import threading
import unittest


_path = Path(__file__).resolve().parents[1] / "server" / "atlas_server.py"
_spec = importlib.util.spec_from_file_location("atlas_server", _path)
api = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(api)
GROUP = "bc" * 32
OTHER = "01" * 32
LAPS = "/v1/laps"
REFERENCE = "/v1/groups/" + GROUP


def lap(i=0):
    return {"schema": 1, "group": GROUP, "ms": 90000 + i * 100,
            "v": [90 + j + i for j in range(64)], "throttle": [48] * 64,
            "brake": [j + i for j in range(64)], "source": "manual"}


class ServerTest(unittest.TestCase):
    def setUp(self):
        self.server = api.make_server(":memory:")
        self.addCleanup(self.server.server_close)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(.01,))
        self.thread.start()
        self.addCleanup(self.thread.join, 3)
        self.addCleanup(self.server.shutdown)

    def request(self, method, path, body=None, **headers):
        if isinstance(body, dict):
            body = json.dumps(body).encode()
        if method == "POST":
            headers.setdefault("Content-Type", "application/json")
        conn = http.client.HTTPConnection(*self.server.server_address, timeout=3)
        try:
            conn.request(method, path, body, headers=headers)
            r = conn.getresponse()
            self.assertIsNone(r.getheader("Access-Control-Allow-Origin"))
            self.assertEqual(r.getheader("Cache-Control"), "no-store")
            return r.status, json.loads(r.read())
        finally:
            conn.close()

    def submit(self, data):
        status, result = self.request("POST", LAPS, data)
        self.assertEqual(status, 201)
        self.assertEqual(set(result), {"receipt", "accepted"})
        self.assertIs(result["accepted"], True)
        self.assertRegex(result["receipt"], r"^[0-9a-f]{64}$")
        return result["receipt"]

    def assert_hidden(self, count):
        self.assertEqual(self.request("GET", REFERENCE),
                         (200, dict(schema=1, group=GROUP, count=count, v=None, brake=None, ms=None)))

    def test_loopback_only_no_logging_and_no_browser_access(self):
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        with contextlib.redirect_stderr(io.StringIO()) as err, contextlib.redirect_stdout(io.StringIO()) as out:
            token = self.submit(lap())
            self.assertEqual(self.request("GET", REFERENCE, Host="bad.invalid")[0], 403)
            self.assertEqual(self.request("GET", REFERENCE, Origin="null")[0], 403)
            self.assertEqual(self.request("OPTIONS", LAPS)[0], 405)
            self.assertEqual(self.request("DELETE", LAPS + "/" + token)[0], 200)
        self.assertEqual(out.getvalue() + err.getvalue(), "")

    def test_privacy_threshold_group_isolation_and_robust_aggregation(self):
        self.assert_hidden(0)
        for i in range(4):
            self.submit(lap(i))
        self.submit(dict(lap(), group=OTHER))
        self.assert_hidden(4)
        token = self.submit(dict(lap(), ms=86400000, v=[550] * 64, brake=[100] * 64))
        self.assertEqual(self.request("GET", REFERENCE), (200, dict(
            schema=1, group=GROUP, count=5, v=lap(2)["v"], brake=lap(2)["brake"], ms=90200)))
        self.assertEqual(self.request("DELETE", LAPS + "/" + token), (200, {"deleted": True}))
        self.assert_hidden(4)
        self.assertEqual(self.request("DELETE", LAPS + "/" + token)[0], 404)
        self.assertNotEqual(self.submit(dict(lap(), ms=86400000, v=[550] * 64, brake=[100] * 64)), token)

    def test_even_median_and_endpoints(self):
        self.submit(dict(lap(), v=[0] * 64, brake=[0] * 64, throttle=[100] * 64, ms=1000))
        for i in range(5):
            self.submit(lap(i))
        status, data = self.request("GET", REFERENCE)
        self.assertEqual((status, data["count"], data["ms"]), (200, 6, 90150))
        self.assertTrue(all(type(k) is int for k in data["brake"] + data["v"]))
        self.assertEqual((len(data["brake"]), len(data["v"])), (64, 64))

    def test_duplicate_canonicalization_no_receipt_leak(self):
        token = self.submit(lap())
        other = json.dumps(dict(reversed(list(lap().items()))), indent=1).encode()
        self.assertEqual(self.request("POST", LAPS, other), (409, {"error": "duplicate"}))
        self.assertEqual(self.request("DELETE", LAPS + "/" + GROUP)[0], 404)
        self.assert_hidden(1)
        db = self.server.store.db
        with self.server.store.lock:
            data = tuple(db.execute("SELECT * FROM laps").fetchone())
        self.assertNotIn(token, str(data))
        self.assertNotIn(bytes.fromhex(token), data)

    def test_concurrent_submissions_are_atomic(self):
        with concurrent.futures.ThreadPoolExecutor(max_workers=5) as pool:
            codes = list(pool.map(lambda i: self.request("POST", LAPS, lap())[0], range(5)))
        self.assertEqual(sorted(codes), [201, 409, 409, 409, 409])
        self.assert_hidden(1)

    def test_reject_identity_invalid_fields_duplicate_keys_and_invalid_json(self):
        bodies = [dict(lap(), **kw) for kw in (
            {"schema": True}, {"schema": 1.0}, {"schema": 2}, {"source": "assisted"},
            {"player": "test"}, {"group": "A" * 64}, {"group": "f" * 65},
            {"group": "f" * 63}, {"group": None}, {"ms": True}, {"ms": 999},
            {"ms": 86400001}, {"ms": 2000.0}, {"v": [1] * 63}, {"v": [551] * 64},
            {"brake": [False] * 64}, {"brake": [101] * 64}, {"brake": [0] * 65},
            {"throttle": [-1] * 64}, {"throttle": [50.5] * 64}, {"throttle": "0" * 64},
        )]
        missing = lap()
        del missing["throttle"]
        bodies.extend([missing, b"[]", b"null", b"\xff", b"[" * 2000, b"{}{}",
                       b'{"ms":1000,' + json.dumps(lap()).encode()[1:]])
        for i, body in enumerate(bodies):
            with self.subTest(i=i):
                self.assertEqual(self.request("POST", LAPS, body)[0], 400)
        self.assert_hidden(0)

    def test_strict_transport_and_routes(self):
        self.assertEqual(self.request("POST", LAPS, b"x" * 8193)[0], 413)
        self.assertEqual(self.request("POST", LAPS, None)[0], 411)
        self.assertEqual(self.request("GET", REFERENCE + "?id=x")[0], 404)
        self.assertEqual(self.request("GET", "/v1/groups/" + GROUP.upper())[0], 404)
        self.assertEqual(self.request("DELETE", LAPS + "/123")[0], 404)
        self.assertEqual(self.request("GET", REFERENCE, b"data")[0], 400)
        for h, v, code in (("Content-Type", "text/plain", 415), ("Content-Length", "-1", 400),
                           ("Transfer-Encoding", "chunked", 400), ("Content-Encoding", "gzip", 400)):
            self.assertEqual(self.request("POST", LAPS, lap(), **{h: v})[0], code)
        self.assert_hidden(0)
        body = json.dumps(lap()).encode().ljust(8192)
        self.assertEqual(self.request("POST", LAPS, body,
                                      **{"Content-Type": "application/json; charset=UTF-8"})[0], 201)


if __name__ == "__main__":
    unittest.main()
