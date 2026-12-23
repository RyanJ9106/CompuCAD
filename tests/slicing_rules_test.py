"""Automatic print settings, the rules (cad/slicing/rules.py + facts.py): one small part per rule, and one where it must stay quiet.

    .venv/Scripts/python tests/slicing_rules_test.py [--no-real]
Runs on the made-up presets of slicing_fixtures.py. The last part slices with the real program when it is installed (system
presets only, no window) and is skipped otherwise. Exit code 0 when every check passes.
"""
import json
import os
import sys
import tempfile
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
for k in ("FORGE_BBL_EXE", "FORGE_BBL_PROFILES", "FORGE_BBL_CONFIG", "FORGE_BBL_VERSION", "FORGE_PRINT_PREFS"):
    os.environ.pop(k, None)
os.environ["FORGE_SIM_WORKER"] = "0"
import slicing_fixtures as FX  # noqa: E402
from cad import printing, service  # noqa: E402
from cad.slicing import GOALS, SliceError, facts, presets as P, rules, slicer  # noqa: E402

FAILS = []
TMP = Path(tempfile.mkdtemp(prefix="slicing_rules_"))


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if cond or got is None else f"   [{json.dumps(got, default=str)[:600]}]"))
    if not cond:
        FAILS.append(name)


def box(i, size, pos=(0, 0, 0), op="new", **kw):
    return {"id": i, "type": "box", "size": size, "position": list(pos), "operation": op, **kw}


def cyl(i, d, h, pos=(0, 0, 0), op="new", **kw):
    return {"id": i, "type": "cylinder", "diameter": d, "height": h, "position": list(pos), "operation": op, **kw}


def proj(features, material="PLA", **extra):
    return {"format": "cadproj", "version": 1, "name": "rules test", "units": "mm", "material": material, "parameters": {}, "features": features,
            "bodies": {}, "rollback": None, **extra}


def ask(p, goal="balanced", process="My strong", **config):
    """The rules' own answer: {(scope, key): value}, with .why = reasons and .notes; `config` = other values in the preset."""
    p = json.loads(json.dumps(p))
    p.setdefault("print", {}).setdefault("slicing", {})["process"] = process
    state, statuses = service.rebuild(p)[:2]
    bad = [s for s in statuses if s["status"] == "error"]
    if bad:
        raise SystemExit(f"test part does not build: {bad}")
    base = P.resolve_base(p)
    base.config.update(config)
    out = rules.compute(p, state, base, goal)
    r = Answer({(c.get("scope", "plate"), c["key"]): c["value"] for c in out if "key" in c})
    r.why = {(c.get("scope", "plate"), c["key"]): c["reason"] for c in out if "key" in c}
    r.notes = [c["note"] for c in out if "note" in c]
    ANSWERS.append(r)
    return r


class Answer(dict):
    def plate(self, key):
        return self.get(("plate", key))

    def reason(self, key, scope="plate"):
        return self.why.get((scope, key), "")


ANSWERS = []
FX.install(TMP / "inst")
BLOCK = proj([box("a", [60, 40, 20])])

