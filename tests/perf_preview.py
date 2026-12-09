"""Preview latency benchmark (roadmap 2I): simulate dragging a handle of every draggable feature.

    python tests/perf_preview.py [project files ...] [--steps 8] [--mode before|after|both] [--json out.json]
    python tests/perf_preview.py --check 300      # exit 1 when the preview p95 of a single-body part > 300 ms

For each feature that has a drag handle (extrude distance, revolve angle, fillet radius, ...) the script
does what the browser does while the user drags: it opens the dialog (one warm-up payload), then changes the
dragged value `--steps` times and asks for `build_payload(project, have, upto, preview=<fid>)` each time,
with `have` = the mesh keys the client already holds. Mode 'before' is a selection field active
(upto = the feature, result shown as preview), 'after' the result displayed (upto = feature + 1).
It prints per-feature p50 / p95 / max (ms) and the payload's timing breakdown (rebuild, preview, stats,
mesh, sketches), then the overall preview p95, split into single-body and multi-body parts.
Projects are deep-copied: the files are only read.
"""
from __future__ import annotations

import argparse
import copy
import glob
import json
import math
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cad import service  # noqa: E402
from cad.model import _CACHE  # noqa: E402
from cad.params import evaluate, resolve_parameters  # noqa: E402

# feature type -> the field its main handle drags
DRAG_KEYS = {
    "extrude": "distance", "revolve": "angle", "fillet": "radius", "chamfer": "distance", "hole": "depth",
    "press_pull": "distance", "offset_face": "distance", "shell": "thickness", "coil": "pitch", "thread": "length",
    "cylinder": "height", "draft": "angle", "rib": "thickness", "scale": "factor", "sphere": "radius",
}


def _num(v, values):
    if isinstance(v, (int, float)):
        return float(v)
    try:
        return float(evaluate(str(v), values))
    except Exception:  # noqa: BLE001
        return None


def _pct(vals, q):
    vals = sorted(vals)
    return round(vals[min(len(vals) - 1, max(0, int(math.ceil(q / 100.0 * len(vals))) - 1))], 1) if vals else None


def drag_feature(project, i, steps, mode, salt=0):
    """Returns (list of per-step timing dicts incl. 'wall') or None when the feature has no drag key."""
    f = project["features"][i]
    key = DRAG_KEYS.get(f.get("type"))
    if not key or f.get("suppressed"):
        return None
    values, _ = resolve_parameters(project.get("parameters", {}))
    v0 = _num(f.get(key, None), values)
    if v0 is None or v0 == 0:
        return None
    upto = i if mode == "before" else i + 1
    have: set = set()

    def call():
        t = time.perf_counter()
        p = service.build_payload(project, sorted(have), upto, f["id"])
        wall = (time.perf_counter() - t) * 1000.0
        for b in p["bodies"]:
            have.add(b["key"])
        for b in (p.get("preview") or {}).get("bodies", []) or []:
            have.add(b["key"])
        st = next((s for s in p["features"] if s["id"] == f["id"]), {})
        return {**p.get("timing", {}), "wall": round(wall, 1), "status": st.get("status")}

    orig = f.get(key)
    try:
        call()  # dialog open (warm-up)
        out = []
        for k in range(1, steps + 1):
            f[key] = round(v0 * (1 + 0.04 * k + 0.0131 * salt), 4)   # a small drag step, never repeated (cache)
            out.append(call())
        return out
    finally:
        f[key] = orig


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("projects", nargs="*")
    ap.add_argument("--steps", type=int, default=8)
    ap.add_argument("--mode", choices=["before", "after", "both"], default="both")
    ap.add_argument("--json", help="write all records here")
    ap.add_argument("--check", type=float, help="fail when the single-body preview p95 exceeds this (ms)")
    a = ap.parse_args()
    paths = a.projects or sorted(glob.glob(str(ROOT / "projects" / "*.cadproj.json")))
    modes = ["before", "after"] if a.mode == "both" else [a.mode]
    allrec, single, multi = [], [], []
    for path in paths:
        proj = service.load_project(path)
        _CACHE.clear()
        t = time.perf_counter()
        full = service.build_payload(copy.deepcopy(proj))
        print(f"\n== {Path(path).name}: {len(proj['features'])} features, {len(full['bodies'])} bodies, "
              f"cold full rebuild {round((time.perf_counter() - t) * 1000)} ms")
        nb = len(full["bodies"])
        for i, f in enumerate(proj["features"]):
            for mode in modes:
                work = copy.deepcopy(proj)
                recs = drag_feature(work, i, a.steps, mode, salt=modes.index(mode))
                if not recs:
                    continue
                walls = [r["wall"] for r in recs]
                avg = {k: round(sum(r.get(k, 0) for r in recs) / len(recs), 1)
                       for k in ("rebuild", "pv_rebuild", "pv_tool", "pv_bodies", "stats", "mesh", "sketches")}
                sts = sorted({r["status"] for r in recs})
                print(f"  {f['id']:<10} {f['type']:<10} {mode:<6} p50 {_pct(walls, 50):>7}  p95 {_pct(walls, 95):>7}  "
                      f"max {max(walls):>7}  avg {avg}  {'/'.join(map(str, sts))}")
                for r in recs:
                    r.update(project=Path(path).name, feature=f["id"], type=f["type"], mode=mode, bodies=nb)
                allrec += recs
                (single if nb == 1 else multi).extend(walls)
    print("\nOverall preview wall time (ms):")
    for name, vals in (("single-body parts", single), ("multi-body parts", multi), ("all", single + multi)):
        if vals:
            print(f"  {name:<18} n={len(vals):<4} p50 {_pct(vals, 50)}  p95 {_pct(vals, 95)}  max {max(vals)}")
    if a.json:
        Path(a.json).write_text(json.dumps(allrec, indent=1), encoding="utf-8")
    if a.check is not None and single and _pct(single, 95) > a.check:
        print(f"FAIL: single-body preview p95 {_pct(single, 95)} ms > {a.check} ms")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
