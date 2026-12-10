"""Stage 5C backend: linked components, instances, BOM (cad/assembly/linked.py).

    .venv/Scripts/python tests/linked_test.py
Exit code 0 when every check passes. Uses temp source projects (absolute paths); the break-link BREP files it
writes under imports/ are removed again.
"""
import copy
import json
import os
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
from cad import service  # noqa: E402
from cad.assembly import linked  # noqa: E402
from cad.model import rebuild  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def src_project(w=20, material="PETG"):
    return {"format": "cadproj", "version": 1, "name": "Screw", "units": "mm", "material": material,
            "parameters": {"w": {"expr": str(w)}}, "rollback": None, "bodies": {"b1": {"color": "#aa3333"}},
            "features": [{"id": "b1", "type": "box", "size": ["w", 10, 10], "position": [0, 0, 0], "operation": "new"}]}


def asm_project(file, **extra):
    p = {"format": "cadproj", "version": 1, "name": "Asm", "units": "mm", "material": "PLA", "parameters": {},
         "features": [{"id": "base", "type": "box", "size": [50, 50, 5], "position": [0, 0, 0], "operation": "new", "component": "c0"}],
         "bodies": {}, "rollback": None,
         "components": {"c0": {"name": "Base", "grounded": True, "bodies": ["base"]},
                        "c1": {"name": "Screw", "source": {"file": file}, "position": {"t": [0, 0, 10], "r": [0, 0, 0]}}}}
    p.update(extra)
    return p


def save(path, data):
    with open(path, "w", encoding="utf-8") as fh:
        json.dump(data, fh)


tmp = tempfile.mkdtemp(prefix="linked_test_")
src = os.path.join(tmp, "Screw.cadproj.json")
save(src, src_project(20))

# --- linked component
p = asm_project(src)
pl = service.build_payload(p)
ids = [b["id"] for b in pl["bodies"]]
check("linked body id <cid>:<source id>", "c1:b1" in ids and "base" in ids, ids)
comp = {c["id"]: c for c in pl["components"]}
check("component lists the linked body + source", comp["c1"]["bodies"] == ["c1:b1"] and comp["c1"].get("source") == src, comp["c1"])
check("bodyComponent", pl["bodyComponent"].get("c1:b1") == "c1", pl["bodyComponent"])
bb = next(b for b in pl["bodies"] if b["id"] == "c1:b1")
check("linked body is the source's box (w = 20)", abs(bb["stats"]["size"][0] - 20) < 1e-6, bb["stats"]["size"])
check("source colour kept", bb["color"] == "#aa3333", bb["color"])
check("placement of the linked component", abs(pl["placements"]["c1"][11] - 10) < 1e-9)

# a feature cannot touch the linked body: a cut without targets only touches its own component
p2 = copy.deepcopy(p)
p2["features"].append({"id": "cb", "type": "box", "size": [5, 5, 50], "position": [2, 2, -20], "operation": "cut", "component": "c0"})
st, sts, _v, _e = rebuild(p2)
check("cut does not reach the linked body", next(b for b in st.bodies if b["id"] == "c1:b1")["shape"].Volume() > 1999, None)

# change the source file's parameter: the linked bodies follow
n0 = linked.BUILD_COUNT["n"]
service.build_payload(p)
check("unchanged source is not rebuilt", linked.BUILD_COUNT["n"] == n0)
save(src, src_project(35))
pl = service.build_payload(p)
bb = next(b for b in pl["bodies"] if b["id"] == "c1:b1")
check("changed source file -> linked body changes", abs(bb["stats"]["size"][0] - 35) < 1e-6, bb["stats"]["size"])
check("source rebuilt once for the change", linked.BUILD_COUNT["n"] == n0 + 1)

# parameter override
p3 = copy.deepcopy(p)
p3["components"]["c1"]["source"]["parameters"] = {"w": "w_asm", "nope": "1"}
p3["parameters"] = {"w_asm": {"expr": "12"}}
pl = service.build_payload(p3)
# overrides are expressions of the SOURCE project: a literal works, an assembly parameter does not
p3["components"]["c1"]["source"]["parameters"] = {"w": "12", "nope": "1"}
pl = service.build_payload(p3)
bb = next(b for b in pl["bodies"] if b["id"] == "c1:b1")
check("parameter override", abs(bb["stats"]["size"][0] - 12) < 1e-6, bb["stats"]["size"])
c1 = {c["id"]: c for c in pl["components"]}["c1"]
check("unknown override = warning", c1.get("status") == "warning" and "nope" in c1.get("message", ""), c1)

# missing source: component error, model still builds
p4 = asm_project(os.path.join(tmp, "missing.cadproj.json"))
pl = service.build_payload(p4)
c1 = {c["id"]: c for c in pl["components"]}["c1"]
check("missing source = component error", c1.get("status") == "error" and "not found" in c1.get("message", ""), c1)
check("model still builds", [b["id"] for b in pl["bodies"]] == ["base"] and all(f["status"] == "ok" for f in pl["features"]))
bad = os.path.join(tmp, "bad.cadproj.json")
open(bad, "w").write("{not json")
c1 = {c["id"]: c for c in service.build_payload(asm_project(bad))["components"]}["c1"]
check("unreadable source = component error", c1.get("status") == "error", c1)
selfl = os.path.join(tmp, "Loop.cadproj.json")
save(selfl, asm_project(selfl))
c1 = {c["id"]: c for c in service.build_payload(asm_project(selfl))["components"]}["c1"]
check("circular link does not hang", c1.get("status") in ("error", "warning"), c1)

