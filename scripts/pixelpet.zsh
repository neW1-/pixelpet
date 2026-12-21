# Source from ~/.zshrc.
typeset -g PIXELPET_CONTROL_ROOT="${${(%):-%x}:A:h:h}"
typeset -g PIXELPET_SQUARE_ROOT="${PIXELPET_SQUARE_ROOT:-$PIXELPET_CONTROL_ROOT}"
typeset -g PIXELPET_WIDE_ROOT="${PIXELPET_WIDE_ROOT:-$PIXELPET_CONTROL_ROOT}"
typeset -g PIXELPET_SQUARE_PYTHON="${PIXELPET_SQUARE_PYTHON:-$PIXELPET_SQUARE_ROOT/.venv/bin/python}"
typeset -g PIXELPET_WIDE_PYTHON="${PIXELPET_WIDE_PYTHON:-$PIXELPET_WIDE_ROOT/.venv/bin/python}"
unalias pixel pixel1 pixel2 pixelwide pixelauto pixelstop pixelstatus pixelhelp 2>/dev/null || true
pixel() {
  local device="${1:-}" root python
  case "$device" in
    1|2|auto) root="$PIXELPET_SQUARE_ROOT"; python="$PIXELPET_SQUARE_PYTHON" ;;
    wide) root="$PIXELPET_WIDE_ROOT"; python="$PIXELPET_WIDE_PYTHON" ;;
    *) echo "Usage: pixel {1|2|wide|auto} [command]"; return 2 ;;
  esac
  shift
  PIXELPET_ROOT_DIR="$root" PIXELPET_PYTHON="$python" \
    bash "$PIXELPET_CONTROL_ROOT/scripts/device_control.sh" "$device" "$@"
}
pixel1() { pixel 1 "$@"; }
pixel2() { pixel 2 "$@"; }
pixelwide() { pixel wide "$@"; }
pixelauto() { pixel auto "$@"; }
pixelstatus() {
  local device
  if [[ "${1:-all}" == all ]]; then
    for device in 1 2 wide auto; do pixel "$device" status; done
  elif [[ "$1" == square ]]; then
    for device in 1 2; do pixel "$device" status; done
  else
    pixel "$1" status
  fi
}
pixelstop() {
  local device
  if [[ "${1:-all}" == all ]]; then
    for device in 1 2 wide auto; do pixel "$device" stop || return; done
  elif [[ "$1" == square ]]; then
    for device in 1 2; do pixel "$device" stop || return; done
  else
    pixel "$1" stop
  fi
}
pixelhelp() { cat "$PIXELPET_CONTROL_ROOT/pixelhelp.txt"; }
