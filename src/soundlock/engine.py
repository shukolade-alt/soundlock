"""Glue between the meter, the limiter and the device volume.

Threads:
  * meter thread  -> _on_peaks()  (every ~25 ms while the monitor delivers audio)
  * event thread  -> _on_event()  (pactl subscribe)
  * worker thread -> device switching, user-volume detection, watchdog, saving
The UI thread only calls the public setters and snapshot().
"""

import threading
import time
from collections import deque

from soundlock.limiter import (
    Limiter, MODE_MASTER, PA_NORM, amp_to_db, amp_to_raw, db_to_amp, raw_to_amp,
)
from soundlock.pulse import PulseError, short_name

RECENT_S = 3.0  # how long we remember volumes we set ourselves
SAVE_EVERY_S = 2.0
POST_TAP_LAG_S = 0.3


def volumes_match(a, b):
    if not a or not b or len(a) != len(b):
        return False
    return all(abs(x - y) <= max(48, 0.004 * max(x, y)) for x, y in zip(a, b))


def volumes_differ_enough(target, applied):
    """Only call pactl when the change is audible (~0.2 dB) or we're returning
    exactly to the user's volume."""
    if len(target) != len(applied):
        return True
    return any(abs(t - a) > max(48, 0.0075 * max(t, a)) for t, a in zip(target, applied))