# --- instances: 3 of one linked screw share one build
save(src, src_project(22))
p5 = asm_project(src)
p5["components"]["c2"] = {"name": "Screw (2)", "instanceOf": "c1", "position": {"t": [20, 0, 10], "r": [0, 0, 0]}}
p5["components"]["c3"] = {"name": "Screw (3)", "instanceOf": "c1", "position": {"t": [40, 0, 10], "r": [0, 0, 0]}}
n0 = linked.BUILD_COUNT["n"]
pl = service.build_payload(p5)
ids = [b["id"] for b in pl["bodies"]]
check("instance bodies", ids == ["base", "c1:b1", "c2:b1", "c3:b1"], ids)
check("3 screws = 1 source build", linked.BUILD_COUNT["n"] - n0 == 1, linked.BUILD_COUNT["n"] - n0)
keys = {b["key"] for b in pl["bodies"] if b["id"] != "base"}
check("instances share the body key", len(keys) == 1, list(keys))
check("mesh sent once", sum(1 for b in pl["bodies"] if b.get("mesh")) == 2, [b["id"] for b in pl["bodies"] if b.get("mesh")])
check("instance components point at the original", {c["id"]: c.get("instanceOf") for c in pl["components"]}["c3"] == "c1")
check("bodyComponent of instances", pl["bodyComponent"]["c3:b1"] == "c3")
check("instances have their own placement", abs(pl["placements"]["c3"][3] - 40) < 1e-9)
shapes = {b["id"]: b["shape"] for b in rebuild(p5)[0].bodies}
check("instances share the shape", shapes["c2:b1"] is shapes["c1:b1"] and shapes["c3:b1"] is shapes["c1:b1"])
# interference: placed instances at x = 0 / 20 / 40, width 20: touching only
inter = service.interference_payload(p5)
check("interference sees the occurrences", inter["bodies"] == 4, inter["bodies"])
# export: one solid per occurrence, placed
out = os.path.join(tmp, "asm.stl")
service.export_bodies(p5, "stl", out)
check("export writes", os.path.getsize(out) > 0)

# instance of an in-project component
p6 = asm_project(src)
p6["components"]["c1"] = {"name": "Own", "bodies": ["own"], "position": {"t": [0, 0, 10], "r": [0, 0, 0]}}
p6["features"].append({"id": "own", "type": "box", "size": [10, 10, 10], "position": [0, 0, 0], "operation": "new", "component": "c1"})
p6["components"]["c2"] = {"name": "Own (2)", "instanceOf": "c1", "position": {"t": [20, 0, 10], "r": [0, 0, 0]}}
pl = service.build_payload(p6)
check("instance of an in-project component", [b["id"] for b in pl["bodies"]] == ["base", "own", "c2:own"], [b["id"] for b in pl["bodies"]])
p6["features"][1]["size"] = [10, 10, 30]       # editing the original updates all instances
pl = service.build_payload(p6)
check("editing the original updates the instance",
      all(abs(b["stats"]["size"][2] - 30) < 1e-6 for b in pl["bodies"] if b["id"] in ("own", "c2:own")))
p7 = copy.deepcopy(p6)
p7["components"]["c2"]["instanceOf"] = "nope"
c2 = {c["id"]: c for c in service.build_payload(p7)["components"]}["c2"]
check("dangling instanceOf = error", c2.get("status") == "error", c2)

# --- BOM
b = service.bom_payload(p5)
rows = {r["name"]: r for r in b["rows"]}
check("BOM: screw count 3", rows["Screw"]["count"] == 3, b["rows"])
check("BOM: instances are not separate rows", "Screw (2)" not in rows and "Screw (3)" not in rows)
check("BOM: material of the source", rows["Screw"]["material"] == "PETG", rows["Screw"])
check("BOM: volume / mass", abs(rows["Screw"]["volume"] - 2200) < 1e-6 and abs(rows["Screw"]["mass"] - 2200 / 1000 * 1.27) < 1e-3, rows["Screw"])
check("BOM: total mass", abs(rows["Screw"]["totalMass"] - 3 * rows["Screw"]["mass"]) < 1e-3)
check("BOM: source file", rows["Screw"]["source"] == src)
check("BOM: csv", b["csv"].splitlines()[0].startswith("Component,Count") and "Screw,3,PETG" in b["csv"], b["csv"][:200])
check("BOM of a plain project lists its bodies",
      [r["name"] for r in service.bom_payload(src_project())["rows"]] == ["Body1"])

# --- break link
made = []
try:
    out = service.break_link_payload(p5, "c1")["project"]
    cc = out["components"]["c1"]
    made = [f["file"] for f in out["features"] if f["type"] == "import"]
    check("break link removes the source, adds an import", "source" not in cc and len(made) == 1 and cc["bodies"], cc)
    pl = service.build_payload(out)
    ids = [b["id"] for b in pl["bodies"]]
    check("bodies after break link (instances keep working)", ids[:2] == ["base", out["features"][-1]["id"]] and len(ids) == 4, ids)
    bb = next(b for b in pl["bodies"] if b["id"] == out["features"][-1]["id"])
    check("copied geometry equals the source", abs(bb["stats"]["volume"] - 2200) < 1e-3, bb["stats"]["volume"])
    check("all features ok", all(f["status"] == "ok" for f in pl["features"]), pl["features"])
finally:
    for f in made:
        try:
            os.remove(os.path.join(linked.ROOT, f))
        except OSError:
            pass

# --- watcher helper
check("linked_files lists the source", [str(x) for x in linked.linked_files(p5)] == [src], [str(x) for x in linked.linked_files(p5)])

print()
print("FAILED: " + ", ".join(FAILS) if FAILS else "all linked-component checks passed")
sys.exit(1 if FAILS else 0)
