#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: $0 auto | {1|2|wide} [theme|next|pet|rate_limits|stocks [SYMBOL ...]]" >&2
  exit 2
}

case "${1:-}" in
  auto) [[ $# == 1 ]] || usage ;;
  1|2|wide) [[ $# -le 2 || ${2:-} == stocks ]] || usage ;;
  *) usage ;;
esac

SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT_DIR="${PIXELPET_ROOT_DIR:-$SCRIPT_ROOT}"
LABEL="${PIXELPET_JOB_LABEL:-com.pixelpet.chatgpt}"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
LOG_FILE="${PIXELPET_LOG_FILE:-/private/tmp/pixelpet-chatgpt.log}"
PID_FILE="$ROOT_DIR/.pixelpet/pixelpet.pid"

source "$SCRIPT_ROOT/scripts/check_venv.sh"
VENV_PYTHON="${PIXELPET_PYTHON:-$VENV_PYTHON}"
export PYTHONPATH="$ROOT_DIR/src"
check_pixelpet_venv

"$VENV_PYTHON" - "$ROOT_DIR/config.toml" "$1" "${2:-}" "${PIXELPET_THEME_CYCLE:-all}" "${@:3}" <<'PY'
import json
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path

from pixelpet.config import ConfigError, DISPLAY_MODES, THEMES, load_config

path = Path(sys.argv[1])
device, theme, cycle_name = sys.argv[2:5]
symbols = list(dict.fromkeys(symbol.strip().upper() for symbol in sys.argv[5:]))
if "" in symbols:
    sys.exit("Stock symbols must not be empty")


def set_stock_symbols(text, symbols):
    """Replace only the symbols setting, keeping the other stock options."""
    assignment = "symbols = " + json.dumps(symbols) + "\n"
    lines = text.splitlines(keepends=True)
    in_stocks = False
    insert_at = None
    for index, line in enumerate(lines):
        header = line.partition("#")[0].strip()
        if header.startswith("[") and header.endswith("]"):
            in_stocks = header[1:-1].strip() in {"stocks", '"stocks"', "'stocks'"}
            if in_stocks:
                insert_at = index + 1
        elif in_stocks:
            match = re.match(r"""^([ \t]*(?:symbols|"symbols"|'symbols')[ \t]*=[ \t]*)""", line)
            if not match:
                continue
            # TOML arrays may span several lines. Replace the entire assignment.
            for end in range(index + 1, len(lines) + 1):
                try:
                    tomllib.loads("".join(lines[index:end]))
                except tomllib.TOMLDecodeError:
                    continue
                comment = lines[end - 1].partition("#")[2].strip()
                suffix = f" # {comment}" if comment else ""
                lines[index:end] = [match[1] + json.dumps(symbols) + suffix + "\n"]
                return "".join(lines)
            sys.exit("Could not read the existing stock symbols in config.toml")
    if insert_at is not None:
        if not lines[insert_at - 1].endswith("\n"):
            lines[insert_at - 1] += "\n"
        lines.insert(insert_at, assignment)
        return "".join(lines)
    return text.rstrip() + "\n\n[stocks]\n" + assignment


settings = {"automatic": "true" if device == "auto" else "false"}
if theme in DISPLAY_MODES:
    settings["mode"] = f'"{theme}"'
    theme = ""
elif theme:
    settings["mode"] = '"rate_limits"'
if theme == "next":
    current = load_config(path).theme
    cycle = THEMES
    if cycle_name == "wide":
        from pixelpet.wide_themes import WIDE_THEMES

        cycle = WIDE_THEMES
    theme = cycle[(cycle.index(current) + 1) % len(cycle)] if current in cycle else cycle[0]
if theme and theme not in THEMES:
    sys.exit("Choose a display mode (" + ", ".join(DISPLAY_MODES) + ") or a theme from " + ", ".join(THEMES))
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
if symbols:
    updated = set_stock_symbols(updated, symbols)
if updated != original:
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as handle:
        handle.write(updated)
        temporary = Path(handle.name)
    try:
        load_config(temporary)
        temporary.chmod(path.stat().st_mode)
        os.replace(temporary, path)
    except ConfigError as exc:
        sys.exit(str(exc))
    finally:
        temporary.unlink(missing_ok=True)
else:
    load_config(path)
if sys.argv[3] == "next":
    print(f"LED {device} theme: {theme}")
elif symbols:
    print(f"LED {device} stocks: {', '.join(symbols)}")
PY

if launchctl list "$LABEL" >/dev/null 2>&1 || { [[ -s "$PID_FILE" ]] && kill -0 "$(cat "$PID_FILE")" 2>/dev/null; }; then
  echo "PixelPet selected $*. The background daemon will reload the config."
elif [[ -f "$PLIST" ]]; then
  launchctl bootstrap "gui/$(id -u)" "$PLIST"
  echo "PixelPet starting with $*."
else
  mkdir -p "$(dirname "$LOG_FILE")"
  launchctl submit -l "$LABEL" -o "$LOG_FILE" -e "$LOG_FILE" -- \
    /bin/zsh -c 'cd "$1" && exec /usr/bin/env PYTHONPATH="$1/src" "$2" -m pixelpet.cli run --config config.toml' pixelpet "$ROOT_DIR" "$VENV_PYTHON"
  echo "PixelPet starting with $*. Log: $LOG_FILE"
fi