class Engine:
    def __init__(self, config, backend):
        self.cfg = config
        self.be = backend
        self._lock = threading.RLock()
        self._switch = threading.Lock()
        self._wake = threading.Event()
        self._flags = set()
        self._flags_lock = threading.Lock()
        self._running = False
        self._recent = deque(maxlen=128)
        self._gain_hist = deque(maxlen=64)
        self._dirty = False
        self._last_save = 0.0
        self._last_peak_t = 0.0
        self._last_watchdog = time.monotonic()
        self.listeners = []

        self.enabled = bool(config["enabled"])
        self.is_pipewire = False
        self.error = None
        self.sink = None
        self.dev = None
        self.limiter = None
        self.meter = None
        self.events = None
        self.worker = None
        self.user_raw = []
        self.applied_raw = []
        self.would_db = []
        self.out_db = []

    # ------------------------------------------------------------ lifecycle
    def start(self):
        self._running = True
        try:
            self.is_pipewire = "pipewire" in self.be.server_name().lower()
        except PulseError as e:
            self.error = str(e)
        self.events = self.be.subscribe(self._on_event)
        self.events.start()
        self.worker = threading.Thread(target=self._work, daemon=True,
                                       name="soundlock-worker")
        self.worker.start()
        self._request("default")

    def shutdown(self):
        self._running = False
        self._wake.set()
        if self.events:
            self.events.stop()
        meter, self.meter = self.meter, None
        if meter:
            meter.stop()
        with self._lock:
            try:
                self._restore()
            except PulseError:
                pass
            self._store_state()
        self.cfg.save()

    def _notify(self):
        for cb in list(self.listeners):
            try:
                cb()
            except Exception:  # never let the UI kill the engine
                pass

    def _set_error(self, err):
        self.error = str(err) if err else None
        self._notify()

    # ------------------------------------------------------------ worker
    def _request(self, flag):
        with self._flags_lock:
            self._flags.add(flag)
        self._wake.set()

    def _work(self):
        while self._running:
            self._wake.wait(0.1)
            if not self._running:
                break
            if self._wake.is_set():
                time.sleep(0.12)  # coalesce event bursts
                self._wake.clear()
                with self._flags_lock:
                    flags, self._flags = self._flags, set()
                try:
                    if "default" in flags:
                        self._check_default()
                    if "volume" in flags:
                        self._check_volume()
                    if self.error:
                        self._set_error(None)
                except PulseError as e:
                    self._set_error(e)
                    self._request("default")  # retry later
                    time.sleep(1.0)
            self._watchdog()
            self._maybe_save()

    def _on_event(self, kind, facility, index):
        if facility == "server" or (facility == "sink" and kind in ("new", "remove")):
            self._request("default")
        elif facility == "sink" and kind == "change":
            sink = self.sink
            if sink is not None and index == sink.index:
                self._request("volume")

    def _check_default(self):
        name = self.be.default_sink()
        sink = self.sink
        if name and (sink is None or sink.name != name):
            self.select_sink(name)
        elif not name and sink is not None:
            self.select_sink(None)

    def select_sink(self, name):
        with self._switch:
            meter, self.meter = self.meter, None
            if meter:
                meter.stop()
            with self._lock:
                if self.sink:
                    try:
                        self._restore()
                    except PulseError:
                        pass
                    self._store_state()
                self.sink = None
                self.limiter = None
            found = None
            if name:
                found = next((s for s in self.be.sinks() if s.name == name), None)
            if found is None:
                self._notify()
                return
            n = found.channels or 1
            if not found.channel_map:
                found.channel_map = ["mono"] if n == 1 else []
            vol = found.volume or self.be.get_volume(found.name)
            vol = (list(vol) + [vol[-1] if vol else PA_NORM] * n)[:n]
            dev = self.cfg.device(found.name)
            user = list(vol)
            # crash recovery: the device is still at a volume we lowered it to
            if (dev.get("user_raw") and dev.get("last_set")
                    and len(dev["user_raw"]) == n
                    and volumes_match(vol, dev["last_set"])
                    and not volumes_match(dev["user_raw"], dev["last_set"])):
                user = [int(v) for v in dev["user_raw"]]
            with self._lock:
                self.sink = found
                self.dev = dev
                self.user_raw = user
                self.applied_raw = list(vol)
                self._recent.clear()
                self._gain_hist.clear()
                cdb = dev.get("channel_db") or {}
                self.limiter = Limiter(
                    n, mode=dev.get("mode", MODE_MASTER),
                    master_db=float(dev.get("master_db", -12.0)),
                    channel_db=[float(cdb.get(ch, dev.get("master_db", -12.0)))
                                for ch in found.channel_map],
                    release_db_s=float(self.cfg["release_db_per_s"]),
                    hold_s=float(self.cfg["hold_ms"]) / 1000.0)
                self.would_db = [-120.0] * n
                self.out_db = [-120.0] * n
                if not volumes_match(user, vol):
                    self._set_volume(user)
                self._dirty = True
            self.meter = self.be.create_meter(found, self._on_peaks)
            self.meter.start()
        self._notify()

    def _check_volume(self):
        sink = self.sink
        if sink is None:
            return
        vol = self.be.get_volume(sink.name)
        with self._lock:
            if sink is not self.sink or len(vol) != len(self.applied_raw):
                return
            if volumes_match(vol, self.applied_raw):
                return
            t = time.monotonic()
            if any(volumes_match(vol, r) for ts, r in self._recent if t - ts < RECENT_S):
                return
            # someone else (the user) changed the volume
            if self.enabled and self.limiter:
                new_user = []
                for v, g, old in zip(vol, self.limiter.gr_db, self.user_raw):
                    if g > -0.05:
                        new_user.append(v)
                    else:
                        cap = max(old, PA_NORM)
                        new_user.append(min(cap, amp_to_raw(raw_to_amp(v) / db_to_amp(g))))
                self.user_raw = new_user
            else:
                self.user_raw = list(vol)
            self.applied_raw = list(vol)
            self._dirty = True
        self._notify()

    def _watchdog(self):
        """Keep releasing (and the meters falling) while no audio arrives."""
        t = time.monotonic()
        dt, self._last_watchdog = t - self._last_watchdog, t
        if self.sink is None or t - self._last_peak_t < 0.3:
            return
        with self._lock:
            if self.sink is not None:
                try:
                    self._process([0.0] * len(self.user_raw), min(dt, 0.5))
                except PulseError as e:
                    self.error = str(e)

    def _maybe_save(self):
        t = time.monotonic()
        if self._dirty and t - self._last_save > SAVE_EVERY_S:
            with self._lock:
                self._store_state()
                self._dirty = False
            self._last_save = t
            try:
                self.cfg.save()
            except OSError:
                pass

    # ------------------------------------------------------------ audio path
    def _tap_post(self):
        tap = self.cfg["tap"]
        if tap == "pre":
            return False
        if tap == "post":
            return True
        # auto: PipeWire monitors are taken before the device volume; PulseAudio
        # monitors include software volume but not hardware volume.
        return not self.is_pipewire and not (self.sink and self.sink.hw_volume)

    def _on_peaks(self, peaks, dt):
        with self._lock:
            if self.sink is None or len(peaks) != len(self.user_raw):
                return
            self._last_peak_t = time.monotonic()
            try:
                self._process(peaks, dt)
            except PulseError as e:
                self.error = str(e)

    def _process(self, peaks, dt):
        user_amp = [raw_to_amp(r) for r in self.user_raw]
        if self._tap_post():
            # The monitor lags behind our volume changes, so the audio we're looking
            # at may still have been rendered at a higher volume. Dividing by the
            # highest volume of the last POST_TAP_LAG_S avoids over-reducing.
            t = time.monotonic()
            gains = [raw_to_amp(r) for r in self.applied_raw]
            for ts, raws in self._gain_hist:
                if t - ts < POST_TAP_LAG_S:
                    gains = [max(g, raw_to_amp(r)) for g, r in zip(gains, raws)]
            pre = [p / a if a > 1e-9 else 0.0 for p, a in zip(peaks, gains)]
        else:
            pre = peaks
        n = len(user_amp)
        if self.enabled and self.limiter:
            gr = self.limiter.process(pre, user_amp, dt)
        else:
            gr = [0.0] * n
        would = [p * g for p, g in zip(pre, user_amp)]
        self.would_db = [amp_to_db(w) for w in would]
        self.out_db = [amp_to_db(w * db_to_amp(g)) for w, g in zip(would, gr)]
        if not self.enabled:
            return
        target = [u if g > -0.01 else amp_to_raw(ua * db_to_amp(g))
                  for u, ua, g in zip(self.user_raw, user_amp, gr)]
        if volumes_differ_enough(target, self.applied_raw) or (
                target == self.user_raw and self.applied_raw != self.user_raw):
            self._set_volume(target)

    def _set_volume(self, raws):
        self.be.set_volume(self.sink.name, raws)
        t = time.monotonic()
        # the old volume was in effect until now (for the post-volume tap)
        self._gain_hist.append((t, tuple(self.applied_raw)))
        self.applied_raw = list(raws)
        self._recent.append((t, tuple(raws)))
        self._dirty = True

    def _restore(self):
        if self.sink is not None and self.applied_raw != self.user_raw:
            self._set_volume(self.user_raw)
        if self.limiter:
            self.limiter.reset()

    def _store_state(self):
        if self.dev is not None and self.sink is not None:
            self.dev["user_raw"] = list(self.user_raw)
            self.dev["last_set"] = list(self.applied_raw)

    # ------------------------------------------------------------ UI API
    def set_enabled(self, enabled):
        with self._lock:
            self.enabled = bool(enabled)
            self.cfg["enabled"] = self.enabled
            if not self.enabled:
                try:
                    self._restore()
                except PulseError as e:
                    self.error = str(e)
            self._dirty = True
        self._notify()

    def set_limit(self, channel, db):
        """channel=None sets every channel (or the master limit)."""
        db = max(-60.0, min(0.0, float(db)))
        with self._lock:
            lim, dev, sink = self.limiter, self.dev, self.sink
            if lim is None:
                return
            if lim.mode == MODE_MASTER:
                lim.master_db = db
                dev["master_db"] = db
            else:
                idx = range(lim.channels) if channel is None else [channel]
                for i in idx:
                    lim.channel_db[i] = db
                    dev["channel_db"][sink.channel_map[i]] = db
            self._dirty = True

    def set_mode(self, mode):
        with self._lock:
            if self.limiter is None:
                return
            if mode != MODE_MASTER and not self.dev["channel_db"]:
                # first switch to per-channel: start from the master limit
                self.limiter.channel_db = [self.limiter.master_db] * self.limiter.channels
                for ch in self.sink.channel_map:
                    self.dev["channel_db"][ch] = self.limiter.master_db
            self.limiter.set_mode(mode)
            self.dev["mode"] = mode
            self._dirty = True
        self._notify()

    def reset_limits(self):
        from soundlock.config import DEFAULT_LIMIT_DB
        with self._lock:
            if self.limiter is None:
                return
            self.limiter.master_db = DEFAULT_LIMIT_DB
            self.limiter.channel_db = [DEFAULT_LIMIT_DB] * self.limiter.channels
            self.dev["master_db"] = DEFAULT_LIMIT_DB
            self.dev["channel_db"] = {}
            self._dirty = True
        self._notify()

    def set_timing(self, release_db_s=None, hold_ms=None):
        with self._lock:
            if release_db_s is not None:
                self.cfg["release_db_per_s"] = float(release_db_s)
                if self.limiter:
                    self.limiter.release_db_s = float(release_db_s)
            if hold_ms is not None:
                self.cfg["hold_ms"] = int(hold_ms)
                if self.limiter:
                    self.limiter.hold_s = int(hold_ms) / 1000.0
            self._dirty = True

    def set_tap(self, tap):
        with self._lock:
            self.cfg["tap"] = tap
            self._dirty = True

    def snapshot(self):
        with self._lock:
            sink, lim = self.sink, self.limiter
            return {
                "enabled": self.enabled,
                "error": self.error,
                "device": (sink.description or sink.name) if sink else None,
                "channels": [short_name(c) for c in sink.channel_map] if sink else [],
                "would_db": list(self.would_db),
                "out_db": list(self.out_db),
                "gr_db": list(lim.gr_db) if lim and self.enabled else [0.0] * len(self.out_db),
                "limits_db": lim.limits_db() if lim else [],
                "mode": lim.mode if lim else MODE_MASTER,
                "user_pct": [round(100 * r / PA_NORM) for r in self.user_raw],
                "applied_pct": [round(100 * r / PA_NORM) for r in self.applied_raw],
            }
