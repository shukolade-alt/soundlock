import os
import sys
import tempfile
import threading
import time
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))

from soundlock import engine as engmod  # noqa: E402
from soundlock.config import Config  # noqa: E402
from soundlock.engine import Engine  # noqa: E402
from soundlock.limiter import (  # noqa: E402
    MODE_CHANNEL, MODE_MASTER, PA_NORM, Limiter, amp_to_db, amp_to_raw, db_to_amp, raw_to_amp,
)
from soundlock.pulse import parse_event, parse_sinks, parse_volume  # noqa: E402

LIST_SINKS = """Sink #56
\tState: RUNNING
\tName: alsa_output.pci-0000_00_1f.3.analog-stereo
\tDescription: Built-in Audio Analog Stereo
\tDriver: PipeWire
\tSample Specification: s32le 2ch 48000Hz
\tChannel Map: front-left,front-right
\tOwner Module: 4294967295
\tMute: no
\tVolume: front-left: 26214 /  40% / -23.88 dB,   front-right: 32768 /  50% / -18.06 dB
\t        balance 0.20
\tBase Volume: 65536 / 100% / 0.00 dB
\tMonitor Source: alsa_output.pci-0000_00_1f.3.analog-stereo.monitor
\tFlags: HARDWARE HW_MUTE_CTRL HW_VOLUME_CTRL DECIBEL_VOLUME LATENCY
\tProperties:
\t\tnode.description = "Built-in Audio Analog Stereo"
\t\tdevice.description = "Built-in Audio"

Sink #60
\tName: bluez_output.AA_BB.1
\tDescription: Headphones
\tChannel Map: mono
\tFlags: DECIBEL_VOLUME LATENCY
\tVolume: mono: 65536 / 100% / 0.00 dB
"""


class TestMath(unittest.TestCase):
    def test_roundtrip(self):
        for raw in (0, 1000, 32768, 65536, 90000):
            self.assertLessEqual(abs(amp_to_raw(raw_to_amp(raw)) - raw), 1)
        self.assertAlmostEqual(raw_to_amp(PA_NORM), 1.0)
        self.assertAlmostEqual(amp_to_db(db_to_amp(-12.0)), -12.0)
        # PA volume is cubic: 50 % ~= -18 dB
        self.assertAlmostEqual(amp_to_db(raw_to_amp(32768)), -18.06, places=1)


class TestLimiter(unittest.TestCase):
    def test_no_reduction_below_limit(self):
        lim = Limiter(2, master_db=-12)
        gr = lim.process([0.1, 0.1], [1.0, 1.0], 0.025)  # -20 dB
        self.assertEqual(gr, [0.0, 0.0])

    def test_instant_attack_master_keeps_balance(self):
        lim = Limiter(2, master_db=-12)
        gr = lim.process([1.0, 0.1], [1.0, 1.0], 0.025)  # left at 0 dB
        self.assertAlmostEqual(gr[0], -12.0, places=6)
        self.assertEqual(gr[0], gr[1])

    def test_user_volume_counts(self):
        lim = Limiter(1, master_db=-12)
        # full-scale signal at 50 % volume (-18 dB) never needs limiting
        self.assertEqual(lim.process([1.0], [raw_to_amp(32768)], 0.025), [0.0])

    def test_hold_then_release(self):
        lim = Limiter(1, master_db=-12, release_db_s=10, hold_s=0.1)
        lim.process([1.0], [1.0], 0.025)
        self.assertAlmostEqual(lim.gr_db[0], -12.0)
        for _ in range(4):  # 0.1 s of silence: still holding
            lim.process([0.0], [1.0], 0.025)
        self.assertAlmostEqual(lim.gr_db[0], -12.0)
        for _ in range(20):  # 0.5 s release at 10 dB/s
            lim.process([0.0], [1.0], 0.025)
        self.assertAlmostEqual(lim.gr_db[0], -7.0, places=5)
        for _ in range(100):
            lim.process([0.0], [1.0], 0.025)
        self.assertEqual(lim.gr_db[0], 0.0)

    def test_release_stops_at_needed(self):
        lim = Limiter(1, master_db=-12, release_db_s=100, hold_s=0)
        lim.process([1.0], [1.0], 0.025)
        for _ in range(50):
            lim.process([db_to_amp(-6)], [1.0], 0.025)  # still needs -6
        self.assertAlmostEqual(lim.gr_db[0], -6.0, places=5)

    def test_per_channel(self):
        lim = Limiter(2, mode=MODE_CHANNEL, channel_db=[-6, -20])
        gr = lim.process([1.0, 1.0], [1.0, 1.0], 0.025)
        self.assertAlmostEqual(gr[0], -6)
        self.assertAlmostEqual(gr[1], -20)
        lim.set_mode(MODE_MASTER)
        self.assertEqual(lim.gr_db, [-20, -20])

    def test_silence_ignored(self):
        lim = Limiter(1, master_db=-60)
        self.assertEqual(lim.process([1e-5], [1.0], 0.025), [0.0])


