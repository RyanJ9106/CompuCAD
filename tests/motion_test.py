"""Stage 5B (cad/assembly/joints.py limits + motion links, cad/assembly/motion.py collision stop, analysis interference).

    .venv/Scripts/python tests/motion_test.py
Exit code 0 when every check passes.
"""
import copy
import json
import math
import os
import sys
import time

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import model, service  # noqa: E402
from cad.assembly import joints, motion  # noqa: E402
from cad.core import analysis  # noqa: E402

FAILS = []
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def load(name):
    with open(os.path.join(ROOT, "tests", "regress", name), encoding="utf-8") as fh:
        p = json.load(fh)
    p.pop("expect", None)
    return p


def solved(p, overrides=None):
    state, _st, values, _e = model.rebuild(copy.deepcopy(p))
    mats, rep = joints.solve(p, values, state, overrides)
    return state, values, mats, {r["id"]: r for r in rep["joints"]}, {r["id"]: r for r in rep["motionLinks"]}


# --- limits
lid = load("motion_lid_stop_block.cadproj.json")
_s, _v, mats, js, _l = solved(lid)
check("in-range value untouched", js["j1"]["status"] == "ok" and abs(js["j1"]["values"]["rot"] - 60) < 1e-9, js["j1"].get("values"))
check("limits in the report", js["j1"]["limits"] == {"rot": {"min": 0.0, "max": 110.0, "rest": 0.0}}, js["j1"].get("limits"))
p2 = copy.deepcopy(lid)
p2["joints"][0]["value"]["rot"] = "130"
_s, _v, m130, js, _l = solved(p2)
_s, _v, m110, _j, _l = solved(lid, {"j1": {"rot": 110}})
check("130 clamps to 110 with a warning naming the joint", js["j1"]["status"] == "warning" and "Hinge" in js["j1"]["message"]
      and abs(js["j1"]["values"]["rot"] - 110) < 1e-9, js["j1"].get("message"))
check("clamped placement = the 110 placement", np.allclose(m130["c2"], m110["c2"]))
_s, _v, mneg, js, _l = solved(lid, {"j1": {"rot": -5}})
check("override below min clamps to min", abs(js["j1"]["values"]["rot"]) < 1e-9 and js["j1"]["status"] == "warning")
p3 = copy.deepcopy(lid)
p3["joints"][0]["limits"]["rot"]["min"] = "200"
_s, _v, _m, js, _l = solved(p3)
check("min above max is an error", js["j1"]["status"] == "error" and "limit" in js["j1"]["message"], js["j1"].get("message"))
pl = service.build_payload(copy.deepcopy(p2))
check("payload carries values / limits and the warning", {j["id"]: j for j in pl["joints"]}["j1"]["status"] == "warning"
      and "values" in pl["joints"][0] and "limits" in pl["joints"][0] and "order" in pl["joints"][0] and pl["joints"][0].get("parent") == "c1")

# --- motion links
ml = load("motion_link_ratio.cadproj.json")
_s, _v, mats, js, ls = solved(ml)
check("ratio 2: arm 2 turns twice as far", abs(js["j2"]["values"]["rot"] - 2 * js["j1"]["values"]["rot"]) < 1e-9, js["j2"]["values"])
check("chain: arm 3 = arm 2 * -0.5", abs(js["j3"]["values"]["rot"] + js["j1"]["values"]["rot"]) < 1e-9, js["j3"]["values"])
check("driven DOFs are marked linked", js["j2"].get("linked") == {"rot": "ml1"} and js["j3"].get("linked") == {"rot": "ml2"} and "linked" not in js["j1"])
a1 = joints.motion({"type": "revolute"}, {"rot": 30})
check("placement of arm 2 follows the linked value", np.allclose(mats["c3"][:3, :3] @ [1, 0, 0], joints.rot([0, 0, 1], 60)[:3, :3] @ [1, 0, 0]), mats["c3"][:3, :3].tolist())
_s, _v, mats2, js2, _l = solved(ml, {"j1": {"rot": 45}})
check("override of the driver moves the chain", abs(js2["j2"]["values"]["rot"] - 90) < 1e-9 and abs(js2["j3"]["values"]["rot"] + 45) < 1e-9)
pl = copy.deepcopy(ml)
pl["motionLinks"][0]["offset"] = "10"
_s, _v, _m, js3, _l = solved(pl)
check("offset adds", abs(js3["j2"]["values"]["rot"] - 70) < 1e-9)
loop = load("motion_link_loop.cadproj.json")
_s, _v, _m, js4, ls4 = solved(loop)
check("loop: every link of the cycle is an error, joints keep their stored values",
      all(ls4[k]["status"] == "error" and "loop" in ls4[k]["message"] for k in ("ml1", "ml2", "ml3")) and abs(js4["j2"]["values"]["rot"]) < 1e-9, {k: v["status"] for k, v in ls4.items()})
