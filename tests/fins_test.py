"""Break-away fins (cad/fins.py): where they stand, that they never touch the part, what they leave to slicer supports, the files.

    .venv/Scripts/python tests/fins_test.py [--no-real]
Exact checks on CAD solids of the fins. The last part slices with the real program when it is installed (system presets only, no window):
no supports used, and the outer walls of the part drawn exactly as without fins. Exit code 0 when every check passes.
"""
import glob
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import zipfile
from pathlib import Path

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
for k in ("FORGE_BBL_EXE", "FORGE_BBL_PROFILES", "FORGE_BBL_CONFIG", "FORGE_BBL_VERSION", "FORGE_PRINT_PREFS"):
    os.environ.pop(k, None)
os.environ["FORGE_NO_SLICER"] = "1"
import cadquery as cq  # noqa: E402
import slicing_fixtures as FX  # noqa: E402
from cad import fins, printing, service  # noqa: E402
from cad.slicing import SliceError, bambu3mf, presets as P, slicer  # noqa: E402

FAILS = []
TMP = Path(tempfile.mkdtemp(prefix="fins_test_"))


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if cond or got is None else f"   [{json.dumps(got, default=str)[:700]}]"))
    if not cond:
        FAILS.append(name)


def box(i, size, pos=(0, 0, 0), op="join", **kw):
    return {"id": i, "type": "box", "size": size, "position": list(pos), "centered": False, "operation": op, **kw}


def cyl(i, d, h, pos, op="join", **kw):
    return {"id": i, "type": "cylinder", "diameter": d, "height": h, "position": list(pos), "operation": op, **kw}


def proj(features, fin=None, **extra):
    p = {"format": "cadproj", "version": 1, "name": "fins test", "units": "mm", "material": "PLA", "parameters": {}, "features": features,
         "bodies": {}, "rollback": None, **extra}
    if fin is not False:
        p["print"] = {**(p.get("print") or {}), "fins": {"on": True, **(fin or {})}}
    return p


GAMMA = [box("a", [10, 40, 24], op="new"), box("b", [45, 40, 4], (0, 0, 20))]
SLOPE = [box("a", [12, 30, 40], op="new"),
         {"id": "sk", "type": "sketch", "plane": "XZ", "points": {"p1": [12, 15], "p2": [45, 35], "p3": [45, 40], "p4": [12, 40]}, "constraints": [],
          "entities": [{"id": f"l{i}", "type": "line", "p1": f"p{i}", "p2": f"p{i % 4 + 1}"} for i in (1, 2, 3, 4)]},
         {"id": "ex", "type": "extrude", "sketch": "sk", "distance": 30, "flip": True, "operation": "join"}]
WALL = [box("a", [250, 2, 100], op="new")] + [box(f"n{i}", [2.4, 4, 50], (x, -1, 50), "cut") for i, x in enumerate((60, 124, 188))]
CASES = {
    "shelf": GAMMA,
    "T": [box("a", [10, 40, 24], (20, 0, 0), "new"), box("b", [50, 40, 4], (0, 0, 20))],
    "table": [box("a", [60, 40, 4], (0, 0, 20), "new")] + [box(f"l{i}", [6, 6, 20], (x, y, 0)) for i, (x, y) in enumerate([(0, 0), (54, 0), (0, 34), (54, 34)])],
    "round cap": [cyl("a", 10, 20, (0, 0, 0), "new"), cyl("c", 50, 4, (0, 0, 20))],
    "slope": SLOPE,
    "lying cylinder": [cyl("a", 30, 50, (0, 0, 18), "new", direction=[0, 1, 0]), box("s", [8, 50, 10], (-4, 0, 0))],
    "sphere": [{"id": "a", "type": "sphere", "radius": 18, "position": [0, 0, 25], "operation": "new"}, cyl("s", 12, 12, (0, 0, 0))],
    "narrow ledge": [box("a", [20, 40, 30], op="new"), box("l", [25, 40, 4], (0, 0, 15))],
    "open box upside down": [box("a", [50, 50, 40], op="new"), box("v", [40, 40, 30], (5, 5, 0), "cut")],
}


