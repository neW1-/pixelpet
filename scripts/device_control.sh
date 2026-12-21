#!/usr/bin/env bash
set -euo pipefail

usage() {
  echo "Usage: pixel{1|2|wide} [start|stop|status|next|theme NAME|mode NAME|brightness 0-100|stocks SYMBOL ...]" >&2
  exit 2
}

DEVICE="${1:-}"
case "$DEVICE" in 1|2|wide|auto) ;; *) usage ;; esac
shift
ACTION="${1:-start}"
if [[ $# -gt 0 ]]; then shift; fi
SCRIPT_ROOT="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
ROOT_DIR="${PIXELPET_ROOT_DIR:-$SCRIPT_ROOT}"
VENV_PYTHON="${PIXELPET_PYTHON:-$ROOT_DIR/.venv/bin/python}"
export PYTHONPATH="$ROOT_DIR/src"
LABEL="com.pixelpet.device.$DEVICE"
RUN_DIR="${PIXELPET_DEVICE_STATE:-$SCRIPT_ROOT/.pixelpet/devices}/$DEVICE"
CONFIG="$RUN_DIR/config.toml"
LOG_FILE="$RUN_DIR/pixelpet.log"
mkdir -p "$RUN_DIR"

running() { launchctl list "$LABEL" >/dev/null 2>&1; }
stop_job() {
  if launchctl list "$1" >/dev/null 2>&1; then
    launchctl remove "$1"
    for _ in {1..40}; do
      launchctl list "$1" >/dev/null 2>&1 || return 0
      sleep 0.25
    done
    return 1
  fi
}
case "$ACTION" in
  stop)
    [[ $# == 0 ]] || usage
    stop_job "$LABEL"
    if [[ "$DEVICE" == auto ]]; then stop_job com.pixelpet.chatgpt; fi
    if [[ "$DEVICE" == wide ]]; then stop_job com.pixelpet.wide; fi
    echo "PixelPet $DEVICE stopped."
    exit ;;

  status)
    [[ $# == 0 ]] || usage
    if running; then echo "PixelPet $DEVICE running"; else echo "PixelPet $DEVICE stopped"; fi
    if [[ -f "$CONFIG" ]]; then
      "$VENV_PYTHON" - "$CONFIG" <<'STATUS'
import sys
from pathlib import Path
from pixelpet.config import load_config
config = load_config(Path(sys.argv[1]))
print(f"Theme: {config.theme}  Mode: {config.display_mode}  Brightness: {config.brightness}%")
STATUS
    fi
    exit ;;
  theme|mode|brightness) [[ $# == 1 ]] || usage ;;
  stocks) ;;
  *) [[ $# == 0 ]] || usage ;;
esac
[[ -f "$CONFIG" ]] || cp "$ROOT_DIR/config.toml" "$CONFIG"
"$VENV_PYTHON" - "$CONFIG" "$DEVICE" "$ACTION" "$@" <<'PY'
import json
import os
import re
import sys
import tempfile
import tomllib
from pathlib import Path

from pixelpet.config import ConfigError, DISPLAY_MODES, THEMES, load_config

path = Path(sys.argv[1])
device, action = sys.argv[2:4]
args = sys.argv[4:]
theme = action
cycle_name = "wide" if device == "wide" else "all"
symbols = list(dict.fromkeys(symbol.strip().upper() for symbol in args)) if action == "stocks" else []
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
if action == "start":
    theme = ""
elif action == "theme":
    theme = args[0]
    if theme not in THEMES:
        sys.exit("Unknown theme: " + theme)
elif action == "mode":
    theme = args[0]
    if theme not in DISPLAY_MODES:
        sys.exit("Unknown mode: " + theme)
elif action == "brightness":
    if not args[0].isdigit() or not 0 <= int(args[0]) <= 100:
        sys.exit("Brightness must be 0–100")
    settings["brightness"] = args[0]
    theme = ""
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
# Each daemon writes its own render cache and display status.
cache_assignment = "cache_dir = " + json.dumps(str(path.parent / "render-cache"))
if re.search(r"(?m)^\[marquee\]\s*$", updated):
    before, section = updated.split("[marquee]", 1)
    body, separator, after = section.partition("\n[")
    body = re.sub(r"(?m)^cache_dir\s*=.*\n?", "", body)
    updated = before + "[marquee]\n" + cache_assignment + body + separator + after
else:
    updated += "\n[marquee]\n" + cache_assignment + "\n"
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

# The old shared daemon could own any display. Retire it when taking
# control with the new independent jobs.
stop_job com.pixelpet.chatgpt
if [[ "$DEVICE" == wide || "$DEVICE" == auto ]]; then stop_job com.pixelpet.wide; fi
if [[ "$DEVICE" == auto ]]; then
  for other in 1 2 wide; do stop_job "com.pixelpet.device.$other"; done
else
  stop_job com.pixelpet.device.auto
fi
if running; then
  echo "PixelPet $DEVICE settings saved; daemon will reload."
else
  launchctl submit -l "$LABEL" -o "$LOG_FILE" -e "$LOG_FILE" -- \
    /bin/zsh -c 'cd "$1" && exec /usr/bin/env PYTHONPATH="$1/src" "$2" -m pixelpet.cli run --config "$3"' pixelpet "$ROOT_DIR" "$VENV_PYTHON" "$CONFIG"
  echo "PixelPet $DEVICE starting. Log: $LOG_FILE"
fi
