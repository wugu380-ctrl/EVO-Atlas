"""EVO Atlas anonymous practice-lap reference service, local developer testing only."""
from __future__ import annotations

import argparse
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import secrets
from socketserver import TCPServer
import sqlite3
from statistics import median
import struct
import threading


HOST = "127.0.0.1"
MAX_BODY = 8192
MIN_SAMPLES = 5
N = 64
HEX = re.compile(r"[0-9a-f]{64}")
FIELDS = {"schema", "group", "ms", "v", "throttle", "brake", "source"}
SPEEDS = struct.Struct("<64H")


def _unique_object(pairs):
    obj = {}
    for key, val in pairs:
        if key in obj:
            raise ValueError("duplicate field")
        obj[key] = val
    return obj


def _integer(value, low, high):
    return type(value) is int and low <= value <= high


def parse_lap(body: bytes) -> dict:
    if not 0 < len(body) <= MAX_BODY:
        raise ValueError("invalid size")
    lap = json.loads(body.decode("utf-8"), object_pairs_hook=_unique_object)
    if (not isinstance(lap, dict) or set(lap) != FIELDS
            or not _integer(lap["schema"], 1, 1)
            or not isinstance(lap["group"], str) or not HEX.fullmatch(lap["group"])
            or lap["source"] != "manual" or not _integer(lap["ms"], 1000, 86400000)):
        raise ValueError("invalid schema")
    for key, limit in (("v", 550), ("throttle", 100), ("brake", 100)):
        samples = lap[key]
        if (not isinstance(samples, list) or len(samples) != N
                or not all(_integer(x, 0, limit) for x in samples)):
            raise ValueError("invalid samples")
    return lap


def _digest(text):
    return hashlib.sha256(text.encode("ascii")).digest()


class _Store:
    """One serialized SQLite connection keeps duplicate handling and group reads atomic."""

    def __init__(self, database):
        self.lock = threading.Lock()
        self.db = sqlite3.connect(database, check_same_thread=False, timeout=3)
        try:
            self.db.executescript("""
                PRAGMA secure_delete = ON;
                CREATE TABLE IF NOT EXISTS laps (
                    fingerprint BLOB PRIMARY KEY NOT NULL,
                    receipt_hash BLOB UNIQUE NOT NULL,
                    group_id TEXT NOT NULL,
                    ms INTEGER NOT NULL,
                    speed BLOB NOT NULL,
                    brake BLOB NOT NULL
                );
                CREATE INDEX IF NOT EXISTS laps_group ON laps(group_id);
            """)
        except Exception:
            self.db.close()
            raise

    def add(self, lap):
        key = _digest(json.dumps(lap, sort_keys=True, separators=(",", ":")))
        receipt = secrets.token_hex(32)
        with self.lock, self.db:
            inserted = self.db.execute(
                "INSERT INTO laps VALUES (?, ?, ?, ?, ?, ?) ON CONFLICT(fingerprint) DO NOTHING",
                (key, _digest(receipt), lap["group"], lap["ms"],
                 SPEEDS.pack(*lap["v"]), bytes(lap["brake"])),
            ).rowcount
        return receipt if inserted else None

    def remove(self, receipt):
        with self.lock, self.db:
            return self.db.execute(
                "DELETE FROM laps WHERE receipt_hash = ?", (_digest(receipt),)
            ).rowcount == 1

    def reference(self, group):
        with self.lock:
            rows = self.db.execute(
                "SELECT ms, speed, brake FROM laps WHERE group_id = ?", (group,)
            ).fetchall()
        response = dict(schema=1, group=group, count=len(rows), ms=None, v=None, brake=None)
        if len(rows) >= MIN_SAMPLES:
            speeds = [SPEEDS.unpack(row[1]) for row in rows]
            response.update(
                ms=round(median(row[0] for row in rows)),
                v=[round(median(column)) for column in zip(*speeds)],
                brake=[round(median(row[2][i] for row in rows)) for i in range(N)],
            )
        return response


