#!/usr/bin/env python3
"""Build dist/soundlock_<version>_all.deb.

Pure Python (no dpkg-deb needed), so it works on Linux, macOS and Windows.
Usage:  python3 packaging/build_deb.py
"""

import gzip
import hashlib
import io
import os
import re
import sys
import tarfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PKG = "soundlock"

# Edit this before you hand the package out.
MAINTAINER = "shukolade <shukolade@gmail.com>"

DEPENDS = ("python3 (>= 3.8), python3-gi, python3-gi-cairo, gir1.2-gtk-3.0, "
           "pulseaudio-utils")
RECOMMENDS = "gir1.2-ayatanaappindicator3-0.1"

DESCRIPTION = """\
Output level limiter for PulseAudio / PipeWire
 SoundLock watches what your computer plays and turns the output volume down
 the moment a loud scene goes over the limit you set, then brings it back up
 smoothly. Handy for watching films at night without waking the neighbours.
 .
 Features: draggable limit, per-channel or master limiting, a separate limit
 for every output device, tray icon, start at login."""

POSTINST = """#!/bin/sh
set -e
if command -v py3compile >/dev/null 2>&1; then
    py3compile -p soundlock || true
fi
exit 0
"""

PRERM = """#!/bin/sh
set -e
if command -v py3clean >/dev/null 2>&1; then
    py3clean -p soundlock || true
else
    find /usr/lib/python3/dist-packages/soundlock -name __pycache__ -type d -exec rm -rf {} + 2>/dev/null || true
fi
exit 0
"""

COPYRIGHT = """Format: https://www.debian.org/doc/packaging-manuals/copyright-format/1.0/
Upstream-Name: soundlock

Files: *
License: MIT
 Permission is hereby granted, free of charge, to any person obtaining a copy
 of this software and associated documentation files (the "Software"), to deal
 in the Software without restriction, including without limitation the rights
 to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
 copies of the Software, and to permit persons to whom the Software is
 furnished to do so, subject to the following conditions:
 .
 The above copyright notice and this permission notice shall be included in
 all copies or substantial portions of the Software.
 .
 THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND.
"""


def version():
    text = open(os.path.join(ROOT, "src", PKG, "__init__.py"), encoding="utf-8").read()
    return re.search(r'__version__ = "([^"]+)"', text).group(1)


def read_text(path):
    # normalise line endings in case the tree was checked out on Windows
    with open(path, "rb") as f:
        return f.read().replace(b"\r\n", b"\n")


def payload():
    """[(install path, bytes, mode)]"""
    files = []
    src = os.path.join(ROOT, "src", PKG)
    for name in sorted(os.listdir(src)):
        if name.endswith(".py"):
            files.append((f"usr/lib/python3/dist-packages/{PKG}/{name}",
                          read_text(os.path.join(src, name)), 0o644))
    files.append((f"usr/bin/{PKG}", read_text(os.path.join(ROOT, "bin", PKG)), 0o755))
    files.append((f"usr/share/applications/{PKG}.desktop",
                  read_text(os.path.join(ROOT, "data", f"{PKG}.desktop")), 0o644))
    for icon in ("soundlock.svg", "soundlock-off.svg"):
        files.append((f"usr/share/icons/hicolor/scalable/apps/{icon}",
                      read_text(os.path.join(ROOT, "data", "icons", icon)), 0o644))
    files.append((f"usr/share/doc/{PKG}/copyright", COPYRIGHT.encode(), 0o644))
    readme = os.path.join(ROOT, "README.md")
    if os.path.exists(readme):
        files.append((f"usr/share/doc/{PKG}/README.md", read_text(readme), 0o644))
    return files


def make_tar(entries, mtime):
    """entries: [(path, bytes or None for dir, mode)] -> gzipped tar bytes"""
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.GNU_FORMAT) as tar:
        for path, data, mode in entries:
            info = tarfile.TarInfo("./" + path if path else ".")
            info.uid = info.gid = 0
            info.uname = info.gname = "root"
            info.mtime = mtime
            info.mode = mode
            if data is None:
                info.type = tarfile.DIRTYPE
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    out = io.BytesIO()
    with gzip.GzipFile(fileobj=out, mode="wb", mtime=mtime) as gz:
        gz.write(raw.getvalue())
    return out.getvalue()


def with_dirs(files):
    dirs = set()
    for path, _, _ in files:
        parts = path.split("/")[:-1]
        for i in range(1, len(parts) + 1):
            dirs.add("/".join(parts[:i]))
    entries = [("", None, 0o755)]
    entries += [(d, None, 0o755) for d in sorted(dirs)]
    entries += sorted(files)
    return entries


def ar_member(name, data, mtime):
    header = (f"{name:<16}{mtime:<12}{0:<6}{0:<6}{'100644':<8}{len(data):<10}`\n").encode()
    assert len(header) == 60
    return header + data + (b"\n" if len(data) % 2 else b"")


def build():
    ver = version()
    mtime = int(os.environ.get("SOURCE_DATE_EPOCH", time.time()))
    files = payload()
    installed_kb = (sum(len(d) for _, d, _ in files) + 1023) // 1024 + 4

    control = (
        f"Package: {PKG}\n"
        f"Version: {ver}\n"
        f"Architecture: all\n"
        f"Maintainer: {MAINTAINER}\n"
        f"Installed-Size: {installed_kb}\n"
        f"Depends: {DEPENDS}\n"
        f"Recommends: {RECOMMENDS}\n"
        f"Section: sound\n"
        f"Priority: optional\n"
        f"Description: {DESCRIPTION}\n"
    ).encode()
    md5sums = "".join(f"{hashlib.md5(d).hexdigest()}  {p}\n" for p, d, _ in files).encode()
    control_tar = make_tar([("", None, 0o755),
                            ("control", control, 0o644),
                            ("md5sums", md5sums, 0o644),
                            ("postinst", POSTINST.encode(), 0o755),
                            ("prerm", PRERM.encode(), 0o755)], mtime)
    data_tar = make_tar(with_dirs(files), mtime)

    deb = (b"!<arch>\n"
           + ar_member("debian-binary", b"2.0\n", mtime)
           + ar_member("control.tar.gz", control_tar, mtime)
           + ar_member("data.tar.gz", data_tar, mtime))
    out_dir = os.path.join(ROOT, "dist")
    os.makedirs(out_dir, exist_ok=True)
    out = os.path.join(out_dir, f"{PKG}_{ver}_all.deb")
    with open(out, "wb") as f:
        f.write(deb)
    return out


if __name__ == "__main__":
    path = build()
    print(f"built {path} ({os.path.getsize(path)} bytes)")
    sys.exit(0)
