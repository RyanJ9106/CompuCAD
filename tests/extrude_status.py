"""Extrude rebuild-status extras (Stage 1A): `participants`, `operationResolved`, `autoFlip`.

    .venv/Scripts/python tests/extrude_status.py      (exit code 0 = pass)
"""
from __future__ import annotations

import copy
import json
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from cad import model  # noqa: E402

REG = ROOT / "tests" / "regress"
fails = []


def check(cond, msg):
    print(("ok   " if cond else "FAIL ") + msg)
    if not cond:
        fails.append(msg)


def statuses(name, params=None, edit=None):
    p = json.loads((REG / f"{name}.cadproj.json").read_text(encoding="utf-8"))
    p = copy.deepcopy(p)
    for k, v in (params or {}).items():
        p["parameters"][k] = {"expr": v}
    if edit:
        edit(p)
    _state, sts, _v, _e = model.rebuild(p)
    return {s["id"]: s for s in sts}


# auto operation: join up, cut down, new body far away; participants = existing bodies the boolean changed
st = statuses("extrude_auto_operation")
check(st["ex2"].get("operationResolved") == "join", f"auto up -> join ({st['ex2'].get('operationResolved')})")
check(st["ex2"].get("participants") == ["ex1"], f"join participants = ['ex1'] ({st['ex2'].get('participants')})")
check(st["ex3"].get("operationResolved") == "new", f"auto far away -> new ({st['ex3'].get('operationResolved')})")
check(st["ex3"].get("participants") == [], f"new body has no participants ({st['ex3'].get('participants')})")
st = statuses("extrude_auto_operation", {"d": "-5"})
check(st["ex2"].get("operationResolved") == "cut", f"auto down -> cut ({st['ex2'].get('operationResolved')})")
check(st["ex2"].get("participants") == ["ex1"], "cut participants = ['ex1']")

# auto direction (flip absent) is reported; explicit flip:false is not auto-flipped
st = statuses("extrude_flip_explicit_vs_auto")
check(st["ex3"].get("autoFlip") is True, "flip absent + cut on a top-face sketch -> autoFlip")
check(not st["ex2"].get("autoFlip"), "flip false -> no autoFlip")
check(st["ex2"].get("participants") == [], "cut that removed nothing has no participants")

# an explicit target list is honoured and reported
st = statuses("base_extrude_cut_target")
ex = [s for k, s in st.items() if s.get("participants")]
check(bool(ex), "cut with targets reports participants")

# status keys do not leak into the next feature's status
st = statuses("extrude_auto_operation")
check("participants" not in st["sk3"], "sketch after an extrude carries no participants")

print("FAILED: " + "; ".join(fails) if fails else "all extrude status checks passed")
sys.exit(1 if fails else 0)