class _Handler(BaseHTTPRequestHandler):
    timeout = 4

    def log_message(self, *args):
        # Never log request lines, which can contain private deletion receipts.
        pass

    def _reply(self, status, data):
        self.close_connection = True
        body = json.dumps(data, separators=(",", ":")).encode("utf-8")
        self.send_response_only(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "close")
        self.end_headers()
        self.wfile.write(body)

    def send_error(self, code, message=None, explain=None):
        self._reply(405 if code == 501 else code, {"error": "request_rejected"})

    def _handle(self):
        hosts = self.headers.get_all("Host", [])
        if (len(hosts) != 1 or hosts[0].lower() not in self.server.allowed_hosts
                or "Origin" in self.headers):
            return self._reply(403, {"error": "local_client_only"})
        if "Transfer-Encoding" in self.headers or "Content-Encoding" in self.headers:
            return self._reply(400, {"error": "unsupported_encoding"})
        lengths = self.headers.get_all("Content-Length", [])
        if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,10}", lengths[0])):
            return self._reply(400, {"error": "invalid_length"})
        length = int(lengths[0]) if lengths else 0
        if length > MAX_BODY:
            return self._reply(413, {"error": "too_large"})
        if self.command != "POST" and length:
            return self._reply(400, {"error": "unexpected_body"})
        try:
            self._route(length)
        except sqlite3.Error:
            self._reply(503, {"error": "store_unavailable"})

    do_GET = do_DELETE = do_POST = _handle

    def _route(self, length):
        store = self.server.store
        if self.command == "POST" and self.path == "/v1/laps":
            if not length:
                return self._reply(411, {"error": "length_required"})
            types = self.headers.get_all("Content-Type", [])
            if len(types) != 1 or not re.fullmatch(
                r'application/json(?:\s*;\s*charset\s*=\s*(?:utf-8|"utf-8"))?', types[0], re.I
            ):
                return self._reply(415, {"error": "json_required"})
            try:
                body = self.rfile.read(length)
                if len(body) != length:
                    raise ValueError("truncated")
                lap = parse_lap(body)
            except (ValueError, RecursionError):
                return self._reply(400, {"error": "invalid_lap"})
            receipt = store.add(lap)
            if receipt is None:
                return self._reply(409, {"error": "duplicate"})
            return self._reply(201, {"receipt": receipt, "accepted": True})
        prefix, _, token = self.path.rpartition("/")
        if HEX.fullmatch(token):
            if self.command == "GET" and prefix == "/v1/groups":
                return self._reply(200, store.reference(token))
            if self.command == "DELETE" and prefix == "/v1/laps" and store.remove(token):
                return self._reply(200, {"deleted": True})
        self._reply(404, {"error": "not_found"})


class _LocalServer(ThreadingHTTPServer):
    daemon_threads = False
    allow_reuse_address = False

    def server_bind(self):
        # HTTPServer normally performs reverse DNS lookup even on loopback.
        TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address
        self.allowed_hosts = {HOST, "localhost", f"{HOST}:{self.server_port}",
                              f"localhost:{self.server_port}"}

    def handle_error(self, request, client_address):
        # Do not expose exception traces, addresses or request data to stderr.
        pass

    def server_close(self):
        super().server_close()  # Join active handlers before closing their shared connection.
        if getattr(self, "store", None) is not None:
            self.store.db.close()
            self.store = None


def make_server(database, port=0):
    """Bind only to loopback. The caller owns serve_forever(), shutdown() and server_close()."""
    server = _LocalServer((HOST, port), _Handler)
    try:
        server.store = _Store(database)
    except Exception:
        server.server_close()
        raise
    return server


def main():
    parser = argparse.ArgumentParser(description="EVO Atlas 本机匿名圈速参考服务")
    parser.add_argument("--database", type=Path, default=Path(__file__).with_name("atlas.sqlite3"))
    parser.add_argument("--port", type=int, default=8765)
    args = parser.parse_args()
    if not 0 <= args.port <= 65535:
        parser.error("端口应在 0 到 65535 之间")
    with make_server(args.database, args.port) as server:
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
