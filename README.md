# SoundLock for Linux

An output level limiter for Linux desktops, modelled on the Windows tool
"Sound Lock" (an independent reimplementation, not affiliated with 3appes).

Set a limit by dragging the orange line. When something you play goes over it
(explosions in a film, a loud ad) SoundLock turns the device volume down right
away and brings it back up smoothly when the loud part is over.

* Draggable limit, live meters (grey = what would have played, green/yellow = what is played)
* **Master** mode (one limit, keeps the balance) or **Per channel** mode (one limit per
  channel, up to any channel count; Shift-drag moves all)
* A separate limit for every output device; it follows whatever output is the default
* Tray icon with on/off, start at login, start hidden
* Puts your volume back when you switch it off, quit, change device, or after a crash
* Works with PipeWire (Ubuntu 22.10+, Fedora, Debian 12+) and PulseAudio. No plugins,
  no audio routing changes: it only reads the output monitor and sets the volume.

## Install (friends)

### From your APT repo

```sh
echo "deb [trusted=yes] https://shukolade-alt.github.io/soundlock ./" | sudo tee /etc/apt/sources.list.d/soundlock.list
sudo apt-get update
sudo apt-get install soundlock
```

Updates then arrive with normal `sudo apt upgrade`.

### Or just the file

```sh
sudo apt install ./soundlock_1.0.0_all.deb
```

Then start **SoundLock** from the app menu. On GNOME the tray icon needs the
AppIndicator extension (preinstalled on Ubuntu). Without a tray, closing the window quits the app.

## Build

Needs only Python 3 (works on Windows/macOS/Linux, no dpkg required):

```sh
python3 packaging/build_deb.py        # -> dist/soundlock_<version>_all.deb
python3 packaging/make_apt_repo.py    # -> repo/  (static APT repository)
```

### Releasing an update

1. Bump `__version__` in `src/soundlock/__init__.py`
2. Commit and push to `main`
3. `bash packaging/publish.sh`: rebuilds the .deb and the repo and pushes them to the
   `gh-pages` branch. Friends get the update with `sudo apt upgrade`.

### Hosting the APT repo on GitHub Pages

1. Create a public repo, e.g. `soundlock`, and push the contents of `repo/` to a
   `gh-pages` branch (this is already set up; see "Releasing an update" below).
2. Friends use `https://shukolade-alt.github.io/soundlock` in the line above.

`[trusted=yes]` skips signature checks. That's fine for friends, but anyone who can
change your Pages site could push them a package. To sign instead:

```sh
gpg --quick-gen-key "SoundLock repo" default default never
python3 packaging/make_apt_repo.py --sign "SoundLock repo"
```

and friends install the key instead of using `trusted=yes`:

```sh
curl -fsSL https://shukolade-alt.github.io/soundlock/soundlock.asc | sudo gpg --dearmor -o /usr/share/keyrings/soundlock.gpg
echo "deb [signed-by=/usr/share/keyrings/soundlock.gpg] https://shukolade-alt.github.io/soundlock ./" | sudo tee /etc/apt/sources.list.d/soundlock.list
```

## Run from source

```sh
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-3.0 pulseaudio-utils gir1.2-ayatanaappindicator3-0.1
./bin/soundlock
```

## Tests

```sh
python3 -m unittest discover tests         # logic, parsing, engine against a fake sound server
bash tests/e2e_pulse.sh                    # real sound server, installed package, silent null sink
```

## How it works

`parec` records the default output's monitor at 16 kHz in 25 ms blocks, and each
block's per-channel peak goes into the limiter. If the peak × your volume would
exceed the limit, the device volume is lowered at once (`pactl set-sink-volume`).
After a hold time it rises again at the release speed (dB/s). Volume changes
you make yourself are recognised and become the new volume to return to.

Volume control lags slightly (about 25–50 ms), the same as the Windows original. The very start
of a sudden bang can get through. If you need a sample-accurate brick-wall
limiter instead, use a PipeWire filter-chain with a look-ahead limiter.

"Level measured" in the settings: PipeWire measures the monitor before the device
volume and PulseAudio (software volume) after it. Auto-detect picks the right one.
Change it only if the meters don't move when you change the volume slider
(they should).

Settings live in `~/.config/soundlock/config.json`.