# ------------------------------------------------------------------ change little, goals
check("plain part, good preset, balanced: nothing to change", not ask(BLOCK) and not ask(BLOCK).notes, dict(ask(BLOCK)))
a = ask(BLOCK, "strong")
check("strong: more walls and infill, the preset's pattern stays", a == {("plate", "wall_loops"): 5, ("plate", "sparse_infill_density"): 40}, a)
check("strong: a preset that is stronger already stays", not ask(BLOCK, "strong", wall_loops="6", sparse_infill_density="50%"))
a = ask(proj([box("a", [20, 20, 20])]), "strong", sparse_infill_pattern="gyroid")
check("strong: a small part is printed solid, with straight lines", a.plate("sparse_infill_density") == 100 and a.plate("sparse_infill_pattern") == "zig-zag" and "8 cm³" in a.reason("sparse_infill_density"), a.why)
check("strong: a pattern for looks becomes gyroid", ask(BLOCK, "strong", sparse_infill_pattern="lightning").plate("sparse_infill_pattern") == "gyroid")
a = ask(BLOCK, "fast", sparse_infill_pattern="gyroid", sparse_infill_density="25%")
check("fast: fewer walls, less infill, straight lines, coarser layers", [a.plate(k) for k in ("wall_loops", "sparse_infill_density", "sparse_infill_pattern", "layer_height")] == [3, 15, "cubic", 0.28], a)
check("fast: shells keep their thickness with thicker layers", a.plate("bottom_shell_layers") == 3 or a.plate("top_shell_layers") == 3, a)
check("fast: a light preset stays", not [k for k in ask(BLOCK, "fast", wall_loops="2", layer_height="0.28") if k[1] != "layer_height"])
a = ask(BLOCK, "least", sparse_infill_density="25%", top_shell_layers="6", bottom_shell_layers="4")
check("least: 2 walls, 10 %, thin shells", [a.plate(k) for k in ("wall_loops", "sparse_infill_density", "sparse_infill_pattern", "top_shell_layers", "bottom_shell_layers")] == [2, 10, "adaptivecubic", 5, 3], a)
check("balanced: a very big part gets less infill", ask(proj([box("a", [200, 100, 30])]), sparse_infill_density="25%").plate("sparse_infill_density") == 15)
check("balanced: an ordinary part keeps it", ask(BLOCK, sparse_infill_density="25%").plate("sparse_infill_density") is None)

# ------------------------------------------------------------------ layer height
STEPS = proj([box("a", [60, 40, 20]), box("s", [30, 20, 0.3], (0, 0, 20), "join")])
a = ask(STEPS)
check("layer: a 0.3 mm step gets two layers", a.plate("layer_height") == 0.12 and "0.3 mm" in a.reason("layer_height"), a.why)
check("layer: shells keep their thickness with finer layers", a.plate("bottom_shell_layers") == 5 and a.plate("top_shell_layers") == 7, a)
check("layer: a 2 mm step needs nothing", not ask(proj([box("a", [60, 40, 20]), box("s", [30, 20, 2], (0, 0, 20), "join")])))
DOME = proj([{"id": "k", "type": "cylinder", "diameter": 160, "height": 40, "position": [-20, 0, -70], "direction": "X", "operation": "new"}, box("c", [60, 40, 40], (0, 0, -20), "intersect")])
a = ask(DOME)
check("layer: gently curved top gets 0.16", a.plate("layer_height") == 0.16 and "sloping" in a.reason("layer_height"), [a.why, facts.of(DOME, service.rebuild(DOME)[0])])
check("layer: not for Fast, and no coarse layers either", ask(DOME, "fast").plate("layer_height") is None)
check("layer: a steep roof needs nothing", ask(proj([{"id": "k", "type": "cone", "radius1": 20, "radius2": 5, "height": 30, "operation": "new"}])).plate("layer_height") is None)
check("layer: fast stays inside the printer's limits", ask(BLOCK, "fast", max_layer_height=["0.24"]).plate("layer_height") == 0.24)
check("layer: fast keeps 0.2 on a thick part whose preset joins infill layers", ask(BLOCK, "fast", infill_combination="1").plate("layer_height") is None)
check("layer: fast keeps 0.2 on a low part and on a tiny one", ask(proj([box("a", [60, 40, 4])]), "fast").plate("layer_height") is None and ask(proj([box("a", [12, 12, 12])]), "fast").plate("layer_height") is None)
THREAD = proj([cyl("a", 5, 12), cyl("h", 14, 6, (0, 0, -6), "join"), {"id": "t", "type": "thread", "size": "M5", "face": {"items": [{"tag": "a/side", "p": [2.5, 0, 6], "n": [1, 0, 0]}]}, "operation": "auto"}])
a = ask(THREAD, wall_loops="2")
check("thread: fine layers and solid walls", a.plate("layer_height") == 0.16 and a.plate("wall_loops") == 4 and "0.8 mm pitch" in a.reason("layer_height"), a.why)
cos = json.loads(json.dumps(THREAD))
cos["features"][2]["modeled"] = False
check("thread: a cosmetic one changes nothing", ask(cos, wall_loops="2").plate("layer_height") is None and ask(cos, wall_loops="2").plate("wall_loops") is None)

