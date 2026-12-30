"""DMX output over Art-Net (ArtDmx) and the fixture test macros.

Macros come from the ONYX test show (onyx_macros.py) or are recorded in the app; this module plays them.
"""

from __future__ import annotations

import math
import socket
import struct
import threading
import time
from dataclasses import dataclass, field

from fixture_profiles import Profile

ARTNET_PORT = 6454
OP_DMX = 0x5000
FRAME_RATE = 40.0


def build_artdmx(net: int, sub_uni: int, sequence: int, data: bytes) -> bytes:
    data = bytes(data[:512])
    if len(data) % 2:
        data += b"\x00"
    if len(data) < 2:
        data = data.ljust(2, b"\x00")
    return (b"Art-Net\x00" + struct.pack("<H", OP_DMX) + bytes([0, 14, sequence & 0xFF, 0, sub_uni & 0xFF,
                                                                    net & 0x7F]) + struct.pack(">H", len(data)) + data)


@dataclass(frozen=True)
class Target:
    ip: str
    port_address: int   # 15-bit Art-Net port address (net:sub:uni)

    @property
    def net(self):
        return (self.port_address >> 8) & 0x7F

    @property
    def sub_uni(self):
        return self.port_address & 0xFF

    @property
    def label(self):
        pa = self.port_address
        return f"{self.ip} universe {pa >> 8}:{(pa >> 4) & 0xF}:{pa & 0xF}"


def parse_universe(text: str) -> int:
    """'0:0:1' (net:subnet:universe) or a plain port address number like '1'."""
    text = text.strip()
    if ":" in text:
        parts = [int(p) for p in text.split(":")]
        if len(parts) != 3 or not (0 <= parts[0] < 128 and 0 <= parts[1] < 16 and 0 <= parts[2] < 16):
            raise ValueError(f"universe '{text}': use net:subnet:universe, e.g. 0:0:1")
        return (parts[0] << 8) | (parts[1] << 4) | parts[2]
    value = int(text)
    if not 0 <= value < 32768:
        raise ValueError(f"universe '{text}' out of range")
    return value


class DmxSender:
    """Sends the frame returned by `frame_source()` to every target, FRAME_RATE times a second."""

    def __init__(self, targets, frame_source, bind_ip: str = "", port: int = ARTNET_PORT):
        self.targets = list(targets)
        self.frame_source = frame_source
        self.port = port
        # Any local port: the RDM side of the app keeps 6454, and nodes take ArtDmx from any source port.
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
        self.sock.bind((bind_ip, 0))
        self.sequence = 0
        self.frames_sent = 0
        self.error = ""
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, daemon=True)

    def start(self):
        self._thread.start()
        return self

    def send_frame(self, frame: bytes):
        self.sequence = self.sequence % 255 + 1
        for t in self.targets:
            try:
                self.sock.sendto(build_artdmx(t.net, t.sub_uni, self.sequence, frame), (t.ip, self.port))
                self.error = ""
            except OSError as e:
                self.error = f"{t.label}: {e}"
        self.frames_sent += 1

    def _run(self):
        period = 1.0 / FRAME_RATE
        next_time = time.monotonic()
        while not self._stop.is_set():
            try:
                frame = self.frame_source()
            except Exception as e:  # never kill the output thread over one bad frame
                self.error = f"frame error: {e!r}"
                frame = None
            if frame is not None:
                self.send_frame(frame)
            next_time += period
            delay = next_time - time.monotonic()
            if delay < -0.5:
                next_time = time.monotonic()
            self._stop.wait(max(delay, 0.0))

    def stop(self, blackout=True):
        self._stop.set()
        if self._thread.is_alive():
            self._thread.join(timeout=1)
        if blackout:
            for _ in range(3):  # nodes hold the last frame, so leave them at zero
                self.send_frame(bytes(512))
        self.sock.close()


# --- macros --------------------------------------------------------------------------------

@dataclass
class Cue:
    name: str
    follow: float | None = None     # seconds, then the next cue runs by itself; None = wait for Go
    home_others: bool = False       # every channel the cue doesn't set goes to its default (ONYX "release all")
    raw: dict | None = None         # offset -> (dmx or None, fx dict or None, bits): exact values from the ONYX show
    release: bool = False           # running this cue releases the macro


@dataclass
class Macro:
    number: int
    name: str
    description: str
    build: object                   # function(profile) -> [Cue]
    unavailable: str = ""           # why it can't run on this fixture ("" = it can)
    on_top: bool = False            # wins over macros started later

    def available(self, profile: Profile):
        if profile is None:
            return False, "no fixture profile"
        return (not self.unavailable), self.unavailable


ONYX_PERIOD_PER_SPEED = 600.0  # ONYX FX speed 200 -> one cycle in 3 s (speed read as tenths of a BPM; approximate)
ONYX_PHASE_UNITS = 1024.0      # FX delay 0 / 371 / 688 -> about 0, 1/3, 2/3 of a cycle (the C/M/Y rainbow)


