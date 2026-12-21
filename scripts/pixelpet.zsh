# Source this file from ~/.zshrc after configuring the display checkout paths.
typeset -g PIXELPET_CONTROL_ROOT="${${(%):-%x}:A:h:h}"
typeset -g PIXELPET_SQUARE_ROOT="${PIXELPET_SQUARE_ROOT:-$PIXELPET_CONTROL_ROOT}"
typeset -g PIXELPET_WIDE_ROOT="${PIXELPET_WIDE_ROOT:-$PIXELPET_CONTROL_ROOT}"
typeset -g PIXELPET_SQUARE_PYTHON="${PIXELPET_SQUARE_PYTHON:-$PIXELPET_SQUARE_ROOT/.venv/bin/python}"
typeset -g PIXELPET_WIDE_PYTHON="${PIXELPET_WIDE_PYTHON:-$PIXELPET_WIDE_ROOT/.venv/bin/python}"

# Replace any older aliases when reloading ~/.zshrc in an existing shell.
unalias pixel1 pixel2 pixelwide pixelauto pixelstop pixelstatus pixelhelp 2>/dev/null || true

pixel() {
  local device="${1:-}"
  case "$device" in
    1|2|auto)
      shift
      PIXELPET_ROOT_DIR="$PIXELPET_SQUARE_ROOT" \
        PIXELPET_PYTHON="$PIXELPET_SQUARE_PYTHON" \
        bash "$PIXELPET_CONTROL_ROOT/scripts/select_display.sh" "$device" "$@"
      ;;
    wide)
      shift
      if [[ $# == 0 ]]; then
        echo "Usage: pixelwide {next|radar|bot|peaks|lighthouse|jelly|rocket|cat|terminal|reactor|signal|pet|rate_limits|stocks}"
        echo "Select stocks with pixelwide stocks SYMBOL [SYMBOL ...]."
        echo "Other quota themes are listed by pixelhelp."
        return
      fi
      if [[ "$PIXELPET_WIDE_ROOT" == "$PIXELPET_SQUARE_ROOT" ]]; then
        PIXELPET_ROOT_DIR="$PIXELPET_SQUARE_ROOT" \
          PIXELPET_PYTHON="$PIXELPET_SQUARE_PYTHON" PIXELPET_THEME_CYCLE=wide \
          bash "$PIXELPET_CONTROL_ROOT/scripts/select_display.sh" wide "$@"
      else
        PIXELPET_ROOT_DIR="$PIXELPET_WIDE_ROOT" \
          PIXELPET_PYTHON="$PIXELPET_WIDE_PYTHON" \
          PIXELPET_JOB_LABEL=com.pixelpet.wide PIXELPET_THEME_CYCLE=wide \
          PIXELPET_LOG_FILE="$PIXELPET_WIDE_ROOT/.pixelpet/wide.log" \
          bash "$PIXELPET_CONTROL_ROOT/scripts/select_display.sh" wide "$@"
      fi
      ;;
    *)
      echo "Usage: pixel {1|2|wide|auto} [theme|next|pet|rate_limits|stocks [SYMBOL ...]]"
      return 2
      ;;
  esac
}

pixel1() { pixel 1 "$@"; }
pixel2() { pixel 2 "$@"; }
pixelwide() { pixel wide "$@"; }
pixelauto() { pixel auto "$@"; }

pixelpet_show_status() {
  local root="$1" python="$2"
  PYTHONPATH="$PIXELPET_CONTROL_ROOT/src" "$python" \
    -m pixelpet.display_status --config "$root/config.toml"
}

pixelstatus() {
  case "${1:-all}" in
    all)
      if [[ "$PIXELPET_SQUARE_ROOT" == "$PIXELPET_WIDE_ROOT" ]]; then
        pixelpet_show_status "$PIXELPET_SQUARE_ROOT" "$PIXELPET_SQUARE_PYTHON"
      else
        echo "Square displays (LED 1 / LED 2)"
        pixelpet_show_status "$PIXELPET_SQUARE_ROOT" "$PIXELPET_SQUARE_PYTHON"
        echo
        echo "Wide display (64x16)"
        pixelpet_show_status "$PIXELPET_WIDE_ROOT" "$PIXELPET_WIDE_PYTHON"
      fi
      ;;
    square|1|2) pixelpet_show_status "$PIXELPET_SQUARE_ROOT" "$PIXELPET_SQUARE_PYTHON" ;;
    wide) pixelpet_show_status "$PIXELPET_WIDE_ROOT" "$PIXELPET_WIDE_PYTHON" ;;
    *) echo "Usage: pixelstatus [all|square|1|2|wide]"; return 2 ;;
  esac
}

pixelhelp() {
  cat "$PIXELPET_CONTROL_ROOT/pixelhelp.txt"
}

pixelstop() {
  case "${1:-all}" in
    all)
      pixelstop square
      if [[ "$PIXELPET_SQUARE_ROOT" != "$PIXELPET_WIDE_ROOT" ]]; then
        pixelstop wide
      fi
      ;;
    square|1|2)
      PIXELPET_ROOT_DIR="$PIXELPET_SQUARE_ROOT" \
        bash "$PIXELPET_CONTROL_ROOT/scripts/stop_pixelpet.sh"
      ;;
    wide)
      local label=com.pixelpet.wide
      if [[ "$PIXELPET_SQUARE_ROOT" == "$PIXELPET_WIDE_ROOT" ]]; then
        label=com.pixelpet.chatgpt
      fi
      PIXELPET_ROOT_DIR="$PIXELPET_WIDE_ROOT" PIXELPET_JOB_LABEL="$label" \
        bash "$PIXELPET_CONTROL_ROOT/scripts/stop_pixelpet.sh"
      ;;
    *) echo "Usage: pixelstop [all|square|wide]"; return 2 ;;
  esac
}
