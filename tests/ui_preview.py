"""Headless-browser acceptance test for the feature preview / inline dialog status (roadmap F3).

Needs a running CompuCAD server (FORGE_URL, default http://127.0.0.1:8765/) and drives headless Edge through
tests/browser.py (FORGE_CDP picks the debug port). Example from a worktree:

    .venv/Scripts/python run.py --no-browser --port 8825            (in the background)
    set FORGE_URL=http://127.0.0.1:8825/ & set FORGE_CDP=9825
    .venv/Scripts/python tests/ui_preview.py [out_dir]

Checks (picks go through Viewer.pickAt + App.handlePick, i.e. the canvas click path minus the DOM event):
  1. Fillet on a box, pick one edge: selectionHighlights() == 1, the box is displayed before the fillet,
     the preview is an orange translucent non-depth-writing mesh, and the box is ghosted.
  2. Clicking the same edge again deselects it (it is still pickable while the preview is shown).
  3. Radius 50: red status banner with the error, OK disabled, Enter does not close the dialog.
  4. Extrude cut on a face sketch: red translucent tool body.
  5. Cancel clears the preview and restores the body material.
Exit code 1 on any failure; screenshots are written to out_dir (default: a temp dir).
"""
from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PROJECT = {
    "format": "cadproj", "version": 1, "name": "ui_preview", "units": "mm", "material": "PLA", "parameters": {},
    "features": [
        {"id": "b1", "type": "box", "size": [40, 30, 10], "position": [0, 0, 0], "centered": True, "operation": "new"},
        {"id": "sk1", "type": "sketch", "plane": {"ref": "face", "point": [0, 0, 10], "normal": [0, 0, 1]},
         "points": {"p1": [0, 0]}, "entities": [{"id": "c1", "type": "circle", "c": "p1", "r": 5}],
         "constraints": [{"type": "coincident", "a": "p1", "b": "O"}, {"type": "radius", "e": "c1", "value": "5"}]},
        {"id": "ex1", "type": "extrude", "sketch": "sk1", "profiles": "auto", "extent": "distance", "distance": 6,
         "flip": True, "operation": "cut"},
    ],
    "bodies": {}, "rollback": None,
}

SETUP = """(async()=>{
  window.W = (ms) => new Promise((r) => setTimeout(r, ms));
  window.pickW = (x, y, z) => { const v = app.viewer, s = v.toScreen(v.target.clone().set(x, y, z)), r = v.canvas.getBoundingClientRect();
    return v.pickAt({ clientX: r.left + s.x, clientY: r.top + s.y }); };
  window.click3 = async (x, y, z) => { const h = pickW(x, y, z); app.handlePick(h, {}); await W(1500); return h; };
  window.okBtn = () => app.dialog.el.querySelector('[data-a=ok]');
  window.pvKids = () => app.viewer.featurePreview.children.map((o) => ({ role: o.userData.role, color: o.material.color.getHexString(),
    opacity: o.material.opacity, transparent: o.material.transparent, depthWrite: o.material.depthWrite }));
  await app.open(%(path)s);
  app.project.rollback = 1;   // fillet goes between the box and the sketch
  await app.rebuild();
  return { bodies: app.payload.bodies.length };
})()"""

STEP_PICK = """(async()=>{
  app.openFeatureDialog('fillet'); await W(1500);
  const h = await click3(0, -15, 10);
  const b1 = app.viewer.bodies.get('b1');
  return { hit: h && h.kind, items: app.dialog.f.edges.items.length, hl: app.dialog.selectionHighlights().length,
    displayedVolume: app.payload.bodies[0].stats.volume, pv: app.viewer.previewState, kids: pvKids(),
    ghostOpacity: b1.mesh.material.opacity, banner: app.dialog.errEl.className, okDisabled: okBtn().disabled };
})()"""

STEP_DESELECT = """(async()=>{
  const h = await click3(0, -15, 10);
  const r = { hit: h && h.kind, items: app.dialog.f.edges.items.length, hl: app.dialog.selectionHighlights().length };
  await click3(0, -15, 10);
  r.reselected = app.dialog.selectionHighlights().length;
  app.dialog.f.radius = 50; app.dialog.change(true); await W(2000);
  r.banner = app.dialog.errEl.className; r.msg = app.dialog.errEl.textContent; r.okDisabled = okBtn().disabled;
  r.timeline = app.payload.features.find((f) => f.id === app.dialog.f.id).status;
  return r;
})()"""

