#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: $0 auto | {1|2|wide} [theme|next|stocks]" >&2
  exit 2
}

case "${1:-}" in
  auto) [[ $# == 1 ]] || usage ;;
  1|2|wide) [[ $# -le 2 ]] || usage ;;
  *) usage ;;
esac

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.pixelpet.chatgpt"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_FILE="/private/tmp/pixelpet-chatgpt.log"
PID_FILE="$ROOT_DIR/.pixelpet/pixelpet.pid"

source "$ROOT_DIR/scripts/check_venv.sh"
check_pixelpet_venv

"$VENV_PYTHON" - "$ROOT_DIR/config.toml" "$1" "${2:-}" <<'PY'
import os
import re
import sys
import tempfile
from pathlib import Path

from pixelpet.config import THEMES, load_config

path = Path(sys.argv[1])
device, theme = sys.argv[2:]
settings = {"automatic": "true" if device == "auto" else "false"}
if theme == "stocks":
    settings["mode"] = '"stocks"'
    theme = ""
elif theme and load_config(path).display_mode == "stocks":
    settings["mode"] = '"rate_limits"'
if theme == "next":
    current = load_config(path).theme
    theme = THEMES[(THEMES.index(current) + 1) % len(THEMES)]
if theme and theme not in THEMES:
    sys.exit("Choose stocks or a theme from " + ", ".join(THEMES))
if device != "auto":
    settings["device"] = f'"{device}"'
if theme:
    settings["theme"] = f'"{theme}"'

original = path.read_text(encoding="utf-8")
lines = original.splitlines(keepends=True)
in_display = False
insert_at = None
for index, line in enumerate(lines):
    if line.lstrip().startswith("["):
        in_display = line.partition("#")[0].strip() == "[display]"
        if in_display:
            insert_at = index + 1
    elif in_display:
        match = re.match(r'^([ \t]*([a-z_]+)[ \t]*=[ \t]*)[^#\s]+', line)
        if match and match[2] in settings:
            lines[index] = match[1] + settings.pop(match[2]) + line[match.end():]
if insert_at is None:
    sys.exit("Missing [display] in config.toml")
lines[insert_at:insert_at] = [f"{key} = {value}\n" for key, value in settings.items()]
updated = "".join(lines)
if updated != original:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(updated)
        temporary = Path(handle.name)
    try:
        load_config(temporary)
        temporary.chmod(path.stat().st_mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)
else:
    load_config(path)
if sys.argv[3] == "next":
    print(f"LED {device} theme: {theme}")
PY

if launchctl list "$LABEL" >/dev/null 2>&1 || { [[ -s "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; }; then
  echo "PixelPet selected $*. The background daemon will reload the config."
elif [[ -f "$PLIST" ]]; then
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  echo "PixelPet starting with $*."
else
  launchctl submit -l "$LABEL" -o "$LOG_FILE" -e "$LOG_FILE" -- \
    /bin/zsh -c 'cd "$1" && exec .venv/bin/python -m pixelpet.cli run --config config.toml' pixelpet "$ROOT_DIR"
  echo "PixelPet starting with $*. Log: $LOG_FILE"
fi