class Plan:
    """A project with its fins, as CAD solids where they print."""

    def __init__(self, p, layers=None):
        self.p = p
        self.state, st = service.rebuild(p)[:2]
        bad = [s for s in st if s["status"] == "error"]
        if bad:
            raise SystemExit(f"test part does not build: {bad}")
        self.plan = fins.plan(p, self.state, layers)
        self.lay = printing.layout(p, self.state, None, self.plan)
        self.at = fins.placed(self.plan, self.lay)
        self.text = fins.summary(self.plan)
        self.parts = {o["id"]: o["shape"].moved(cq.Location(_trsf(self.lay["bodies"][o["id"]]["m"]))) for o in printing.print_occurrences(p, self.state)}

    def solids(self, key, kinds=None):
        return [fins.solid(q, a).moved(cq.Location(cq.Vector(*self.at[key]))) for q, a in self.plan["items"][key]["pieces"] if kinds is None or q["kind"] in kinds]


def _trsf(m):
    from OCP.gp import gp_Trsf
    t = gp_Trsf()
    t.SetValues(*[float(v) for v in m[:12]])
    return t


def closed(V, F):
    """Every edge is used once in each direction."""
    e = np.vstack([F[:, [0, 1]], F[:, [1, 2]], F[:, [2, 0]]])
    a = {tuple(x) for x in e.tolist()}
    return len(a) == len(e) and all((y, x) in a for x, y in a)


def sound(name, s, clear):
    """The hard rules: nothing touches, everything stands on the bed inside it, the meshes are closed."""
    bed = s.lay["bed"]
    for key in s.at:
        it = s.plan["items"][key]
        sol = s.solids(key)
        gap = min(p.distance(q) for q in sol for p in s.parts.values())
        cut = max((p.intersect(q).Volume() for q in sol if q.isValid() for p in s.parts.values()), default=0) if gap < 1e-3 else 0.0
        check(f"{name}: no fin touches a part (nearest {gap:.2f} mm, at least {clear})", gap >= clear - 1e-3 and cut == 0 and all(q.isValid() for q in sol), [gap, cut])
        V = it["V"] + s.at[key]
        x = s.lay["bodies"][it["anchor"]]["plate"] * (bed[0] + s.lay["plateGap"])
        check(f"{name}: on the bed and inside it", abs(V[:, 2].min()) < 1e-6 and V[:, 0].min() >= x - bed[0] / 2 and V[:, 0].max() <= x + bed[0] / 2
              and abs(V[:, 1]).max() <= bed[1] / 2, [V.min(0), V.max(0)])
        check(f"{name}: closed meshes, right volume", closed(V, it["F"]) and abs(it["volume"] - sum(q.Volume() for q in sol)) < 0.01 * it["volume"],
              [it["volume"], sum(q.Volume() for q in sol)])
        up = [q for q, _a in it["pieces"] if min(z for _x, z in q["poly"]) > 0.01]
        check(f"{name}: every piece stands on the bed or is a tie", all(q["kind"] == "tie" for q in up), [q["kind"] for q in up])
    ks = list(s.at)
    for i, a in enumerate(ks):
        for b in ks[i + 1:]:
            A, B = [s.plan["items"][k]["V"][:, :2] + s.at[k][:2] for k in (a, b)]
            check(f"{name}: fins of two parts are apart", bool((A.min(0) > B.max(0)).any() or (B.min(0) > A.max(0)).any()))