# ------------------------------------------------------------------ walls
INSERT = proj([box("a", [30, 30, 12]), {"id": "h", "type": "hole", "placement": "face", "face": {"ref": "face", "tag": "a/top", "point": [0, 0, 12], "normal": [0, 0, 1]},
                                       "points3d": [[0, 0, 12]], "standard": {"size": "M3", "fit": "insert"}, "extent": "distance", "depth": 6}])
check("heat-set insert: at least 4 walls, for every goal", all(ask(INSERT, g, wall_loops="2").plate("wall_loops") == (5 if g == "strong" else 4) for g in GOALS))
plain = json.loads(json.dumps(INSERT))
plain["features"][1]["standard"]["fit"] = "clearance"
check("screw hole: the walls stay", ask(plain, wall_loops="2").plate("wall_loops") is None)
THIN = proj([box("a", [40, 20, 3]), box("r", [40, 0.6, 10], (0, 0, 3), "join")])
a = ask(THIN)
check("thin rib with the classic generator: arachne", a.plate("wall_generator") == "arachne" and "0.6 mm" in a.reason("wall_generator"), a.why)
check("thin rib with arachne already: nothing", ask(THIN, wall_generator="arachne").plate("wall_generator") is None)
check("thick walls: the classic generator stays", ask(BLOCK).plate("wall_generator") is None)

# ------------------------------------------------------------------ supports
TEE = proj([box("a", [20, 20, 30]), box("t", [80, 60, 4], (0, 0, 30), "join")])
LEDGE = proj([box("a", [30, 30, 30]), box("l", [50, 16, 5], (0, 0, 25), "join")])
a = ask(TEE, process="0.20 Normal")
check("supports: switched on for a big ceiling, straight ones", a.plate("enable_support") is True and a.plate("support_type") == "normal(auto)" and "30 mm above" in a.reason("enable_support"), a.why)
check("supports: an enabled preset stays, only the type changes", ask(TEE).plate("enable_support") is None and ask(TEE).plate("support_type") == "normal(auto)")
SPOT = proj([box("a", [30, 30, 30]), {"id": "l", "type": "sphere", "diameter": 14, "radius": 7, "position": [15, 0, 20], "operation": "join"}])
a = ask(SPOT, process="0.20 Normal", support_type="normal(auto)")
check("supports: local spot = tree", a.plate("enable_support") is True and a.plate("support_type") == "tree(auto)", a.why)
check("supports: 'painted only' would print none: automatic", ask(SPOT, support_type="tree(manual)").plate("support_type") == "tree(auto)")
check("supports: a short flat ledge is a bridge: off stays off", ask(LEDGE, process="0.20 Normal").plate("enable_support") is None)
check("supports: nothing overhangs: off stays off, on stays on", not ask(BLOCK, process="0.20 Normal") and not ask(BLOCK))
LYING = proj([box("a", [30, 20, 30]), cyl("h", 10, 40, (0, -20, 15), "cut", direction="Y")])
check("supports: the roof of a lying 10 mm hole prints without", ask(LYING, process="0.20 Normal").plate("enable_support") is None)
big = json.loads(json.dumps(LYING))
big["features"][0]["size"], big["features"][1] = [60, 20, 50], cyl("h", 30, 40, (0, -20, 25), "cut", direction="Y")
check("supports: a lying 30 mm hole needs them", ask(big, process="0.20 Normal").plate("enable_support") is True)
check("supports, brim: the same for every goal", len({json.dumps(sorted((k[1], str(v)) for k, v in ask(TEE, g, process="0.20 Normal").items() if "support" in k[1] or "brim" in k[1])) for g in GOALS}) == 1)