class TestParsing(unittest.TestCase):
    def test_sinks(self):
        sinks = parse_sinks(LIST_SINKS)
        self.assertEqual(len(sinks), 2)
        s = sinks[0]
        self.assertEqual(s.index, 56)
        self.assertEqual(s.name, "alsa_output.pci-0000_00_1f.3.analog-stereo")
        self.assertEqual(s.description, "Built-in Audio Analog Stereo")
        self.assertEqual(s.channel_map, ["front-left", "front-right"])
        self.assertEqual(s.volume, [26214, 32768])
        self.assertTrue(s.hw_volume)
        self.assertEqual(sinks[1].channel_map, ["mono"])
        self.assertFalse(sinks[1].hw_volume)

    def test_volume(self):
        out = ("Volume: front-left: 45875 /  70% / -9.29 dB,   front-right: 45875 /  70% / -9.29 dB\n"
               "        balance 0.00\n")
        self.assertEqual(parse_volume(out), [45875, 45875])
        self.assertEqual(parse_volume("Volume: aux0: 100 /   0% / -inf dB"), [100])

    def test_event(self):
        self.assertEqual(parse_event("Event 'change' on sink #56\n"), ("change", "sink", 56))
        self.assertEqual(parse_event("Event 'change' on server"), ("change", "server", None))
        self.assertEqual(parse_event("Event 'new' on sink-input #12"), ("new", "sink-input", 12))
        self.assertIsNone(parse_event("garbage"))


# ---------------------------------------------------------------- engine
class FakeMeter:
    def __init__(self, cb):
        self.cb = cb

    def start(self):
        pass

    def stop(self):
        pass


class FakeEvents:
    def start(self):
        pass

    def stop(self):
        pass


class FakeBackend:
    """Simulated sound server with one stereo sink."""

    def __init__(self, vol=(65536, 65536), pipewire=True):
        self.sinks_ = parse_sinks(LIST_SINKS)
        self.default = self.sinks_[0].name
        self.vol = {s.name: list(s.volume) for s in self.sinks_}
        self.vol[self.default] = list(vol)
        self.pipewire = pipewire
        self.sets = []
        self.meter = None
        self.event_cb = None

    def server_name(self):
        return "PulseAudio (on PipeWire 1.0.5)" if self.pipewire else "pulseaudio"

    def default_sink(self):
        return self.default

    def sinks(self):
        out = parse_sinks(LIST_SINKS)
        for s in out:
            s.volume = list(self.vol[s.name])
        return out

    def get_volume(self, name):
        return list(self.vol[name])

    def set_volume(self, name, raws):
        self.vol[name] = list(raws)
        self.sets.append(list(raws))

    def subscribe(self, cb):
        self.event_cb = cb
        return FakeEvents()

    def create_meter(self, sink, cb):
        self.meter = FakeMeter(cb)
        return self.meter