def far(s, z, area, holds):
    """Longest way from a point of a level ceiling (rectangle, print mm) to a fin under it or a wall that holds it."""
    key = next(iter(s.at))
    tops = [np.array([v.toTuple() for v in q.Vertices()]) for q in s.solids(key, ("fin",))]
    segs = [(t[:, :2].min(0), t[:, :2].max(0)) for t in tops if t[:, 2].max() > z - 0.5] + holds
    worst = 0.0
    for x in np.linspace(area[0], area[2], 60):
        for y in np.linspace(area[1], area[3], 40):
            worst = max(worst, min(math.hypot(max(a[0] - x, 0, x - b[0]), max(a[1] - y, 0, y - b[1])) for a, b in segs))
    return worst


# ------------------------------------------------------------------ geometry
for name, feats in CASES.items():
    s = Plan(proj(feats))
    b = s.plan["bodies"]["a"]
    check(f"{name}: gets fins and needs no supports", b["fins"] > 0 and not b["left"] and b["side"] == 0, s.text)
    sound(name, s, 0.19 if name not in ("slope", "lying cylinder", "sphere") else 0.15)      # one layer straight up: beside a slope the shortest way is less
s = Plan(proj(GAMMA))
key = next(iter(s.at))
ceiling = s.parts["a"].BoundingBox()
gap = min(s.parts["a"].distance(q) for q in s.solids(key, ("fin",)))
check("shelf: exactly one empty layer below the ceiling", abs(gap - 0.2) < 1e-6, gap)
check("shelf: no contact points by default, on request there are", not any(q["kind"] == "tooth" for q, _a in s.plan["items"][key]["pieces"])
      and any(q["kind"] == "tooth" for q, _a in Plan(proj(GAMMA, {"teeth": True})).plan["items"]["a"]["pieces"]))
x0, y0 = ceiling.xmin, ceiling.ymin
d = far(s, 20, (x0 + 10, y0, x0 + 45, y0 + 40), [(np.array([x0, y0]), np.array([x0 + 10, y0 + 40]))])
check(f"shelf: every point of the ceiling is within half a bridge of a fin or the wall ({d:.1f} mm)", d <= 6.0, d)
w = {round(q["hi"] - q["lo"], 3) for q, _a in s.plan["items"]["a"]["pieces"] if q["kind"] == "fin"}
check("shelf: fins two lines wide", w == {0.84}, w)
s = Plan(proj([box("a", [10, 40, 74], op="new"), box("b", [45, 40, 4], (0, 0, 70))]))
check("tall shelf: the fins are tied together", any(q["kind"] == "tie" for q, _a in s.plan["items"]["a"]["pieces"]), s.text)
sound("tall shelf", s, 0.19)
for n, want in ((2, 0.4), (3, 0.6)):
    s = Plan(proj(GAMMA, {"gap": n}))
    g = min(s.parts["a"].distance(q) for q in s.solids("a", ("fin",)))
    check(f"gap {n}: {want} mm", abs(g - want) < 1e-6, g)

# ------------------------------------------------------------------ only where needed
s = Plan(proj([box("a", [20, 40, 30], op="new")]))
check("plain box: nothing to do, and it says so", not s.plan["items"] and s.text["text"] == "Nothing here needs support" and not s.text["parts"], s.text)
s = Plan(proj([box("a", [40, 20, 20], op="new"), box("v", [10, 30, 10], (15, -5, 0), "cut")]))
check("a slot that bridges by itself gets none", not s.plan["items"], s.text)
s = Plan(proj([box("a", [40, 30, 20], op="new"), cyl("h", 8, 60, (20, -10, 10), "cut", direction=[0, 1, 0])]))
check("a small lying hole gets none", not s.plan["items"], s.text)
s = Plan(proj([box("a", [50, 50, 40], op="new"), box("v", [40, 40, 20], (5, 5, 10), "cut")]))
r = s.text["parts"][0]
check("closed cavity: left to the slicer, with the reason", not s.plan["items"] and r["left"] > 1500 and "another surface" in r["text"], s.text)
c = printing.check(s.p, s.state)
check("closed cavity: the check still warns", any(i["kind"] == "overhang" and i["severity"] == "warning" and "slicer supports" in i["message"] for i in c["issues"]), c["issues"])
OVER = [box("a", [60, 40, 5], op="new"), box("w", [6, 40, 30], (0, 0, 5)), box("t", [90, 40, 4], (0, 0, 35))]
s = Plan(proj(OVER))
r = s.text["parts"][0]
check("half over the part itself: fins for the rest only", r["fins"] > 0 and 1900 < r["left"] < 2200, s.text)
sound("half over itself", s, 0.19)
c = printing.check(proj(GAMMA), service.rebuild(proj(GAMMA))[0])
check("check: a held overhang is only an info", [(i["kind"], i["severity"]) for i in c["issues"] if i["kind"] == "overhang"] == [("overhang", "info")]
      and any("break-away fins" in i["message"] for i in c["issues"]), c["issues"])