# ------------------------------------------------------------------ brim
a = ask(proj([box("a", [6, 6, 60])]))
check("brim: small base under a tall part", a.plate("brim_type") == "outer_only" and "36 mm²" in a.reason("brim_type") and "60 mm tall" in a.reason("brim_type"), a.why)
check("brim: tall and narrow plate on its edge", "narrow" in ask(proj([box("a", [100, 4, 40])])).reason("brim_type"))
check("brim: a preset that has one stays", not ask(proj([box("a", [6, 6, 60])]), brim_type="outer_only"))
check("brim: not under a stable part", ask(proj([box("a", [30, 30, 60])])).plate("brim_type") is None)
check("brim: a tiny low part needs none", ask(proj([box("a", [5, 5, 3])])).plate("brim_type") is None and ask(proj([cyl("a", 7, 12)])).plate("brim_type") is None)

# ------------------------------------------------------------------ seam, ironing
a = ask(proj([cyl("a", 40, 30)]))
check("seam: round part = at the back", a == {("plate", "seam_position"): "back"}, a)
check("seam: a part with corners stays", ask(proj([cyl("a", 40, 30), box("b", [60, 20, 30], op="join")])).plate("seam_position") is None)
a = ask(proj([box("a", [100, 80, 6])]))
check("ironing: only a tip, never switched on", not a and len(a.notes) == 1 and a.notes[0].startswith("Tip:") and "80 cm²" in a.notes[0], a.notes)
check("ironing: no tip for Fast / Least", not ask(proj([box("a", [100, 80, 6])]), "fast").notes and not ask(proj([box("a", [100, 80, 6])]), "least").notes)

# ------------------------------------------------------------------ parts that differ
MIX = proj([box("a", [60, 40, 20]), box("b", [6, 6, 60], (60, 0, 0))])
a = ask(MIX)
check("two parts: the brim only on the slender one", a.get(("b", "brim_type")) == "outer_only" and ("a", "brim_type") not in a and a.plate("brim_type") is None, a)
a = ask(MIX, "strong")
check("two parts: the shared wish on the plate, the other per part", a.plate("wall_loops") == 5 and a.get(("a", "sparse_infill_density")) == 40 and a.get(("b", "sparse_infill_density")) == 100 and a.plate("sparse_infill_density") is None, a)
a = ask(proj([box("a", [6, 6, 60]), box("b", [6, 6, 50], (60, 0, 0))]))
check("two slender parts: one brim on the plate, the reason names a part", a.plate("brim_type") == "outer_only" and "1 more part" in a.reason("brim_type"), a.why)

# ------------------------------------------------------------------ filament and plate type


def pay(p, **sl):
    p = json.loads(json.dumps(p))
    p.setdefault("print", {}).update(autoSettings=True, slicing={"process": "My strong", **sl})
    return service.slicing_settings(p)


q = pay(BLOCK)
check("filament: the type fits: the preset one stays", q["base"]["filament"] == "My PLA" and q["base"]["sources"]["filament"] == "last used")
petg = proj(BLOCK["features"], "PETG")
q = pay(petg)
check("filament: PETG part = the PETG filament, with the reason", q["base"]["filament"] == "Plain PETG" and q["base"]["sources"]["filament"] == "rule" and "PETG" in q["base"]["reasons"]["filament"], q["base"])
q = pay(petg, filament="My PLA")
check("filament: the user's pick stays, with a note", q["base"]["filament"] == "My PLA" and any("PETG" in n for n in q["notes"]), q["notes"])
q = pay(proj(BLOCK["features"], "ASA"))
check("filament: none for the material: kept and said", q["base"]["filament"] == "My PLA" and any("ASA" in n for n in q["notes"]), q["notes"])
check("filament: aluminium has none", any("Aluminium" in n for n in pay(proj(BLOCK["features"], "Aluminium"))["notes"]))
check("filament types: PLA-CF is a PLA, PA6-CF a nylon, PCTG no PC", rules._fits("PLA-CF", "PLA") and rules._fits("PA6-CF", "PA") and rules._fits("PAHT-CF", "PA") and not rules._fits("PCTG", "PC") and not rules._fits("PLA", "PA"))
from cad.slicing import prefs  # noqa: E402
prefs.save({"plateType": "Engineering Plate"})
q = pay(BLOCK)
check("plate type: no bed temperature for the filament: another plate, with the reason", q["base"]["plateType"] == "Textured PEI Plate" and "Engineering" in q["base"]["reasons"].get("plateType", ""), q["base"])
check("plate type: the user's pick stays, with a note", pay(BLOCK, plateType="Engineering Plate")["base"]["plateType"] == "Engineering Plate" and pay(BLOCK, plateType="Engineering Plate")["notes"])
prefs.save({"plateType": None})
check("plate type: a fitting one stays", pay(BLOCK)["base"]["plateType"] == "High Temp Plate" and not pay(BLOCK)["base"]["reasons"])
WARP = proj([box("a", [120, 80, 20])], "ABS")
c = rules._Ctx(P.resolve_base(BLOCK), "balanced", "ABS")
w = rules._Wish()
rules._brim(c, facts.of(WARP, service.rebuild(WARP)[0])["parts"][0], w)
check("brim: a long ABS part, wider", w["brim_type"][0] == "outer_only" and w["brim_width"][0] == 8 and "ABS" in w["brim_type"][1], w)

