#!/usr/bin/env bash
set -euo pipefail

REPO_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SKILL_SRC="$REPO_ROOT/skills/youtube-summarizer"
SKILL_DST="${HOME}/.gemini/config/skills/youtube-summarizer"

echo "=== [1/3] Checking Python & FFmpeg ==="
python3 --version
if ! command -v ffmpeg >/dev/null 2>&1; then
  echo "WARNING: ffmpeg not found. Install via brew install ffmpeg (macOS) or sudo apt install ffmpeg (Linux)."
fi

echo "=== [2/3] Installing Python dependencies ==="
python3 -m pip install --upgrade pip
python3 -m pip install -r "$REPO_ROOT/requirements.txt"

echo "=== [3/3] Installing skill to $SKILL_DST ==="
mkdir -p "$SKILL_DST"
cp -R "$SKILL_SRC/"* "$SKILL_DST/"

python3 - <<PY
import pathlib
p = pathlib.Path("$SKILL_DST") / "SKILL.md"
t = p.read_text(encoding="utf-8").replace("<SKILL_DIR>/scripts/", "$SKILL_DST/scripts/")
p.write_text(t, encoding="utf-8")
PY

echo "Done! Skill installed at $SKILL_DST"