# ------------------------------------------------------------------ several parts, turned parts, changed parts
TWO = GAMMA + [box("c", [10, 30, 34], (80, 0, 0), "new"), box("d", [30, 30, 4], (80, 0, 30), targets=["c"]), box("e", [20, 20, 20], (0, 80, 0), "new")]
s = Plan(proj(TWO))
check("three parts: two get fins", sorted(s.at) == ["a", "c"] and [r["id"] for r in s.text["parts"]] == ["a", "c"], s.text)
sound("three parts", s, 0.19)
s = Plan(proj(TWO, {"bodies": {"a": False}}))
check("one part switched off", sorted(s.at) == ["c"] and s.text["parts"][0]["off"] and s.text["parts"][0]["fins"] == 0, s.text)
s = Plan(proj(GAMMA, print={"bodies": {"a": {"rot": [1, 0, 0, 0, -1, 0, 0, 0, -1]}}}))
check("turned over: nothing overhangs, no fins", not s.plan["items"], s.text)
s = Plan(proj(GAMMA, print={"bodies": {"a": {"rot": [0, 0, 1, 0, 1, 0, -1, 0, 0]}}}))
check("standing on its end: other fins for the new overhang", s.plan["items"] and not s.text["parts"][0]["left"], s.text)
sound("standing on its end", s, 0.19)
c, sn = math.cos(math.radians(30)), math.sin(math.radians(30))
s = Plan(proj(GAMMA, print={"bodies": {"a": {"rot": [c, -sn, 0, sn, c, 0, 0, 0, 1]}}}))
check("turned 30 degrees on the bed: as many fins", s.text["parts"][0]["fins"] == Plan(proj(GAMMA)).text["parts"][0]["fins"], s.text)
sound("turned 30 degrees", s, 0.19)
grow = lambda h: proj([box("a", [10, 40, "h + 4"], op="new"), box("b", [45, 40, 4], (0, 0, "h"))], parameters={"h": {"expr": str(h)}})  # noqa: E731
H = {h: max(z for q, _a in Plan(grow(h)).plan["items"]["a"]["pieces"] for _x, z in q["poly"]) for h in (20, 33)}
check("a changed parameter: the fins follow", abs(H[20] - 19.8) < 1e-6 and abs(H[33] - 32.8) < 1e-6, H)
vol = [service.rebuild(proj(GAMMA, f))[0].body("a")["shape"].Volume() for f in (None, False)]
check("the model is the same with and without", vol[0] == vol[1], vol)

# ------------------------------------------------------------------ print in place
hinge = json.loads(Path(glob.glob(os.path.join(HERE, "regress", "library_hinge_flat*.cadproj.json"))[0]).read_text(encoding="utf-8"))
hinge.setdefault("print", {})["fins"] = {"on": True}
s = Plan(hinge)
check("print-in-place hinge: no fins in or at the joint", not s.plan["items"], s.text)