check("missing joint is an error", ls4["ml4"]["status"] == "error" and "does not exist" in ls4["ml4"]["message"], ls4["ml4"].get("message"))
dup = copy.deepcopy(ml)
dup["motionLinks"].append({"id": "ml9", "name": "Twice", "a": {"joint": "j3", "key": "rot"}, "b": {"joint": "j2", "key": "rot"}, "ratio": "1"})
_s, _v, _m, _j, ls5 = solved(dup)
check("a DOF driven by two links is an error / a loop", ls5["ml9"]["status"] == "error", ls5["ml9"].get("message"))
sup = copy.deepcopy(ml)
sup["motionLinks"][0]["suppressed"] = True
_s, _v, _m, js6, ls6 = solved(sup)
check("suppressed link does nothing", ls6["ml1"]["status"] == "suppressed" and abs(js6["j2"]["values"]["rot"]) < 1e-9)
bk = copy.deepcopy(ml)
bk["motionLinks"][0]["b"]["key"] = "slide"
_s, _v, _m, _j, ls7 = solved(bk)
check("unknown motion key is an error", ls7["ml1"]["status"] == "error" and "no motion" in ls7["ml1"]["message"])

# --- joint values never rebuild features
calls = {"n": 0}
orig = model.HANDLERS["box"]


def counting(*a, **k):
    calls["n"] += 1
    return orig(*a, **k)


model.HANDLERS["box"] = counting
state, _st, values, _e = model.rebuild(copy.deepcopy(lid))
n0 = calls["n"]
q = copy.deepcopy(lid)
q["joints"][0]["value"]["rot"] = "20"
q["motionLinks"] = []
model.rebuild(q)
model.HANDLERS["box"] = orig
check("changing a joint value / links rebuilds no feature", calls["n"] == n0, [n0, calls["n"]])

# --- collision stop
state, _st, values, _e = model.rebuild(copy.deepcopy(lid))
t0 = time.perf_counter()
res = motion.collide(lid, state, values, {"from": {"j1": {"rot": 0}}, "to": {"j1": {"rot": 110}}, "steps": 24, "tolerance": 0.25})
dt = (time.perf_counter() - t0) * 1000


def corner_y(deg):   # lid far top corner (ly = 30, lz = 3) about the hinge: y = 30 cos - 3 sin; contact at y = -5
    th = math.radians(deg)
    return 30 * math.cos(th) - 3 * math.sin(th)


lo, hi = 60.0, 110.0
for _ in range(60):
    mid = (lo + hi) / 2
    if corner_y(mid) > -5:
        lo = mid
    else:
        hi = mid
