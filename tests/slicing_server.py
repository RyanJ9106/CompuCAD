"""Test server for slicing_browser.py: the app with made-up slicer presets and the stand-in slicer, everything written to a
temp folder, no window ever. Test-only hooks are read from `<folder>/control.json` at every use:
    {"mode": FAKE_SLICER mode, "installed": bool, "delay": seconds the settings take, "rules": [rule changes | {..., "goal": only for this goal}], "realRules": the app's own rules}
    python tests/slicing_server.py <folder> <port>
"""
import json
import os
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE)]
FOLDER, PORT = Path(sys.argv[1]), int(sys.argv[2])
CONTROL = FOLDER / "control.json"

import slicing_fixtures as FX  # noqa: E402

FX.install(FOLDER)
os.environ["FORGE_NO_SLICER"] = "1"
os.environ["FAKE_SLICER_LOG"] = str(FOLDER / "runs.log")

import uvicorn  # noqa: E402

from cad import printing, server, service  # noqa: E402
from cad.slicing import presets, rules, slicer  # noqa: E402


def control():
    try:
        return json.loads(CONTROL.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def find_install(real=presets.find_install):
    return real() if control().get("installed", True) else None


def compute(project, state, base, goal, real=rules.compute):
    time.sleep(control().get("delay", 0))
    if control().get("realRules"):
        return real(project, state, base, goal)
    return [{k: v for k, v in c.items() if k != "goal"} for c in control().get("rules", []) if c.get("goal", goal) == goal]


def start(job, limit=None, wait=False, peek=False, real=slicer.start):
    mode = control().get("mode", "ok")
    if mode != os.environ.get("FAKE_SLICER"):
        os.environ["FAKE_SLICER"] = mode
        slicer.clear_cache()
    return real(job, limit, wait, peek)


presets.find_install, rules.compute, slicer.start = find_install, compute, start
printing.find_slicers = lambda: [{"key": "bambu", "label": "Bambu Studio", "path": "unused"}, {"key": "orca", "label": "OrcaSlicer", "path": "unused"}]
printing.launch = lambda *a, **k: None
(FOLDER / "projects").mkdir(exist_ok=True)
service.PROJECTS = server.PROJECTS = FOLDER / "projects"
service.EXPORTS = server.EXPORTS = FOLDER / "exports"
server.STATE_FILE = FOLDER / "cadstate.json"
service.list_projects = lambda: []
uvicorn.run(server.app, host="127.0.0.1", port=PORT, log_level="warning")
