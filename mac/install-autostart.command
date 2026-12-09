#!/bin/bash
# Start the CompuCAD server in the background at every login (macOS LaunchAgent), like the Windows Startup shortcut.
# Run CompuCAD.command once first so .venv exists. Undo with mac/uninstall-autostart.command.
# Server output goes to logs/server.log; open http://127.0.0.1:8765 (or double-click CompuCAD.command).
set -e
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LABEL="com.compucad.server"
OLD="com.vibecad.server"   # name before the 2026-12 rename
launchctl bootout "gui/$(id -u)/$OLD" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$OLD.plist"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

if [ ! -x "$ROOT/.venv/bin/python" ]; then
  echo "Run CompuCAD.command once first (it creates .venv and installs CadQuery)."
  read -r -p "Press Return to close." _
  exit 1
fi

mkdir -p "$HOME/Library/LaunchAgents" "$ROOT/logs"
cat > "$PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$ROOT/.venv/bin/python</string>
    <string>run.py</string>
    <string>--no-browser</string>
  </array>
  <key>WorkingDirectory</key><string>$ROOT</string>
  <key>RunAtLoad</key><true/>
  <key>StandardOutPath</key><string>$ROOT/logs/server.log</string>
  <key>StandardErrorPath</key><string>$ROOT/logs/server.log</string>
</dict>
</plist>
EOF

launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
launchctl bootstrap "gui/$(id -u)" "$PLIST"
echo "CompuCAD will now start at login, and is starting now: http://127.0.0.1:8765"
echo "(macOS may ask once to allow Python to accept incoming connections or to access this folder: allow it.)"
read -r -p "Press Return to close." _
