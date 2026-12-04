"""Pure gain-riding logic (no I/O) so it can be unit tested.

Volumes use PulseAudio "raw" units: 65536 == 100 % == 0 dB. PulseAudio's volume
curve is cubic, so amplitude = (raw / 65536) ** 3.
"""

import math

PA_NORM = 65536
PA_MAX = int(PA_NORM * 1.5)  # never push a device above 150 %

SILENCE_AMP = 1e-4  # -80 dBFS: treat as silence, never limit on it
MIN_GR_DB = -60.0  # deepest reduction we'll ever apply
DB_FLOOR = -120.0


def raw_to_amp(raw):
    return (max(raw, 0) / PA_NORM) ** 3


def amp_to_raw(amp):
    return int(round(min(PA_MAX, PA_NORM * max(amp, 0.0) ** (1.0 / 3.0))))


def db_to_amp(db):
    return 10.0 ** (db / 20.0)


def amp_to_db(amp):
    return 20.0 * math.log10(amp) if amp > 1e-6 else DB_FLOOR


MODE_CHANNEL = "channel"
MODE_MASTER = "master"


class Limiter:
    """Decides how much to reduce each channel.

    process() gets the per-channel peak of the signal *before* the device volume
    and the user's desired per-channel gain, and returns the gain reduction in dB
    (<= 0) for each channel. Attack is instant; after `hold_s` the reduction is
    released at `release_db_s` dB per second.
    """

    def __init__(self, channels, mode=MODE_MASTER, master_db=-12.0,
                 channel_db=None, release_db_s=8.0, hold_s=0.4):
        self.channels = channels
        self.mode = mode
        self.master_db = master_db
        self.channel_db = list(channel_db) if channel_db else [master_db] * channels
        self.release_db_s = release_db_s
        self.hold_s = hold_s
        self.gr_db = [0.0] * channels
        self._hold = [0.0] * channels

    def set_mode(self, mode):
        if mode == MODE_MASTER and self.mode != MODE_MASTER:
            deepest = min(self.gr_db)
            self.gr_db = [deepest] * self.channels
            self._hold = [max(self._hold)] * self.channels
        self.mode = mode

    def reset(self):
        self.gr_db = [0.0] * self.channels
        self._hold = [0.0] * self.channels

    def limits_db(self):
        if self.mode == MODE_MASTER:
            return [self.master_db] * self.channels
        return list(self.channel_db)

    def needed_db(self, peaks, user_gains):
        """Reduction needed right now to keep each channel under its limit."""
        would = [p * g for p, g in zip(peaks, user_gains)]
        if self.mode == MODE_MASTER:
            loudest = max(would) if would else 0.0
            if loudest <= SILENCE_AMP:
                need = 0.0
            else:
                need = min(0.0, self.master_db - amp_to_db(loudest))
            return [max(MIN_GR_DB, need)] * self.channels
        out = []
        for w, lim in zip(would, self.channel_db):
            need = 0.0 if w <= SILENCE_AMP else min(0.0, lim - amp_to_db(w))
            out.append(max(MIN_GR_DB, need))
        return out

    def process(self, peaks, user_gains, dt):
        need = self.needed_db(peaks, user_gains)
        for i in range(self.channels):
            if need[i] < self.gr_db[i] - 1e-9:
                # attack: clamp down immediately
                self.gr_db[i] = need[i]
                self._hold[i] = self.hold_s
            else:
                release_t = dt
                if self._hold[i] > 0.0:
                    release_t = dt - self._hold[i]  # part of this block after hold ends
                    self._hold[i] = max(0.0, self._hold[i] - dt)
                if release_t > 1e-6:
                    self.gr_db[i] = min(need[i], self.gr_db[i] + self.release_db_s * release_t)
        return list(self.gr_db)