expected = lo
check("collision stop: hit reported with the lid and the stop", res["hit"] and {res["pairs"][0]["aName"], res["pairs"][0]["bName"]} == {"Lid", "Stop"}, res.get("pairs"))
got = res["t"] * 110
check(f"collision stop within 1 degree of the analytic contact ({expected:.2f})", res["hit"] and 0 <= expected - got < 1.0, [got, expected])
check("stop pose: poses carry the stop value", abs(res["poses"]["j1"]["rot"] - got) < 1e-9 and abs(res["values"]["j1"]["rot"] - got) < 1e-9)
print(f"      collide 0 -> 110: {dt:.0f} ms total, stats {res['stats']}")
res2 = motion.collide(lid, state, values, {"from": {"j1": {"rot": 0}}, "to": {"j1": {"rot": 80}}, "steps": 16})
check("no contact below the block: no hit, ends at the target", not res2["hit"] and abs(res2["t"] - 1.0) < 1e-9 and not res2["pairs"])
t0 = time.perf_counter()
motion.collide(lid, state, values, {"from": {"j1": {"rot": 0}}, "to": {"j1": {"rot": 110}}, "steps": 24, "tolerance": 0.25})
dt2 = (time.perf_counter() - t0) * 1000
print(f"      same path again (pair cache warm): {dt2:.0f} ms")
res3 = motion.collide(lid, state, values, {"from": {"j1": {"rot": 110}}, "to": {"j1": {"rot": 0}}, "steps": 24})
check("starting inside nothing, going back to closed: no hit", not res3["hit"])
# a part that already overlaps at the start is not a new contact
ov = copy.deepcopy(lid)
ov["components"]["c4"]["position"]["t"] = [10, -15, 20]   # intersects the box side? y -15..-5: no; shift into the lid path start
ov["components"]["c4"]["position"]["t"] = [10, 0, 20]   # inside the closed lid and the box from the start
state_o, _s2, values_o, _e2 = model.rebuild(copy.deepcopy(ov))
res4 = motion.collide(ov, state_o, values_o, {"from": {"j1": {"rot": 0}}, "to": {"j1": {"rot": 110}}, "steps": 12})
check("overlap at the start is ignored (stays inside, no hit against what it already overlaps)", not any(p["aName"] == "Box" or p["bName"] == "Box" for p in res4["pairs"]), res4["pairs"])

# --- motion link in the collision path: the driven joint moves with the driver
state, _st, values, _e = model.rebuild(copy.deepcopy(ml))
res5 = motion.collide(ml, state, values, {"from": {"j1": {"rot": 0}}, "to": {"j1": {"rot": 90}}, "steps": 6})
check("collide reports the linked values at the end pose", abs(res5["values"]["j2"]["rot"] - 180) < 1e-9 and abs(res5["values"]["j3"]["rot"] + 90) < 1e-9, res5["values"])

# --- interference per placed component
box_lid = copy.deepcopy(lid)
box_lid["joints"][0]["value"]["rot"] = "0"
box_lid["components"]["c4"]["position"]["t"] = [10, 5, 15]   # a block through the closed lid and the box top
res = service.interference_payload(box_lid)
names = {tuple(sorted((p["aName"], p["bName"]))): p for p in res["pairs"]}
check("interference lists component pairs", res.get("components") is True and ("Box", "Stop") in names and ("Lid", "Stop") in names, list(names))
bs = names.get(("Box", "Stop"))
check("pair volume = overlap of the placed bodies", bs is not None and abs(bs["volume"] - 20 * 10 * 5) < 1e-3, bs and bs["volume"])
check("pair carries meshes and body rows", bs is not None and bs["meshes"] and bs["bodies"][0]["a"] in ("b1", "b4"), bs and len(bs["meshes"]))
check("box and closed lid only touch: no pair", ("Box", "Lid") not in names)
res_open = service.interference_payload(lid)
check("hinged open at 60 clear of the block: no pairs", not res_open["pairs"], res_open["pairs"])
st0 = dict(analysis.PAIR_STATS)
service.interference_payload(box_lid)
check("pair cache: the second run only re-intersects the overlapping pairs (for their meshes)",
      analysis.PAIR_STATS["intersections"] - st0["intersections"] <= 2 and analysis.PAIR_STATS["hits"] > st0["hits"], analysis.PAIR_STATS)

print()
if FAILS:
    print(f"{len(FAILS)} FAILED: {FAILS}")
    sys.exit(1)
print("all motion checks passed")