def render_raw(profile: Profile, raw: dict, t: float) -> dict:
    """ONYX cue values: a static DMX value, optionally with an FX (drawn as a sine) around it."""
    out = {}
    for offset, (value, fx, bits) in raw.items():
        wide = bits == 16
        scale, full = (257, 65535) if wide else (1, 255)
        if value is None:
            ch = profile.channel(offset)
            value = (ch.default if ch else 0) * scale
        if fx and fx.get("size") and fx.get("speed"):
            amp = min(fx["size"] * scale, full / 2)
            centre = min(max(value, amp), full - amp)  # keep the whole wave inside the channel
            period = ONYX_PERIOD_PER_SPEED / fx["speed"]
            phase = (fx.get("delay") or 0) / ONYX_PHASE_UNITS
            value = centre + amp * math.sin(2 * math.pi * (t / period - phase))
        value = int(round(min(max(value, 0), full)))
        if wide:
            out[offset], out[offset + 1] = value >> 8, value & 0xFF
        else:
            out[offset] = value
    return out


class MacroRun:
    def __init__(self, macro: Macro, profile: Profile, now: float):
        self.macro = macro
        self.profile = profile
        self.cues = macro.build(profile)
        self.index = 0
        self.cue_start = now
        self.started = now
        self.finished = False

    @property
    def cue(self):
        return self.cues[self.index]

    def go(self, now):
        if self.index + 1 >= len(self.cues):
            self.finished = True
        else:
            self.index += 1
            self.cue_start = now

    def back(self, now):
        self.index = max(0, self.index - 1)
        self.cue_start = now

    def update(self, now):
        cue = self.cue
        if cue.follow is not None and now - self.cue_start >= cue.follow:
            self.go(now)
        cue = self.cue
        if not self.finished and (cue.release or (not cue.raw and self.index == len(self.cues) - 1)):
            self.finished = True  # a final empty cue, or an ONYX release cue

    def values(self, now):
        cue = self.cue
        out = {}
        if cue.home_others:
            for ch in self.profile.channels:
                out[ch.offset] = ch.default
        if cue.raw:
            out.update(render_raw(self.profile, cue.raw, now - self.started))
        return out

    @property
    def status(self):
        follow = "" if self.cue.follow is None else f" (auto {self.cue.follow:g} s)"
        return f"{self.macro.number} {self.macro.name}: cue {self.index + 1}/{len(self.cues)} {self.cue.name}{follow}"


class Engine:
    """Slider values plus running macros -> one DMX frame. Thread-safe: the GUI writes, the sender reads."""

    def __init__(self):
        self.lock = threading.Lock()
        self.profile: Profile | None = None
        self.address = 1
        self.levels = {}       # offset -> slider value
        self.runs: list[MacroRun] = []
        self.last_output = {}  # offset -> value actually sent (for the GUI)
        self.clock = time.monotonic

    def set_profile(self, profile: Profile | None, address: int = 1):
        with self.lock:
            self.profile = profile
            self.address = address
            self.runs = []
            self.levels = {c.offset: c.default for c in profile.channels} if profile else {}

    def set_level(self, offset, value):
        with self.lock:
            self.levels[offset] = max(0, min(255, int(value)))

    def home(self):
        with self.lock:
            if self.profile:
                self.levels = {c.offset: c.default for c in self.profile.channels}

    def start_macro(self, macro: Macro):
        with self.lock:
            if not self.profile:
                return None
            self.runs = [r for r in self.runs if r.macro.number != macro.number]
            if macro.number == 3:
                self.runs = []  # reset releases everything else
            run = MacroRun(macro, self.profile, self.clock())
            self.runs.append(run)
            return run

    def go(self, number=None):
        with self.lock:
            run = self._run(number)
            if run:
                run.go(self.clock())

    def back(self, number=None):
        with self.lock:
            run = self._run(number)
            if run:
                run.back(self.clock())

    def release(self, number=None):
        with self.lock:
            if number is None:
                self.runs = []
            else:
                self.runs = [r for r in self.runs if r.macro.number != number]

    def _run(self, number):
        if number is None:
            return self.runs[-1] if self.runs else None
        return next((r for r in self.runs if r.macro.number == number), None)

    def statuses(self):
        with self.lock:
            return [r.status for r in self.runs]

    def frame(self) -> bytes:
        with self.lock:
            buf = bytearray(512)
            if not self.profile:
                return bytes(buf)
            now = self.clock()
            out = dict(self.levels)
            for run in self.runs:
                run.update(now)
            self.runs = [r for r in self.runs if not r.finished]
            for run in sorted(self.runs, key=lambda r: r.macro.on_top):  # later macros win where they overlap
                out.update(run.values(now))
            self.last_output = out
            base = self.address - 1
            for offset, value in out.items():
                i = base + offset - 1
                if 0 <= i < 512:
                    buf[i] = value
            return bytes(buf)
