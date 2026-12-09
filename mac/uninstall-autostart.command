#!/bin/bash
# Stop the CompuCAD background server and remove its login item (undoes mac/install-autostart.command).
LABEL="com.compucad.server"
OLD="com.vibecad.server"   # name before the 2026-12 rename
launchctl bootout "gui/$(id -u)/$OLD" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$OLD.plist"
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
rm -f "$HOME/Library/LaunchAgents/$LABEL.plist"
echo "CompuCAD no longer starts at login (and the background server is stopped)."
read -r -p "Press Return to close." _
