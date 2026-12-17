"""Follow current EVO Free Roam POIs and check for recent vJoy FFB retries.

No game package, device, remote service, process memory or saved history is
opened. The default Windows probe reads process identity and creation time.
Log delivery can be buffered. An event is a destination proposal, never a
driving command. The caller must independently enforce the live solo mode.
"""
from __future__ import annotations

import ctypes as ct
from dataclasses import dataclass
from datetime import datetime
import os
from pathlib import Path
import re
import time


@dataclass(frozen=True)
class Event:
    kind: str
    poi_id: str = ''
    name: str = ''
    stamp: str = ''


def current_game():
    """Return (PID, creation time as Unix seconds) with limited query rights."""
    if os.name != 'nt':
        return None
    from startgate import api, locate, EXE
    proc = locate()
    if not proc:
        return None
    pid, _ = proc
    k = api()
    h = k.OpenProcess(0x1000, False, pid)
    if not h:
        return None
    try:
        buf = ct.create_unicode_buffer(32768)
        n = ct.c_ulong(len(buf))
        if (not k.QueryFullProcessImageNameW(h, 0, buf, ct.byref(n)) or
                Path(buf.value).name.casefold() != EXE):
            return None
        times = (ct.c_uint64 * 4)()
        k.GetProcessTimes.argtypes = [ct.c_void_p] + [ct.c_void_p]*4
        k.GetProcessTimes.restype = ct.c_int
        if k.GetProcessTimes(h, *(ct.byref(times, i*8) for i in range(4))):
            return pid, (times[0]-116444736000000000) / 10_000_000
    finally:
        k.CloseHandle(h)
    return None


_HEADER = re.compile(rb'^\[([0-9]{4}-[0-9]{2}-[0-9]{2} [0-9]{2}:[0-9]{2}:[0-9]{2}\.[0-9]{3})\] ')
_FFB_TAIL = 128 * 1024
_FFB_RESTART = re.compile(
    _HEADER.pattern + rb'\[input\] \[info\] REQUEST FF RESTART: vJoy Device '
    rb'\(\{([0-9a-fA-F]{8}(?:-[0-9a-fA-F]{4}){3}-[0-9a-fA-F]{12})\}\)[ \t]*\r?\n',
    re.M)
_ROW = re.compile(rb'^\[([0-9:. -]{23})\] \[(gameface|gameplay)\] \[info\] ([^\r\n]{1,768})\r?$', re.M)
_POINT = re.compile(rb'Navigate to poi ([1-9][0-9]{0,19}) (.+)')
_EXIT = re.compile(rb'(?:request made )?GameModeRequest(?:Exit|QuitGame|RestartSession|Start|BackToPit)')
_START = b'Starting singleplayer freeroam session'
_CANCEL = {b'Clearing navigation sections', b'Cancel navigation', b'Stop navigation',
           b'Clear navigation', b'Cancel navigation to poi', b'Navigate to poi 0'}


def _timestamp(stamp):
    return datetime.fromisoformat(stamp.decode('ascii')).timestamp()


def _linked(file):
    return file.is_symlink() or (hasattr(file, 'is_junction') and file.is_junction())