class TestEngine(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.cfg = Config(os.path.join(self.tmp, "config.json"))

    def make(self, **kw):
        be = FakeBackend(**kw)
        eng = Engine(self.cfg, be)
        eng.is_pipewire = be.pipewire
        eng.select_sink(be.default)
        return eng, be

    def test_limits_and_restores(self):
        eng, be = self.make()
        sink = be.default
        eng.set_limit(None, -12)
        be.meter.cb([1.0, 1.0], 0.025)  # 0 dBFS at 100 % volume
        expected = amp_to_raw(db_to_amp(-12))
        self.assertEqual(be.vol[sink], [expected, expected])
        snap = eng.snapshot()
        self.assertAlmostEqual(snap["out_db"][0], -12.0, places=4)
        self.assertAlmostEqual(snap["would_db"][0], 0.0, places=4)
        # turning it off puts the user's volume back
        eng.set_enabled(False)
        self.assertEqual(be.vol[sink], [65536, 65536])

    def test_releases_back_to_user_volume(self):
        eng, be = self.make()
        eng.set_limit(None, -12)
        eng.set_timing(release_db_s=40, hold_ms=0)
        be.meter.cb([1.0, 1.0], 0.025)
        for _ in range(40):  # 1 s of silence
            be.meter.cb([0.0, 0.0], 0.025)
        self.assertEqual(be.vol[be.default], [65536, 65536])

    def test_user_volume_change_detected(self):
        eng, be = self.make()
        eng.set_limit(None, -12)
        be.meter.cb([1.0, 1.0], 0.025)
        # user lowers volume to 40 % while we're limiting
        be.vol[be.default] = [26214, 26214]
        eng._check_volume()
        self.assertNotEqual(eng.user_raw, [65536, 65536])
        # our own change is not mistaken for the user's
        eng2, be2 = self.make()
        eng2.set_limit(None, -12)
        be2.meter.cb([1.0, 1.0], 0.025)
        eng2._check_volume()
        self.assertEqual(eng2.user_raw, [65536, 65536])

    def test_user_volume_change_when_off(self):
        eng, be = self.make()
        eng.set_enabled(False)
        be.vol[be.default] = [30000, 30000]
        eng._check_volume()
        self.assertEqual(eng.user_raw, [30000, 30000])

    def test_crash_recovery(self):
        eng, be = self.make()
        eng.set_limit(None, -12)
        be.meter.cb([1.0, 1.0], 0.025)
        lowered = list(be.vol[be.default])
        eng._store_state()
        self.cfg.save()
        # "crash": new engine, device still at the lowered volume
        cfg2 = Config(self.cfg.path)
        be2 = FakeBackend(vol=lowered)
        eng2 = Engine(cfg2, be2)
        eng2.select_sink(be2.default)
        self.assertEqual(eng2.user_raw, [65536, 65536])
        self.assertEqual(be2.vol[be2.default], [65536, 65536])

    def test_post_tap_pulseaudio_software_volume(self):
        eng, be = self.make(pipewire=False)
        eng.sink.hw_volume = False
        eng.set_limit(None, -12)
        be.meter.cb([1.0, 1.0], 0.025)
        first = list(be.vol[be.default])
        # monitor now sees the reduced signal (-12 dB); must hold, not release
        eng.set_timing(hold_ms=0)
        be.meter.cb([db_to_amp(-12)] * 2, 0.025)
        self.assertEqual(be.vol[be.default], first)

    def test_device_switch_restores_old_device(self):
        eng, be = self.make()
        eng.set_limit(None, -12)
        be.meter.cb([1.0, 1.0], 0.025)
        old = be.default
        be.default = be.sinks_[1].name
        eng._check_default()
        self.assertEqual(be.vol[old], [65536, 65536])
        self.assertEqual(eng.sink.name, be.default)
        self.assertEqual(eng.snapshot()["channels"], ["M"])

    def test_per_device_limits_persist(self):
        eng, be = self.make()
        eng.set_limit(None, -20)
        be.default = be.sinks_[1].name
        eng._check_default()
        self.assertEqual(eng.snapshot()["limits_db"], [-12.0])
        be.default = be.sinks_[0].name
        eng._check_default()
        self.assertEqual(eng.snapshot()["limits_db"], [-20.0, -20.0])

    def test_per_channel_mode(self):
        eng, be = self.make()
        eng.set_mode(MODE_CHANNEL)
        eng.set_limit(0, -6)
        eng.set_limit(1, -18)
        be.meter.cb([1.0, 1.0], 0.025)
        self.assertEqual(be.vol[be.default],
                         [amp_to_raw(db_to_amp(-6)), amp_to_raw(db_to_amp(-18))])

    def test_threads_start_and_stop(self):
        eng, be = self.make()
        eng.start()
        time.sleep(0.4)
        eng.shutdown()
        self.assertFalse(eng.worker.is_alive() and eng._running)


if __name__ == "__main__":
    unittest.main()
