#!/bin/bash
# End-to-end test of the *installed* soundlock against the running sound server
# (PulseAudio or PipeWire). Uses a silent null sink, so nothing is heard.
# Needs: soundlock installed, Xvfb (apt install xvfb), python3.
set -u
export LC_ALL=C GDK_BACKEND=x11
unset WAYLAND_DISPLAY
T=$(mktemp -d)
export XDG_CONFIG_HOME=$T/config
mkdir -p $XDG_CONFIG_HOME/soundlock
vol() { pactl get-sink-volume sltest | head -1 | grep -o '[0-9]*%' | head -1; }
pct() { vol | tr -d '%'; }
FAIL=0
check() { if eval "$2"; then echo "ok   - $1"; else echo "FAIL - $1 (volume $(vol))"; FAIL=1; fi; }

OLD_DEFAULT=$(pactl get-default-sink)
MOD=$(pactl load-module module-null-sink sink_name=sltest sink_properties=device.description=SoundLockTest)
trap 'kill $XV 2>/dev/null; pactl unload-module $MOD; pactl set-default-sink "$OLD_DEFAULT"; rm -rf $T' EXIT
pactl set-default-sink sltest
pactl set-sink-volume sltest 100%
cat > $XDG_CONFIG_HOME/soundlock/config.json <<EOF
{"enabled": true, "release_db_per_s": 8, "hold_ms": 400,
 "devices": {"sltest": {"mode": "master", "master_db": -12}}}
EOF
python3 - "$T/tone.raw" <<'EOF'
import math, struct, sys
sr = 44100
with open(sys.argv[1], "wb") as f:
    f.write(b"".join(struct.pack("<ff", s, s) for s in
                     (0.98 * math.sin(2 * math.pi * 440 * i / sr) for i in range(sr * 3))))
EOF
Xvfb :91 -screen 0 640x520x24 >/dev/null 2>&1 & XV=$!
export DISPLAY=:91
sleep 1
soundlock > $T/app.log 2>&1 & APP=$!
sleep 2
pacat --device=sltest --format=float32le --rate=44100 --channels=2 $T/tone.raw & PLAY=$!
sleep 1
check "limits a 0 dBFS tone to about -12 dB (~63%)" '[ $(pct) -ge 58 ] && [ $(pct) -le 68 ]'
wait $PLAY
sleep 3.5
check "releases back to 100% after the tone" '[ $(pct) -eq 100 ]'
pactl set-sink-volume sltest 70%
sleep 1
check "respects a manual volume change" '[ $(pct) -eq 70 ]'
pactl set-sink-volume sltest 100%
sleep 0.5
pacat --device=sltest --format=float32le --rate=44100 --channels=2 $T/tone.raw & PLAY=$!
sleep 1
kill -TERM $APP; wait $APP
check "restores the volume when quitting mid-limit" '[ $(pct) -eq 100 ]'
kill $PLAY 2>/dev/null
exit $FAIL