class LogFollower:
    """Poll from a single thread. No persistent file handles and no writes.

    probe() supplies (pid, process_start_unix_seconds) or None. Only the most
    recent still-applicable selection is returned when attaching mid-session.
    reset() invalidates prior selections, including buffered entries before reset.
    """
    def __init__(self, directory=None, *, probe=None, clock=time.time):
        self.directory = Path(directory) if directory is not None else Path.home()/'Saved Games'/'ACE'/'Logs'
        self.probe = probe or current_game
        self.clock = clock
        self._proc = None
        self._cutoff = 0.
        self._clear_file()

    def _clear_file(self):
        self._file = self._key = None
        self._offset = 0
        self._guard = b''
        self._scene = False
        self._selected = None
        self._stamp = ''

    def reset(self):
        self._cutoff = self.clock()
        self._selected = None

    def replay(self):
        """Recheck the active log from its session marker, keeping manual overrides."""
        self._clear_file()

    def _choose(self, start):
        # A log belongs to its launch, not to whichever file has newest mtime.
        if any(_linked(p) for p in (*reversed(self.directory.parents), self.directory)):
            return None
        for delay in range(6):
            name = datetime.fromtimestamp(start+delay).strftime('log-%y%m%d-%H%M%S.txt')
            file = self.directory/name
            if _linked(file) or not file.is_file():
                continue
            with file.open('rb') as stream:
                first = stream.readline(2048).removeprefix(b'\xef\xbb\xbf')
            prefix = _HEADER.match(first)
            if prefix and start-.002 <= _timestamp(prefix[1]) <= start+5.:
                return file
        return None

    def ffb_retry(self) -> bool:
        """Read a bounded tail without advancing or resetting navigation events.

        Three distinct timestamps for one virtual device within twelve seconds
        suggest a retry loop. A single startup attempt is not a failure signal.
        """
        try:
            proc = self.probe()
            now = self.clock()
            if not proc:
                return False
            pid, start = proc
            if not (pid > 0 and 0 < start <= now):
                return False
            file = self._choose(start)
            if file is None or _linked(file):
                return False
            with file.open('rb') as stream:
                # Recheck the header on the same handle used for the tail.
                prefix = _HEADER.match(stream.readline(2048).removeprefix(b'\xef\xbb\xbf'))
                if not prefix or not start-.002 <= _timestamp(prefix[1]) <= start+5.:
                    return False
                offset = max(0, os.fstat(stream.fileno()).st_size - _FFB_TAIL)
                stream.seek(offset)
                tail = stream.read(_FFB_TAIL).split(b'\0', 1)[0]
            if offset:
                tail = tail.partition(b'\n')[2]  # never treat a partial first row as a header
            else:
                tail = tail.removeprefix(b'\xef\xbb\xbf')
            # A fresh scene must not inherit a burst from the one just closed.
            begin = 0
            for row in _ROW.finditer(tail):
                _, source, message = row.groups()
                message = message.strip()
                if ((source == b'gameface' and (message == _START or _EXIT.fullmatch(message)))
                        or (source == b'gameplay' and message.startswith((b'loading season ', b'END_SESSION ')))):
                    begin = row.end()
            samples = {}
            for match in _FFB_RESTART.finditer(tail, begin):
                stamp, device = match.groups()
                try:
                    at = _timestamp(stamp)
                except (OSError, ValueError, OverflowError):
                    continue
                if max(start, now-12.) <= at <= now:
                    times = samples.setdefault(device.lower(), set())
                    times.add(stamp)
                    if len(times) >= 3:
                        return self.probe() == proc
        except (OSError, ValueError, OverflowError, TypeError):
            pass
        return False

    def _consume(self, data, start, now):
        for match in _ROW.finditer(data):
            raw, source, text = match.groups()
            text = text.strip()
            face = source == b'gameface'
            entering = face and text == _START
            season = not face and text.startswith(b'loading season ')
            leaving = (face and _EXIT.fullmatch(text)) or (not face and text.startswith(b'END_SESSION '))
            select = face and text.startswith(b'Navigate to poi ')
            cancel = face and text in _CANCEL
            if not (entering or season or leaving or select or cancel):
                continue
            try:
                stamp = raw.decode('ascii')
                at = _timestamp(raw)
            except (ValueError, OSError, OverflowError):
                continue
            if not start-.002 <= at <= now+1. or stamp < self._stamp:
                continue
            self._stamp = stamp
            self._selected = None
            if entering:
                self._scene = True
            elif leaving or season:
                self._scene = self._scene and season and text == b'loading season Free Roam'
            elif select and self._scene and at > self._cutoff:
                point = _POINT.fullmatch(text)
                if not point or int(point[1]) >= 1 << 64:
                    continue
                try:
                    name = point[2].decode('utf-8').strip()
                except UnicodeError:
                    continue
                if name and len(name) <= 180 and name.isprintable():
                    self._selected = Event('select', point[1].decode('ascii'), name, stamp)

    def _read(self, start, now):
        if self._file is None:
            self._file = self._choose(start)
            if self._file is None:
                return
        if _linked(self._file):
            raise OSError('changed log path')
        with self._file.open('rb') as stream:
            stat = os.fstat(stream.fileno())
            key = stat.st_dev, stat.st_ino
            if self._key is not None and (self._key != key or stat.st_size < self._offset):
                raise OSError('log replaced or truncated')
            self._key = key
            # Recheck a short tail before appending. Incomplete UTF-8 lines and
            # a preallocated NUL tail stay unread until the next poll.
            stream.seek(self._offset - len(self._guard))
            if stream.read(len(self._guard)) != self._guard:
                raise OSError('log rewritten')
            end = stat.st_size
            while self._offset < end:
                stream.seek(self._offset)
                block = stream.read(min(1 << 20, end-self._offset)).split(b'\0', 1)[0]
                size = block.rfind(b'\n')+1
                if not size:
                    if len(block) >= 1 << 20:
                        raise ValueError('invalid log line length')
                    break
                complete = block[:size]
                self._consume(complete.removeprefix(b'\xef\xbb\xbf'), start, now)
                self._offset += size
                self._guard = complete[-64:]

    def poll(self) -> Event | None:
        old = self._selected
        prior = self._proc
        try:
            proc = self.probe()
            now = self.clock()
            if proc != self._proc:
                self._clear_file()
                self._proc = proc
            if proc and proc[0] > 0 and 0 < proc[1] <= now+1.:
                self._read(proc[1], now)
        except (OSError, ValueError, OverflowError, TypeError):
            self._clear_file()
            self._cutoff = self.clock()
        if old == self._selected and prior == self._proc:
            return None
        if self._selected is not None:
            return self._selected
        if old is not None:
            return Event('clear', stamp=self._stamp)
        return None
