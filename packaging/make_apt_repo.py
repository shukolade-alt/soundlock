#!/usr/bin/env python3
"""Turn dist/*.deb into a flat APT repository in repo/ that any static web host
(GitHub Pages, a VPS, Netlify...) can serve.

    python3 packaging/make_apt_repo.py                 # unsigned
    python3 packaging/make_apt_repo.py --sign KEYID    # signed with gpg

Friends then add it with (unsigned variant):
    echo "deb [trusted=yes] https://YOUR.HOST/PATH ./" | sudo tee /etc/apt/sources.list.d/soundlock.list
    sudo apt-get update && sudo apt-get install soundlock
"""

import argparse
import email.utils
import gzip
import hashlib
import io
import os
import shutil
import subprocess
import sys
import tarfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def deb_control(path):
    with open(path, "rb") as f:
        data = f.read()
    if not data.startswith(b"!<arch>\n"):
        raise ValueError(f"{path}: not a .deb")
    pos = 8
    while pos < len(data):
        header = data[pos:pos + 60]
        name = header[:16].decode().strip().rstrip("/")
        size = int(header[48:58].decode().strip())
        body = data[pos + 60:pos + 60 + size]
        pos += 60 + size + (size % 2)
        if name.startswith("control.tar"):
            mode = "r:gz" if name.endswith(".gz") else "r:xz" if name.endswith(".xz") else "r:"
            with tarfile.open(fileobj=io.BytesIO(body), mode=mode) as tar:
                for member in tar.getmembers():
                    if member.name in ("./control", "control"):
                        return tar.extractfile(member).read().decode().strip()
    raise ValueError(f"{path}: no control file")


def hashes(data):
    return {"MD5sum": hashlib.md5(data).hexdigest(),
            "SHA1": hashlib.sha1(data).hexdigest(),
            "SHA256": hashlib.sha256(data).hexdigest()}


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--dist", default=os.path.join(ROOT, "dist"))
    ap.add_argument("--out", default=os.path.join(ROOT, "repo"))
    ap.add_argument("--sign", metavar="KEYID", help="gpg key to sign Release with")
    args = ap.parse_args()

    debs = sorted(f for f in os.listdir(args.dist) if f.endswith(".deb"))
    if not debs:
        sys.exit(f"no .deb files in {args.dist} - run packaging/build_deb.py first")
    os.makedirs(args.out, exist_ok=True)

    stanzas = []
    for name in debs:
        src = os.path.join(args.dist, name)
        shutil.copyfile(src, os.path.join(args.out, name))
        data = open(src, "rb").read()
        h = hashes(data)
        stanzas.append(deb_control(src) + "\n"
                       f"Filename: ./{name}\n"
                       f"Size: {len(data)}\n"
                       f"MD5sum: {h['MD5sum']}\n"
                       f"SHA1: {h['SHA1']}\n"
                       f"SHA256: {h['SHA256']}\n")
    packages = ("\n".join(stanzas)).encode()
    packages_gz = gzip.compress(packages, mtime=0)
    index = {"Packages": packages, "Packages.gz": packages_gz}
    for fname, data in index.items():
        with open(os.path.join(args.out, fname), "wb") as f:
            f.write(data)

    lines = ["Origin: SoundLock", "Label: SoundLock", "Architectures: all",
             f"Date: {email.utils.formatdate(usegmt=True)}"]
    for field, key in (("MD5Sum", "MD5sum"), ("SHA1", "SHA1"), ("SHA256", "SHA256")):
        lines.append(f"{field}:")
        for fname, data in index.items():
            lines.append(f" {hashes(data)[key]} {len(data):>8} {fname}")
    release = "\n".join(lines) + "\n"
    rel_path = os.path.join(args.out, "Release")
    with open(rel_path, "w", encoding="utf-8", newline="\n") as f:
        f.write(release)

    for stale in ("Release.gpg", "InRelease"):
        p = os.path.join(args.out, stale)
        if os.path.exists(p):
            os.remove(p)
    if args.sign:
        gpg = ["gpg", "--batch", "--yes", "--local-user", args.sign]
        subprocess.run(gpg + ["--armor", "--detach-sign", "-o",
                              os.path.join(args.out, "Release.gpg"), rel_path], check=True)
        subprocess.run(gpg + ["--clearsign", "-o",
                              os.path.join(args.out, "InRelease"), rel_path], check=True)
        subprocess.run(["gpg", "--armor", "--export", args.sign], check=True,
                       stdout=open(os.path.join(args.out, "soundlock.asc"), "wb"))

    print(f"APT repo written to {args.out}: {', '.join(debs)}")


if __name__ == "__main__":
    main()
