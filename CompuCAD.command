#!/bin/bash
# CompuCAD launcher for macOS: double-click in Finder (or run ./CompuCAD.command in Terminal).
# First run: creates .venv and installs the requirements (needs Python 3.10-3.13, e.g. `brew install python@3.12`
# or the python.org installer). Then starts the server and opens http://127.0.0.1:8765 in the default browser.
# If CompuCAD is already running (e.g. the login item from mac/install-autostart.command), it just opens the browser.
set -e
cd "$(dirname "$0")"
# A downloaded zip marks every file as quarantined; once this script runs, clear the mark on the whole folder so the
# other .command files (autostart) open with a double-click too.
xattr -dr com.apple.quarantine . 2>/dev/null || true
chmod +x CompuCAD.command mac/*.command 2>/dev/null || true

find_python() {
  for c in python3.12 python3.11 python3.13 python3.10 python3; do
    if command -v "$c" >/dev/null 2>&1; then
      if "$c" -c 'import sys; sys.exit(0 if (3, 10) <= sys.version_info[:2] <= (3, 13) else 1)' 2>/dev/null; then
        echo "$c"; return 0
      fi
    fi
  done
  return 1
}

if [ ! -x ".venv/bin/python" ]; then
  PY=$(find_python) || {
    echo "CompuCAD needs Python 3.10 to 3.13 (CadQuery has no wheels for other versions)."
    echo "Install one, e.g.  brew install python@3.12   or from https://www.python.org/downloads/macos/"
    read -r -p "Press Return to close." _
    exit 1
  }
  echo "First run: creating .venv with $PY and installing CadQuery (a few minutes)..."
  "$PY" -m venv .venv
  .venv/bin/python -m pip install --upgrade pip
  .venv/bin/python -m pip install -r requirements.txt
fi

mkdir -p logs
exec .venv/bin/python run.py "$@"
