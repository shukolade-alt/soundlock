"""Settings stored in $XDG_CONFIG_HOME/soundlock/config.json."""

import json
import os
import threading

from soundlock.limiter import MODE_MASTER

DEFAULT_LIMIT_DB = -12.0

DEFAULTS = {
    "enabled": True,
    "release_db_per_s": 8.0,
    "hold_ms": 400,
    "tap": "auto",  # where the monitor is measured: auto | pre | post (device volume)
    "start_hidden": False,
    "devices": {},
}

DEVICE_DEFAULTS = {
    "mode": MODE_MASTER,
    "master_db": DEFAULT_LIMIT_DB,
    "channel_db": {},
    # crash recovery: the user's own volume and what we last set
    "user_raw": None,
    "last_set": None,
}


def config_dir():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "soundlock")


class Config:
    def __init__(self, path=None):
        self.path = path or os.path.join(config_dir(), "config.json")
        self._lock = threading.RLock()
        self.data = json.loads(json.dumps(DEFAULTS))
        self.load()

    def load(self):
        try:
            with open(self.path, encoding="utf-8") as f:
                loaded = json.load(f)
            if isinstance(loaded, dict):
                self.data.update(loaded)
        except (OSError, ValueError):
            pass

    def save(self):
        with self._lock:
            os.makedirs(os.path.dirname(self.path), exist_ok=True)
            tmp = self.path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(self.data, f, indent=2)
            os.replace(tmp, self.path)

    def __getitem__(self, key):
        return self.data.get(key, DEFAULTS.get(key))

    def __setitem__(self, key, value):
        with self._lock:
            self.data[key] = value

    def device(self, sink_name):
        """Mutable per-device settings dict (created on first use)."""
        with self._lock:
            devs = self.data.setdefault("devices", {})
            dev = devs.setdefault(sink_name, {})
            for k, v in DEVICE_DEFAULTS.items():
                dev.setdefault(k, json.loads(json.dumps(v)))
            return dev


# --- start at login -------------------------------------------------------

AUTOSTART_ENTRY = """[Desktop Entry]
Type=Application
Name=SoundLock
Comment=Output level limiter
Exec=soundlock --hidden
Icon=soundlock
Terminal=false
X-GNOME-Autostart-enabled=true
"""


def autostart_path():
    base = os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config")
    return os.path.join(base, "autostart", "soundlock.desktop")


def autostart_enabled():
    return os.path.exists(autostart_path())


def set_autostart(enabled):
    path = autostart_path()
    if enabled:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(AUTOSTART_ENTRY)
    elif os.path.exists(path):
        os.remove(path)
