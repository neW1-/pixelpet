# Sourced by the launchers after setting ROOT_DIR.
VENV_PYTHON="$ROOT_DIR/.venv/bin/python"

check_pixelpet_venv() {
  if [[ -x "$VENV_PYTHON" ]] && "$VENV_PYTHON" -c 'import pixelpet.cli'; then
    return 0
  fi

  printf "PixelPet's virtual environment is missing or unusable: %s\n" "$VENV_PYTHON" >&2
  printf 'Rebuild it from the PixelPet directory with a working Python 3.11+ installation:\n' >&2
  printf '  python3 -m venv --clear .venv && .venv/bin/python -m pip install -e .\n' >&2
  return 1
}
