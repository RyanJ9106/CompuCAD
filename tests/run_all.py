"""Run every backend test: the legacy scripts/projects plus the regression corpus (tests/regress).

    .venv/Scripts/python tests/run_all.py            # everything
    .venv/Scripts/python tests/run_all.py --strict   # also fail on XPASS (stale xfail markers)
    .venv/Scripts/python tests/run_all.py -v         # pass -v to `cadctl test` (mismatch details for XFAIL)

Exit code 0 only when every step passes. Each step runs in its own interpreter (same Python as this
script) from the repository root, so `cad` is imported from this checkout.
"""
from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PY = sys.executable

# A legacy script fails when it exits non-zero, prints a traceback, reports a feature status 'error'
# (lines like "th   error   message") or an invalid body ("valid False" / "valid=False").
_BAD_LINE = re.compile(r"^\s*\S+\s+error\b|valid[ =]False|^Traceback", re.M)


def _legacy_check(out: str) -> list[str]:
    return [m.group(0).strip() for m in _BAD_LINE.finditer(out)]


STEPS = [
    ("tests/smoke.py", [PY, "tests/smoke.py"], _legacy_check),
    ("tests/all_features.py", [PY, "tests/all_features.py"], _legacy_check),
    ("cadctl build tests/new_features.cadproj.json", [PY, "cadctl.py", "build", "tests/new_features.cadproj.json"], _legacy_check),
    ("cadctl build tests/sketch_tools_test.cadproj.json", [PY, "cadctl.py", "build", "tests/sketch_tools_test.cadproj.json"], _legacy_check),
    ("tests/f1_results.py", [PY, "tests/f1_results.py"], None),
    ("tests/preview_payload.py", [PY, "tests/preview_payload.py"], None),  # F3 dialog preview payload (exit code)
    ("tests/refs_test.py", [PY, "tests/refs_test.py"], None),
    ("tests/extrude_status.py", [PY, "tests/extrude_status.py"], None),  # 1A extrude status extras
    ("tests/hole_thread_test.py", [PY, "tests/hole_thread_test.py"], None),  # 1D: ISO thread form, size detection, coil
    ("tests/fillet_adv_test.py", [PY, "tests/fillet_adv_test.py"], None),  # 2D: max-size cache, faulty contour crash
    ("tests/naming_test.py", [PY, "tests/naming_test.py"], None),  # 3.0: face names in payload / refs / cache
    ("tests/fillet_live_test.py", [PY, "tests/fillet_live_test.py"], None),  # 3C: feature sets, geometric max-size cache
    ("tests/press_pull_modify_test.py", [PY, "tests/press_pull_modify_test.py"], None),  # 3A: press pull modify existing feature
    ("tests/pattern3b_test.py", [PY, "tests/pattern3b_test.py"], None),  # 3B: face -> feature provenance, deltas
    ("tests/print_test.py", [PY, "tests/print_test.py"], None),  # 3D printing: orient, plates, checks, 3MF
    ("tests/solver_test.py", [PY, "tests/solver_test.py"], None),  # 4C: clustered solver vs the pre-4C one, drag, conflict checks
    ("tests/assembly_core_test.py", [PY, "tests/assembly_core_test.py"], None),  # 5.0: components payload, placed export / interference
    ("tests/joints_test.py", [PY, "tests/joints_test.py"], None),  # 5A: joints payload, motion data, no rebuild on joint edits
    ("tests/motion_test.py", [PY, "tests/motion_test.py"], None),  # 5B: joint limits, motion links, collision stop, interference
    ("tests/linked_test.py", [PY, "tests/linked_test.py"], None),  # 5C: linked components, instances, BOM
    ("tests/export_assembly_test.py", [PY, "tests/export_assembly_test.py"], None),  # 5D: STEP assembly, per-component export, print grouping
    ("tests/library_test.py", [PY, "tests/library_test.py"], None),  # 5E: parts library presets (hinge clearance, boss, lip, fasteners)
    ("tests/drawing_test.py", [PY, "tests/drawing_test.py"], None),  # 6.0: drawing views, alignment, names, PDF / DXF export, cache, fallback
    ("tests/drawing_section_test.py", [PY, "tests/drawing_section_test.py"], None),  # 6A: section / detail views, hatch, arrows, export
    ("tests/drawing_dims_test.py", [PY, "tests/drawing_dims_test.py"], None),  # 6B: dimensions, callouts, centre marks, notes, orphans, DXF DIMENSION
    ("tests/drawing_asm_test.py", [PY, "tests/drawing_asm_test.py"], None),  # 6C: parts list, balloons, auto-balloon, component views / drawing, instances, export
    ("tests/drawing_quick_test.py", [PY, "tests/drawing_quick_test.py"], None),  # 6D: quick drawing, sheets, multi-page PDF, flat DXF of faces / sketches
    ("tests/sim_test.py", [PY, "tests/sim_test.py"], None),  # 7.0: strength check: analytic cases, units, load cases by name, worker / cache / cancel, timings
    ("tests/sim_print_test.py", [PY, "tests/sim_print_test.py"], None),  # 7B: layered stiffness, infill, material overrides, try orientations
    ("tests/sim_limits_test.py", [PY, "tests/sim_limits_test.py"], None),  # 7C: burst pressure, snap fit strain, sweeps, PDF report
    ("tests/sim_speed_test.py", [PY, "tests/sim_speed_test.py"], None),  # 8B: cached mesh / solver re-use rules, same answer as fresh, warm worker, phases
    ("tests/autosave_test.py", [PY, "tests/autosave_test.py"], None),  # the file watcher never reloads the app's own saves
    ("tests/slicing_test.py", [PY, "tests/slicing_test.py"], None),  # 9.0: slicer presets, 3MF with settings, background slice + echo check
    ("tests/slicing_rules_test.py", [PY, "tests/slicing_rules_test.py"], None),  # 9A: rules: one part per rule, goals, per-part split, real slices
    ("tests/fins_test.py", [PY, "tests/fins_test.py"], None),  # 10: break-away fins: exact clearances, coverage, files, outer walls in real slices
    ("tests/slicing_compare_test.py", [PY, "tests/slicing_compare_test.py"], None),  # 9C: goals side by side, strength per row, lightest that holds, real slices
    ("tests/perf_budget.py", [PY, "tests/perf_budget.py"], None),  # 8A: speed budget of open / edit / drag / print / export / drawing
]


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--strict", action="store_true", help="XPASS in the regression corpus counts as a failure")
    ap.add_argument("-v", "--verbose", action="store_true", help="verbose regression output")
    ap.add_argument("--timeout", type=float, default=1800, help="per-step timeout in seconds (the corpus is slow on a loaded machine)")
    a = ap.parse_args()

    # children write UTF-8 (messages contain e.g. en dashes); never crash on a console that cannot show them
    env = dict(os.environ, PYTHONIOENCODING="utf-8")
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    reg = [PY, "cadctl.py", "test", "tests/regress"] + (["--strict"] if a.strict else []) + (["-v"] if a.verbose else [])
    steps = STEPS + [("cadctl test tests/regress", reg, None)]
    results = []
    t0 = time.time()
    for name, cmd, check in steps:
        print(f"=== {name}", flush=True)
        ts = time.time()
        try:
            p = subprocess.run(cmd, cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace",
                               timeout=a.timeout, env=env)
            out, code = p.stdout + p.stderr, p.returncode
        except subprocess.TimeoutExpired as exc:
            out, code = f"{exc.stdout or ''}{exc.stderr or ''}\nTIMEOUT after {a.timeout}s", -1
        problems = check(p.stdout) if check and code != -1 else []
        ok = code == 0 and not problems
        if check is None:
            print(out.rstrip())  # the regression harness output is the report
        elif not ok:
            print(out.rstrip())
            for pr in problems:
                print(f"  !! {pr}")
        print(f"--- {'PASS' if ok else 'FAIL'} {name}  (exit {code}, {time.time() - ts:.1f}s)\n", flush=True)
        results.append((name, ok))
    print("=" * 72)
    for name, ok in results:
        print(f"{'PASS' if ok else 'FAIL'}  {name}")
    nfail = sum(not ok for _, ok in results)
    print(f"{len(results) - nfail}/{len(results)} steps passed in {time.time() - t0:.1f}s")
    return 1 if nfail else 0


if __name__ == "__main__":
    sys.exit(main())
