#!/bin/bash
# Rebuild the .deb + APT repo and publish repo/ to the gh-pages branch
# (served at https://shukolade-alt.github.io/soundlock).
# Run from Git Bash or Linux:  bash packaging/publish.sh
set -euo pipefail
cd "$(dirname "$0")/.."
PY=""
for c in python3 py python; do  # skip the Windows Store "python3" stub
    if command -v "$c" >/dev/null && "$c" -c "import sys" >/dev/null 2>&1; then PY=$c; break; fi
done
[ -n "$PY" ] || { echo "Python 3 not found" >&2; exit 1; }

"$PY" packaging/build_deb.py
"$PY" packaging/make_apt_repo.py

WT=$(mktemp -d)
trap 'git worktree remove --force "$WT" >/dev/null 2>&1 || true' EXIT
git fetch -q origin gh-pages 2>/dev/null || true
if git rev-parse -q --verify origin/gh-pages >/dev/null; then
    git worktree add -q -B gh-pages "$WT" origin/gh-pages
else
    git worktree add -q --detach "$WT"
    git -C "$WT" checkout -q --orphan gh-pages
fi
git -C "$WT" rm -rfq --ignore-unmatch . >/dev/null
cp repo/* "$WT"/
touch "$WT/.nojekyll"
cat > "$WT/index.html" <<'EOF'
<!doctype html><meta charset="utf-8"><title>SoundLock APT repository</title>
<h1>SoundLock APT repository</h1>
<p>Install on Ubuntu / Debian / Mint:</p>
<pre>echo "deb [trusted=yes] https://shukolade-alt.github.io/soundlock ./" | sudo tee /etc/apt/sources.list.d/soundlock.list
sudo apt-get update
sudo apt-get install soundlock</pre>
<p>Source: <a href="https://github.com/shukolade-alt/soundlock">github.com/shukolade-alt/soundlock</a></p>
EOF
git -C "$WT" add -A
if git -C "$WT" diff --cached --quiet; then
    echo "gh-pages already up to date"
else
    git -C "$WT" commit -q -m "Publish APT repo ($(ls repo/*.deb | xargs -n1 basename | tr '\n' ' '))"
    git -C "$WT" push -q origin gh-pages
    echo "published to https://shukolade-alt.github.io/soundlock (live in ~1 minute)"
fi