# ------------------------------------------------------------------ the user's values win; solid infill
q = pay(BLOCK, goal="strong", overrides={"plate": {"wall_loops": 3}})
it = {i["key"]: i for i in q["settings"] if i["scope"] == "plate"}
check("user value beats the rule, which stays visible", it["wall_loops"]["value"] == "3" and it["wall_loops"]["source"] == "user" and it["wall_loops"]["rule"]["value"] == "5" and it["sparse_infill_density"]["source"] == "rule", it["wall_loops"])
q = pay(BLOCK, overrides={"plate": {"sparse_infill_density": 100}})
it = {i["key"]: i for i in q["settings"] if i["scope"] == "plate"}
check("100 % infill by hand: a pattern the slicer accepts comes with it", it["sparse_infill_pattern"]["value"] == "zig-zag" and it["sparse_infill_pattern"]["source"] == "rule", it["sparse_infill_pattern"])
check("strong: 'line' is no pattern for solid parts either", ask(proj([box("a", [20, 20, 20])]), "strong", sparse_infill_pattern="line").plate("sparse_infill_pattern") == "zig-zag")
q = pay(BLOCK, overrides={"plate": {"sparse_infill_density": 100, "sparse_infill_pattern": "gyroid"}})
check("... a pattern typed by hand stays, with a note", any("Zig-zag" in n for n in q["notes"]), q["notes"])
q = pay(MIX, overrides={"bodies": {"a": {"sparse_infill_density": 100}}})
check("... for one part only", [(i["scope"], i["value"]) for i in q["settings"] if i["key"] == "sparse_infill_pattern"] == [("plate", "grid"), ("a", "zig-zag")])

# ------------------------------------------------------------------ print in place
with open(os.path.join(HERE, "regress", "library_hinge_flat.cadproj.json"), encoding="utf-8") as fh:
    HINGE = json.load(fh)
HINGE.pop("expect", None)
a = ask(HINGE, "fast")
check("print in place: supports off, no brim, no coarse layers, for every goal", all(x.plate("enable_support") is False and x.plate("brim_type") == "no_brim" and not (x.plate("layer_height") or 0) > 0.2
                                                                                  for x in (ask(HINGE, g) for g in GOALS)), a)
