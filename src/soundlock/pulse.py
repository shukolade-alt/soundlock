"""Talks to the sound server through `pactl` / `parec` (pulseaudio-utils).

Works with PulseAudio and with PipeWire (via pipewire-pulse).
"""

import array
import os
import re
import shutil
import subprocess
import sys
import threading
import time
from dataclasses import dataclass, field

_ENV = dict(os.environ, LC_ALL="C", LANG="C")  # pactl output is localized otherwise

_VOL_RE = re.compile(r"([\w.-]+):\s*(\d+)\s*/")
_EVENT_RE = re.compile(r"Event '(\w+)' on ([\w-]+)(?: #(\d+))?")

SHORT_NAMES = {
    "mono": "M", "front-left": "FL", "front-right": "FR", "front-center": "FC",
    "lfe": "LFE", "rear-left": "RL", "rear-right": "RR", "rear-center": "RC",
    "side-left": "SL", "side-right": "SR", "front-left-of-center": "FLC",
    "front-right-of-center": "FRC", "top-center": "TC",
}


def short_name(ch):
    return SHORT_NAMES.get(ch, ch.replace("aux", "A").upper()[:4])


@dataclass
class Sink:
    index: int
    name: str
    description: str
    channel_map: list = field(default_factory=list)
    volume: list = field(default_factory=list)
    hw_volume: bool = False

    @property
    def channels(self):
        return len(self.channel_map)


class PulseError(RuntimeError):
    pass


def missing_tools():
    return [t for t in ("pactl", "parec") if shutil.which(t) is None]


def _pactl(*args, timeout=5):
    try:
        res = subprocess.run(["pactl", *args], env=_ENV, capture_output=True,
                             text=True, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired) as e:
        raise PulseError(f"pactl {' '.join(args)}: {e}") from e
    if res.returncode != 0:
        raise PulseError(f"pactl {' '.join(args)}: {res.stderr.strip()}")
    return res.stdout


def parse_volume(text):
    """'Volume: front-left: 26214 /  40% / -23.88 dB, ...' -> [26214, ...]"""
    return [int(v) for _, v in _VOL_RE.findall(text)]


def parse_sinks(text):
    sinks = []
    cur = None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"Sink #(\d+)", s)
        if m:
            cur = Sink(index=int(m.group(1)), name="", description="")
            sinks.append(cur)
            continue
        if cur is None:
            continue
        if s.startswith("Name: "):
            cur.name = s[6:]
        elif s.startswith("Description: "):
            cur.description = s[13:]
        elif s.startswith("Channel Map: "):
            cur.channel_map = [c.strip() for c in s[13:].split(",") if c.strip()]
        elif s.startswith("Flags: "):
            cur.hw_volume = "HW_VOLUME_CTRL" in s.split()
        elif s.startswith("Volume: ") and not cur.volume:
            cur.volume = parse_volume(s)
    return [k for k in sinks if k.name]


def parse_event(line):
    """-> (kind, facility, index or None) or None"""
    m = _EVENT_RE.search(line)
    if not m:
        return None
    return m.group(1), m.group(2), int(m.group(3)) if m.group(3) else None


class PulseBackend:
    """Thin wrapper so the engine can be tested with a fake backend."""

    def server_name(self):
        for line in _pactl("info").splitlines():
            if line.startswith("Server Name:"):
                return line.split(":", 1)[1].strip()
        return ""

    def default_sink(self):
        try:
            name = _pactl("get-default-sink").strip()
            if name:
                return name
        except PulseError:
            pass
        for line in _pactl("info").splitlines():  # PulseAudio < 15
            if line.startswith("Default Sink:"):
                return line.split(":", 1)[1].strip()
        return None

    def sinks(self):
        return parse_sinks(_pactl("list", "sinks"))

    def get_volume(self, sink_name):
        return parse_volume(_pactl("get-sink-volume", sink_name))

    def set_volume(self, sink_name, raws):
        _pactl("set-sink-volume", sink_name, *[str(int(r)) for r in raws])

    def subscribe(self, callback):
        return EventWatcher(callback)

    def create_meter(self, sink, callback):
        return PeakMeter(sink.name + ".monitor", sink.channel_map, callback)


class EventWatcher(threading.Thread):
    """Runs `pactl subscribe` and calls callback(kind, facility, index)."""

    def __init__(self, callback):
        super().__init__(daemon=True, name="soundlock-events")
        self.callback = callback
        self._halt = threading.Event()
        self._proc = None

    def run(self):
        while not self._halt.is_set():
            try:
                self._proc = subprocess.Popen(["pactl", "subscribe"], env=_ENV,
                                              stdout=subprocess.PIPE,
                                              stderr=subprocess.DEVNULL, text=True)
                for line in self._proc.stdout:
                    ev = parse_event(line)
                    if ev:
                        self.callback(*ev)
                    if self._halt.is_set():
                        break
            except OSError:
                pass
            if not self._halt.is_set():
                # server restarted / not up yet: tell the engine and retry
                self.callback("change", "server", None)
                self._halt.wait(2.0)

    def stop(self):
        self._halt.set()
        if self._proc and self._proc.poll() is None:
            self._proc.terminate()


class PeakMeter(threading.Thread):
    """Reads the sink's monitor with parec and reports per-channel peaks.

    callback(peaks: list[float], dt: float) is called every block (~25 ms).
    """

    def __init__(self, source, channel_map, callback, rate=16000, block_ms=25):
        super().__init__(daemon=True, name="soundlock-meter")
        self.source = source
        self.channel_map = channel_map
        self.channels = max(1, len(channel_map))
        self.callback = callback
        self.rate = rate
        self.frames = rate * block_ms // 1000
        self._halt = threading.Event()
        self._proc = None

    def _cmd(self):
        cmd = ["parec", f"--device={self.source}", "--format=float32le",
               f"--rate={self.rate}", f"--channels={self.channels}",
               "--latency-msec=20", "--client-name=SoundLock",
               "--stream-name=Level meter",
               "--property=application.id=io.github.soundlock.SoundLock",
               "--property=media.role=filter"]
        if self.channel_map:
            cmd.append("--channel-map=" + ",".join(self.channel_map))
        return cmd

    def run(self):
        n = self.channels
        block = self.frames * n * 4
        dt = self.frames / self.rate
        swap = sys.byteorder == "big"
        while not self._halt.is_set():
            try:
                self._proc = subprocess.Popen(self._cmd(), env=_ENV,
                                              stdout=subprocess.PIPE,
                                              stderr=subprocess.DEVNULL, bufsize=0)
                out = self._proc.stdout
                buf = bytearray()
                while not self._halt.is_set():
                    chunk = out.read(block - len(buf))
                    if not chunk:
                        break
                    buf += chunk
                    if len(buf) < block:
                        continue
                    samples = array.array("f")
                    samples.frombytes(bytes(buf))
                    buf.clear()
                    if swap:
                        samples.byteswap()
                    peaks = []
                    for c in range(n):
                        ch = samples[c::n]
                        peaks.append(max(max(ch), -min(ch)))
                    self.callback(peaks, dt)
            except OSError:
                pass
            finally:
                self._kill()
            if not self._halt.is_set():
                self._halt.wait(1.0)  # device vanished or parec died: retry

    def _kill(self):
        p = self._proc
        if p and p.poll() is None:
            p.terminate()
            try:
                p.wait(1)
            except subprocess.TimeoutExpired:
                p.kill()

    def stop(self):
        self._halt.set()
        self._kill()
        if self.is_alive() and threading.current_thread() is not self:
            self.join(2)


def now():
    return time.monotonic()