# ------------------------------------------------------------------ side fins
s = Plan(proj(WALL))
r = s.text["parts"][0]
check("thin wall with notches: side fins in pairs, and what they are for", r["side"] >= 4 and r["side"] % 2 == 0 and r["fins"] == 0 and "swaying" in r["text"], s.text)
sound("thin wall", s, 0.3)
key = next(iter(s.at))
wall = s.parts["a"].BoundingBox()
near = [q for q in s.solids(key, ("side",)) if abs(s.parts["a"].distance(q) - 0.3) < 1e-4]
check("thin wall: 0.3 mm of air on both sides, over almost the whole height", len(near) == r["side"] and sum(q.Center().y > wall.center.y for q in near) == r["side"] / 2
      and all(q.BoundingBox().zmax > 0.9 * wall.zmax for q in near), [len(near), [q.BoundingBox().zmax for q in near]])
c = printing.check(s.p, s.state)
check("thin wall: the check names them", any("side fins" in i["message"] for i in c["issues"]), c["issues"])
s = Plan(proj([box("a", [8, 8, 110], op="new")]))
check("post: held on all four sides", s.text["side"] == 4, s.text)
sound("post", s, 0.3)
s = Plan(proj([box("a", [80, 2, 100], op="new"), box("b", [2, 60, 100])]))
check("an upright corner stands by itself", not s.plan["items"], s.text)
check("side fins can be switched off", not Plan(proj(WALL, {"steady": False})).plan["items"])

# ------------------------------------------------------------------ files
FX.install(TMP / "slicer")


def models(path):
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def write(p, name):
    f = TMP / name
    r = service.print_3mf(p, f)
    return models(f), r


for auto in (False, True):
    pb = {"autoSettings": True, "slicing": {"process": "My strong"}} if auto else {}
    a, _ = write(proj(GAMMA, False, print=dict(pb)), "off.3mf")
    b, _ = write(proj(GAMMA, {"on": False, "gap": 2}, print=dict(pb)), "off2.3mf")
    check(f"off = the same file as without the block (automatic settings {auto})", a == b)
f, _ = write(proj(TWO), "plain.3mf")
m = next(v for k, v in f.items() if k.endswith(".model")).decode()
off, _ = write(proj(TWO, False), "plain0.3mf")
m0 = next(v for k, v in off.items() if k.endswith(".model")).decode()
check("plain 3MF: as many objects as parts, the fins inside them", m.count("<object ") == m0.count("<object ") == 3 and m.count("<triangle ") > m0.count("<triangle "))


def config(p, name):
    f, r = write(p, name)
    c = f["Metadata/model_settings.config"].decode()
    objs = {re.search(r'key="name" value="([^"]*)"', o)[1]: o for o in re.findall(r"<object .*?</object>", c, re.S)}
    return objs, r, json.loads(f["Metadata/project_settings.config"])


strong = {"autoSettings": True, "slicing": {"process": "My strong"}}
o, r, plate = config(proj(GAMMA, print=dict(strong)), "auto.3mf")
o = next(iter(o.values()))
check("slicer file: settings used", r["auto"]["used"], r["auto"])
check("slicer file: fins are a second part of the object, walls only", o.count('subtype="normal_part"') == 2 and "Break-away fins" in o and '"sparse_infill_density" value="0%"' in o, o)
check("slicer file: held part = supports only where painted, no blocker needed", "(manual)" in plate.get("support_type", "") and "support_blocker" not in o and "support_enforcer" not in o, o[-900:])
o, _, plate = config(proj(OVER, print=dict(strong)), "over.3mf")
o = next(iter(o.values()))
check("slicer file: partly held = slicer supports at the marked places only", o.count('subtype="support_enforcer"') == 1 and "(manual)" in plate.get("support_type", ""), [plate.get("support_type"), o[-900:]])
q = proj(OVER, print={"autoSettings": True, "slicing": {"process": "My strong", "overrides": {"plate": {"support_type": "tree(auto)"}}}})
o, _, plate = config(q, "over2.3mf")
o = next(iter(o.values()))
check("slicer file: automatic supports by choice = blocked at the fins", o.count('subtype="support_blocker"') == 1 and "support_enforcer" not in o, o[-900:])
o, _, plate = config(proj(TWO, print=dict(strong)), "two.3mf")
check("slicer file: with several parts only the held ones change", all("(manual)" in x for x in o.values() if "Break-away" in x) and
      sum("(manual)" in x for x in o.values()) == 2 and "(manual)" not in plate.get("support_type", ""), list(o.values()))