check("print in place: the reason names the gap", "0.3 mm gap" in a.reason("enable_support"), a.why)
check("print in place: first layer shrink is set when the preset has none", a.plate("elefant_foot_compensation") == 0.15 and ask(HINGE, elefant_foot_compensation="0.15").plate("elefant_foot_compensation") is None)
check("print in place: a coarse preset gets 0.2 layers", ask(HINGE, process="0.28 Draft").plate("layer_height") == 0.2)
check("print in place: 0.3 mm gap: no warning, no slow walls", not [n for n in a.notes if "fuse" in n] and a.plate("outer_wall_speed") is None, a.notes)
tight = json.loads(json.dumps(HINGE))
tight["parameters"]["H1_gap"]["expr"] = "0.15"
a = ask(tight)
check("print in place: 0.15 mm gap: warning + slower outer walls", any("fuse" in n for n in a.notes) and a.plate("outer_wall_speed") == 100, [a.notes, dict(a)])
both = json.loads(json.dumps(HINGE))
both["features"].append(box("solo", [20, 20, 20], (300, 0, 0), component="solo"))
both["components"]["solo"] = {"name": "Solo", "bodies": ["solo"]}
a = ask(both)
ids = {p["id"]: p["group"] for p in facts.of(both, service.rebuild(both)[0])["parts"]}
check("print in place next to another part: only the hinge's parts are changed", a.plate("enable_support") is None and all((a.get((i, "enable_support")) is False) == bool(g) for i, g in ids.items()) and "solo" in ids, [a, ids])
apart = json.loads(json.dumps(HINGE))
apart.setdefault("print", {})["inPlace"] = False
check("printed apart: none of it", ask(apart).plate("enable_support") is None and ask(apart).plate("brim_type") is None)

# ------------------------------------------------------------------ strength check
from cad.sim import worker  # noqa: E402
with open(os.path.join(HERE, "sim_bracket.cadproj.json"), encoding="utf-8") as fh:
    SIM = json.load(fh)
SIM["simulations"][0]["print"] = {"layerDir": "Z", "infill": 35, "walls": 5, "pattern": "gyroid"}
runs = []
real_start, worker.start = worker.start, lambda *a_, **k_: (runs.append(1), real_start(*a_, **k_))[1]
a = ask(SIM)
check("strength check without a result: not used, not started", a.plate("wall_loops") is None and not runs, a)
worker.start = real_start
s = service.sim_run(SIM, "sim1", wait=True)
check("strength check ran for the test", s["status"] == "done" and s["result"]["summary"]["verdict"] == "ok", s.get("error"))
a = ask(SIM)
check("a passed check raises the preset, and says so", a.plate("wall_loops") == 5 and a.plate("sparse_infill_density") == 35 and "passed with 5 walls and 35 %" in a.reason("wall_loops"), a.why)
check("... also for Least filament: never weaker than checked, same pattern", [ask(SIM, "least").plate(k) for k in ("wall_loops", "sparse_infill_density", "sparse_infill_pattern")] == [5, 35, "gyroid"], ask(SIM, "least"))
check("... a stronger goal stays", ask(SIM, "strong", sparse_infill_density="60%").plate("sparse_infill_density") in (None, 100))
old = json.loads(json.dumps(SIM))
old["parameters"]["w"]["expr"] = "50"
check("the model changed since: not used", ask(old).plate("wall_loops") is None)
heavy = json.loads(json.dumps(SIM))
heavy["simulations"][0]["loads"][0]["value"] = "200 kg"
check("a check that failed", service.sim_run(heavy, "sim1", wait=True)["result"]["summary"]["verdict"] != "ok")
a = ask(heavy)
check("... is only a note", a.plate("wall_loops") is None and any("did not pass" in n for n in a.notes), a.notes)
solid = json.loads(json.dumps(SIM))
solid["simulations"][0].pop("print")
service.sim_run(solid, "sim1", wait=True)
a = ask(solid)
check("a check of the solid part does not prove the infill: note", a.plate("sparse_infill_density") is None and any("solid part" in n for n in a.notes), a.notes)

