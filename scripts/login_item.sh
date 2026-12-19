#!/usr/bin/env bash
# Start PixelPet at login and restart it if it exits.
set -euo pipefail

ROOT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
LABEL="com.pixelpet.chatgpt"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"
APP="$ROOT_DIR/.pixelpet/PixelPet.app"
LOG_FILE="$ROOT_DIR/.pixelpet/pixelpet.log"

build_app() {
  local source="$ROOT_DIR/scripts/launcher.c"
  local binary="$APP/Contents/MacOS/PixelPet"
  # Rebuilding changes the app's identity, and macOS would ask for Bluetooth again.
  [[ -x "$binary" && ! "$source" -nt "$binary" ]] && return
  if ! xcrun --find clang >/dev/null 2>&1; then
    echo "Building the launcher needs Apple's Command Line Tools. Run: xcode-select --install" >&2
    exit 1
  fi
  rm -rf "$APP"
  mkdir -p "$APP/Contents/MacOS"
  local info="$APP/Contents/Info.plist"
  plutil -create xml1 "$info"
  plutil -insert CFBundleIdentifier -string "com.pixelpet.launcher" "$info"
  plutil -insert CFBundleName -string "PixelPet" "$info"
  plutil -insert CFBundleExecutable -string "PixelPet" "$info"
  plutil -insert CFBundlePackageType -string "APPL" "$info"
  plutil -insert LSUIElement -bool true "$info"
  plutil -insert NSBluetoothAlwaysUsageDescription \
    -string "PixelPet uses Bluetooth to connect to the LED display." "$info"
  xcrun clang -O2 -Wall -o "$binary" "$source"
  codesign --force --sign - "$APP" 2>/dev/null
}

write_plist() {
  mkdir -p "$(dirname "$PLIST")"
  plutil -create xml1 "$PLIST"
  plutil -insert Label -string "$LABEL" "$PLIST"
  plutil -insert ProgramArguments -array "$PLIST"
  local argument
  for argument in "$APP/Contents/MacOS/PixelPet" "$VENV_PYTHON" -m pixelpet.cli run --config "$ROOT_DIR/config.toml"; do
    plutil -insert ProgramArguments -string "$argument" -append "$PLIST"
  done
  plutil -insert WorkingDirectory -string "$ROOT_DIR" "$PLIST"
  plutil -insert RunAtLoad -bool true "$PLIST"
  plutil -insert KeepAlive -bool true "$PLIST"
  plutil -insert ThrottleInterval -integer 30 "$PLIST"
  plutil -insert ProcessType -string Interactive "$PLIST"
  plutil -insert StandardOutPath -string "$LOG_FILE" "$PLIST"
  plutil -insert StandardErrorPath -string "$LOG_FILE" "$PLIST"
}

case "${1:-}" in
  install)
    source "$ROOT_DIR/scripts/check_venv.sh"
    check_pixelpet_venv
    if [[ -f "$PLIST" ]] && ! grep -qF "<string>$ROOT_DIR</string>" "$PLIST"; then
      echo "$PLIST belongs to another PixelPet setup. Remove it first." >&2
      exit 1
    fi
    bash "$ROOT_DIR/scripts/stop_pixelpet.sh"
    mkdir -p "$ROOT_DIR/.pixelpet"
    build_app
    write_plist
    bash "$ROOT_DIR/scripts/start_pixelpet.sh"
    echo "PixelPet will start at login. Allow Bluetooth if macOS asks."
    ;;
  uninstall)
    if [[ -f "$PLIST" ]] && ! grep -qF "<string>$ROOT_DIR</string>" "$PLIST"; then
      echo "$PLIST belongs to another PixelPet setup." >&2
      exit 1
    fi
    bash "$ROOT_DIR/scripts/stop_pixelpet.sh"
    rm -f "$PLIST"
    echo "PixelPet will no longer start at login."
    ;;
  *)
    echo "Usage: $0 install|uninstall" >&2
    exit 2
    ;;
esac