sp = service.slicing_settings(proj(GAMMA, print=dict(strong)))
it = [i for i in sp["settings"] if i["key"] == "support_type" and i["source"] == "rule"]
check("panel: the reason says fins instead of supports", len(it) == 1 and "break-away fins hold the overhangs instead of supports" in it[0]["reason"], it)
free = lambda p: sorted((i["key"], i["scope"], str(i["value"])) for i in service.slicing_settings(p)["settings"] if i["source"] == "rule" and "support" not in i["key"])  # noqa: E731
check("fins trigger no other rule", free(proj(GAMMA, print=dict(strong))) == free(proj(GAMMA, False, print=dict(strong))) and
      free(proj(WALL, print=dict(strong))) == free(proj(WALL, False, print=dict(strong))), free(proj(WALL, print=dict(strong))))
pf = service.print_fins(proj(WALL + [box("q", [20, 20, 10], (0, 60, 0), "new")]))
check("API: summary, layout and meshes", pf["on"] and pf["side"] >= 4 and len(pf["meshes"]) == 1 and set(pf["layout"]["bodies"]) == {"a", "q"}, pf["text"])
check("API: off", service.print_fins(proj(GAMMA, False))["meshes"] == [])

# ------------------------------------------------------------------ command line, gap test part
part = os.path.join(HERE, "fins_gap_test.cadproj.json")
r = subprocess.run([sys.executable, "cadctl.py", "fins", part, "-o", str(TMP / "gap.3mf"), "--json"], cwd=os.path.dirname(HERE), capture_output=True, text=True, encoding="utf-8")
d = json.loads(r.stdout) if r.returncode == 0 else {}
check("cadctl fins: report and file", len(d.get("parts", [])) == 3 and (TMP / "gap.3mf").exists(), r.stdout + r.stderr)
s = Plan(json.loads(Path(part).read_text(encoding="utf-8")))
g = {k: round(min(s.parts[k].distance(q) for q in s.solids(k, ("fin",))), 3) for k in s.at}
check("gap test part: 1, 2 and 3 empty layers", g == {"gap1": 0.2, "gap2": 0.4, "gap3": 0.6}, g)


# ------------------------------------------------------------------ the real program (skipped without one)
def walls(gcode, feats=("Outer wall", "Overhang wall")):
    """{height: (n, 2) points on the outer walls (or other lines)}, 0.05 mm apart."""
    x = y = z = 0.0
    feat, out = "", {}
    for ln in open(gcode, encoding="utf-8", errors="replace"):
        if ln.startswith("; FEATURE:"):
            feat = ln[10:].strip()
        elif ln.startswith("; Z_HEIGHT:"):
            z = round(float(ln[11:]), 3)
        elif ln[:3] in ("G1 ", "G0 ", "G2 ", "G3 "):
            q = {m[0]: float(m[1]) for m in re.findall(r"([XYEIJ])(-?\d*\.?\d+)", ln)}
            nx, ny = q.get("X", x), q.get("Y", y)
            if feat in feats and q.get("E", 0) > 0 and ("X" in q or "Y" in q):
                if ln[1] in "23" and "I" in q:
                    cx, cy = x + q["I"], y + q.get("J", 0)
                    r, a0, a1 = math.hypot(x - cx, y - cy), math.atan2(y - cy, x - cx), math.atan2(ny - cy, nx - cx)
                    a1 += (-2 * math.pi if ln[1] == "2" and a1 >= a0 else 2 * math.pi if ln[1] == "3" and a1 <= a0 else 0)
                    a = np.linspace(a0, a1, max(2, int(abs(a1 - a0) * r / 0.05) + 1))
                    out.setdefault(z, []).append(np.column_stack([cx + r * np.cos(a), cy + r * np.sin(a)]))
                else:
                    k = np.linspace(0, 1, max(2, int(math.hypot(nx - x, ny - y) / 0.05) + 1))[:, None]
                    out.setdefault(z, []).append(np.array([x, y]) * (1 - k) + np.array([nx, ny]) * k)
            x, y = nx, ny
    return {z: np.vstack(v) for z, v in out.items()}