# ------------------------------------------------------------------ the rest
check("same model, same answer", all(json.dumps(sorted(map(str, ask(p, g).items()))) == json.dumps(sorted(map(str, ask(p, g).items()))) for p in (MIX, HINGE, TEE) for g in GOALS))
check("every change has a reason in plain words", all(len(t) > 12 and "_" not in t for x in ANSWERS for t in x.why.values()), sorted({t for x in ANSWERS for t in x.why.values() if len(t) <= 12 or "_" in t}))
st = service.rebuild(HINGE)[0]
r1 = printing.check(HINGE, st)
printing._CHECKS.clear()
r2 = printing.check(HINGE, st)
r2["issues"].clear()
check("the shared check: same answer from memory, and a caller can't spoil it", json.dumps(printing.check(HINGE, st)) == json.dumps(r1))
moved = json.loads(json.dumps(HINGE))
moved.setdefault("print", {})["spacing"] = 20
moved["print"]["bodies"] = {facts.of(HINGE, st)["parts"][0]["body"]: {"rot": [0, -1, 0, 1, 0, 0, 0, 0, 1]}}
check("... a turned part is measured again", json.dumps(printing.check(moved, st)["layout"]["bodies"]) != json.dumps(r1["layout"]["bodies"]))
t0 = time.perf_counter()
for g in GOALS:
    HINGE.setdefault("print", {})["slicing"] = {"goal": g}
    facts.of(HINGE, st)
check("a changed goal measures nothing again", time.perf_counter() - t0 < 0.2, time.perf_counter() - t0)
HINGE["print"].pop("slicing")
check("nothing visible: no changes", not ask(proj(BLOCK["features"], bodies={"a": {"visible": False}})))


# ------------------------------------------------------------------ the real program (skipped without one)
def real():
    for k in ("FORGE_BBL_EXE", "FORGE_BBL_PROFILES", "FORGE_BBL_VERSION"):
        os.environ.pop(k, None)
    os.environ["FORGE_BBL_CONFIG"] = str(TMP / "empty")          # system presets only: the user's own are not looked at
    os.environ["FORGE_PRINT_PREFS"] = str(TMP / "empty.json")
    if "--no-real" in sys.argv or P.find_install() is None:
        print("skip  real slicer: not installed")
        return
    slicer.clear_cache()
    try:
        P.resolve_base({})
    except SliceError as exc:
        print("skip  real slicer:", exc)
        return

    def run(p, goal="balanced", **plate):
        p = json.loads(json.dumps(p))
        p["print"] = {**(p.get("print") or {}), "autoSettings": True, "slicing": {"goal": goal, "overrides": {"plate": plate}}}
        s = service.slice_start(p, wait=True)
        r = s.get("result") or {"grams": 0, "time_s": 0, "features": {}, "support": {}, "verified": False}
        print(f"      {goal} {plate}: {s['status']} {s.get('error', '')} {r['time_s']} s, {r['grams']} g, brim {r['features'].get('Brim', 0)} s, verified {r['verified']} {r.get('missing')}")
        return r
    part = proj([box("a", [50, 40, 30])])
    g = {k: run(part, k) for k in GOALS}
    check("real: every goal verified", all(r["verified"] for r in g.values()))
    check("real: least < balanced < strong in grams", g["least"]["grams"] < g["balanced"]["grams"] < g["strong"]["grams"], {k: r["grams"] for k, r in g.items()})
    check("real: fast < balanced in time", 0 < g["fast"]["time_s"] < g["balanced"]["time_s"], {k: r["time_s"] for k, r in g.items()})
    t = run(TEE)
    check("real: the overhanging part gets supports", t["verified"] and t["support"].get("used") and t["support"]["g"] > 1, t["support"])
    slim = proj([box("a", [6, 6, 60])])
    b, no = run(slim), run(slim, brim_type="no_brim")
    check("real: the slender part gets a brim", b["verified"] and b["features"].get("Brim", 0) > 0 and not no["features"].get("Brim", 0), [b["features"], no["features"]])
    h = run(HINGE)
    check("real: the hinge prints without supports and brim", h["verified"] and not h["support"].get("used") and not h["features"].get("Brim", 0), h["support"])
    m = run(MIX, "strong")
    check("real: values per part arrive", m["verified"], m.get("missing"))
    s = run(proj([box("a", [20, 20, 20])]), "strong")
    check("real: a solid small part is accepted", s["verified"] and s["grams"] > 8 * 1.2 * 0.9, s["grams"])


real()
slicer.shutdown()
import shutil  # noqa: E402
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'all rule checks passed'}")
sys.exit(1 if FAILS else 0)