STEP_CUT = """(async()=>{
  const r = { stillOpen: !!app.dialog };
  app.closeDialog(false); await W(1200);
  r.closed = !app.dialog; r.kidsAfterCancel = app.viewer.featurePreview.children.length;
  r.opacityAfterCancel = app.viewer.bodies.get('b1').mesh.material.opacity;
  app.project.rollback = null; await app.rebuild();
  app.openFeatureDialog('extrude', app.project.features.find((f) => f.id === 'ex1')); await W(2000);
  r.pv = app.viewer.previewState; r.kids = pvKids();
  r.displayedVolume = app.payload.bodies[0].stats.volume;
  r.banner = app.dialog.errEl.className;
  return r;
})()"""


def run(out_dir: Path):
    out_dir.mkdir(parents=True, exist_ok=True)
    proj = out_dir / "ui_preview.cadproj.json"
    proj.write_text(json.dumps(PROJECT, indent=1), encoding="utf-8")
    args = [sys.executable, str(ROOT / "tests" / "browser.py"), str(out_dir / "final.png"),
            SETUP % {"path": json.dumps(str(proj).replace("\\", "/"))},
            STEP_PICK, f"@shot {out_dir / 'fillet_preview.png'}",
            STEP_DESELECT, f"@shot {out_dir / 'fillet_error.png'}", "@key Enter",
            "({ stillOpen: !!app.dialog })",
            STEP_CUT, f"@shot {out_dir / 'cut_tool.png'}"]
    p = subprocess.run(args, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=300)
    results = [json.loads(line[3:]) for line in p.stdout.splitlines() if line.startswith("=> ")]
    errors = [line for line in p.stdout.splitlines() if line.startswith(("JS ERROR", "EXCEPTION", "console.error"))]
    return results, errors, p.stdout + p.stderr


def main():
    out_dir = Path(sys.argv[1]) if len(sys.argv) > 1 else Path(tempfile.mkdtemp(prefix="ui_preview_"))
    results, errors, log = run(out_dir)
    fails = []

    def check(name, cond, detail=None):
        print(f"{'ok  ' if cond else 'FAIL'} {name}" + ("" if cond or detail is None else f"  ({detail})"))
        if not cond:
            fails.append(name)

    if len(results) != 5:
        print(log)
        print(f"FAIL expected 5 step results, got {len(results)}")
        return 1
    _setup, pick, desel, enter, cut = results
    orange = [k for k in pick["kids"] if k["role"] == "result"]
    check("pick: one edge hit and selected", pick["hit"] == "edge" and pick["items"] == 1, pick)
    check("pick: selectionHighlights() == 1", pick["hl"] == 1, pick["hl"])
    check("pick: displayed (pickable) box is the model before the fillet", abs(pick["displayedVolume"] - 12000) < 1e-6, pick["displayedVolume"])
    check("pick: preview mode 'before', box ghosted", pick["pv"]["mode"] == "before" and pick["pv"]["ghosted"] == ["b1"] and pick["ghostOpacity"] < 0.5, pick)
    check("pick: preview mesh orange, translucent, no depth write",
          len(orange) == 1 and orange[0]["color"] == "ff8c1a" and orange[0]["transparent"] and orange[0]["opacity"] < 1 and not orange[0]["depthWrite"], orange)
    check("pick: no status banner, OK enabled", pick["banner"].endswith("hidden") and not pick["okDisabled"], pick)
    check("deselect: clicking the edge again removes it", desel["hit"] == "edge" and desel["items"] == 0 and desel["hl"] == 0, desel)
    check("reselect works", desel["reselected"] == 1, desel["reselected"])
    check("radius 50: red banner with the error", "err" in desel["banner"].split() and desel["msg"], desel)
    check("radius 50: OK disabled", desel["okDisabled"] is True)
    check("radius 50: timeline shows the error", desel["timeline"] == "error", desel["timeline"])
    check("radius 50: Enter does not commit", enter["stillOpen"] is True)
    check("cancel: dialog closed, preview cleared, body opaque again",
          cut["closed"] and cut["kidsAfterCancel"] == 0 and cut["opacityAfterCancel"] == 1, cut)
    tool = [k for k in cut["kids"] if k["role"] == "tool"]
    check("extrude cut: red translucent tool", len(tool) == 1 and tool[0]["color"] == "e5534b" and tool[0]["opacity"] < 1 and not tool[0]["depthWrite"], cut["kids"])
    check("extrude cut: op cut, box ghosted, uncut box displayed",
          cut["pv"]["op"] == "cut" and cut["pv"]["ghosted"] == ["b1"] and abs(cut["displayedVolume"] - 12000) < 1e-6, cut)
    check("no JS errors / exceptions", not errors, errors)
    print(f"screenshots: {out_dir}")
    print("FAILED: " + ", ".join(fails) if fails else "all UI preview checks passed")
    return 1 if fails else 0


if __name__ == "__main__":
    sys.exit(main())