def moved(a, b):
    """Largest distance from the outer walls of print a (no fins) to those of print b, over all layers."""
    from scipy.spatial import cKDTree
    A, B = walls(a), walls(b)
    top = max(A)            # nothing but the part up there: shows where the slicer put it
    off = B[top].min(0) - A[top].min(0)
    return max((float(cKDTree(B[z]).query(A[z] + off)[0].max()) if z in B else 99.0, z) for z in A)


def cut(p, tag):
    with service.GEOM_LOCK:
        job = service._slicing_job(p, service.rebuild(p)[0])
    d = TMP / tag
    (d / "out").mkdir(parents=True)
    src = bambu3mf.write(d / "plate.3mf", job["files"])
    slicer._run({"limit": 300}, job["exe"], ["--slice", "0", "--outputdir", str(d / "out"), "--export-3mf", "back.3mf", src], d, time.monotonic() + 300)
    r = slicer.parse_result(d / "out", job["info"])
    r["verified"] = slicer.verify(d / "out", job["info"], d / "out" / "back.3mf")["verified"]
    print(f"      {tag}: {r['time_s'] / 60:.0f} min, {r['grams']} g, supports {r['support']['used']}, {r['warnings']}")
    return r, glob.glob(str(d / "out" / "*.gcode"))[0]


def real():
    for k in ("FORGE_BBL_EXE", "FORGE_BBL_PROFILES", "FORGE_BBL_VERSION"):
        os.environ.pop(k, None)
    os.environ["FORGE_BBL_CONFIG"] = str(TMP / "empty")          # system presets only: the user's own are not looked at
    os.environ["FORGE_PRINT_PREFS"] = str(TMP / "empty.json")
    if "--no-real" in sys.argv or P.find_install() is None:
        print("skip  real slicer: not installed")
        return
    try:
        P.resolve_base({})
    except SliceError as exc:
        print("skip  real slicer:", exc)
        return
    for name, feats in (("shelf", GAMMA), ("round cap", CASES["round cap"]), ("thin wall", WALL)):
        _r0, g0 = cut(proj(feats, False, print={"autoSettings": True, "slicing": {"overrides": {"plate": {"enable_support": "0"}}}}), name + " without")
        r1, g1 = cut(proj(feats, print={"autoSettings": True}), name + " with fins")
        check(f"real: {name}: no supports, no complaints, settings confirmed", not r1["support"]["used"] and not r1["warnings"] and r1["verified"], [r1["support"], r1["warnings"]])
        d, z = moved(g0, g1)
        check(f"real: {name}: the part's outer walls are the same lines as without fins (largest difference {d:.3f} mm)", d < 0.05, [d, z])
    r, g = cut(proj(OVER, print={"autoSettings": True}), "half over itself")
    check("real: what the fins can't hold still gets supports", r["support"]["used"] and r["verified"], r["support"])
    part = walls(g)
    x = part[max(part)][:, 0].min()          # left side of the part; it stands over itself from 0 to 60 mm, the fins are beyond
    sup = [v[:, 0].max() - x for v in walls(g, ("Support", "Support interface", "Support transition")).values()]
    check("real: ... and only there, none at the fins", max(sup) < 62.5, max(sup))


real()
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'all fin checks passed'}")
sys.exit(1 if FAILS else 0)
