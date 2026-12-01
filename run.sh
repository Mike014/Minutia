#!/usr/bin/env bash
# Start Minutia with one command, from Git Bash or WSL.
#
#   ./run.sh            set up on first run (venv, hash-locked deps, verified model), then start the app
#   ./run.sh --test     run the automated test suite
#   ./run.sh --setup    (re)run the setup only
#
# Minutia is a Windows app (PyQt5 + WASAPI loopback): this script always drives the
# Windows Python in .venv, also when it is launched from WSL.
set -euo pipefail

cd "$(dirname "$(readlink -f "$0")")"

die() { echo "run.sh: $*" >&2; exit 1; }

case "$(uname -s)" in
  MINGW*|MSYS*|CYGWIN*) ;;                                   # Git Bash / MSYS2
  Linux) grep -qi microsoft /proc/version 2>/dev/null \
           || die "Minutia runs on Windows only (Git Bash or WSL on Windows)." ;;
  *) die "Minutia runs on Windows only (Git Bash or WSL on Windows)." ;;
esac

[[ "$PWD" == /mnt/* || "$(uname -s)" != Linux ]] \
  || die "from WSL, keep the project on a Windows drive (/mnt/c/...), not in the Linux filesystem."

PY=".venv/Scripts/python.exe"
POWERSHELL="powershell.exe"
command -v "$POWERSHELL" >/dev/null || POWERSHELL="/mnt/c/Windows/System32/WindowsPowerShell/v1.0/powershell.exe"

setup() {
  echo "==> Setup: virtualenv, hash-locked dependencies, verified speech model"
  "$POWERSHELL" -NoProfile -ExecutionPolicy Bypass -File "scripts\\setup.ps1" -Dev
}

needs_setup() {
  [[ ! -x "$PY" && ! -f "$PY" ]] && return 0
  [[ ! -d "models/vosk-model-small-it-0.22" ]] && return 0
  return 1
}

mode="${1:-run}"
case "$mode" in
  --setup)
    setup ;;
  --test)
    needs_setup && setup
    echo "==> Running tests"
    "$PY" -I -m pytest -q -p no:warnings ;;
  run|--run)
    needs_setup && setup
    echo "==> Starting Minutia"
    # -I: isolated mode (ignores PYTHONPATH & co.); main.py also enforces it.
    "$PY" -I main.py ;;
  -h|--help)
    sed -n '2,9p' "$0" | sed 's/^# \{0,1\}//' ;;
  *)
    die "unknown option '$mode' (use --help)" ;;
esac
