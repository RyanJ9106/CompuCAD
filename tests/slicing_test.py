"""Automatic print settings, slicer core (cad/slicing/): presets, settings, 3MF project, test slice.

    .venv/Scripts/python tests/slicing_test.py [--no-real]
Everything runs on made-up presets and a stand-in slicer (slicing_fixtures.py, fake_slicer.py), so no slicer is needed. The last
part uses the real program when it is installed (system presets only, no window) and is skipped otherwise.
Exit code 0 when every check passes.
"""
import hashlib
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path[:0] = [os.path.dirname(HERE), HERE]
_REAL_ENV = {k: os.environ.pop(k, None) for k in ("FORGE_BBL_EXE", "FORGE_BBL_PROFILES", "FORGE_BBL_CONFIG", "FORGE_BBL_VERSION", "FORGE_PRINT_PREFS")}
import slicing_fixtures as FX  # noqa: E402
from cad import service  # noqa: E402
from cad.slicing import SliceError, bambu3mf, keys as K, prefs, presets as P, settings as S, slicer  # noqa: E402

FAILS = []
TMP = Path(tempfile.mkdtemp(prefix="slicing_test_"))
MODEL, PROJ, OBJ = "3D/3dmodel.model", "Metadata/project_settings.config", "Metadata/model_settings.config"


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:400]}]"))
    if not cond:
        FAILS.append(name)


def raises(fn, text=""):
    try:
        fn()
    except SliceError as exc:
        return text.lower() in str(exc).lower()
    return False


def box(i, size, x=0.0):
    return {"id": i, "type": "box", "size": size, "position": [x, 0, 0], "operation": "new"}


def proj(features, pr=None, **extra):
    p = {"format": "cadproj", "version": 1, "name": "slicing test", "units": "mm", "material": "PLA", "parameters": {},
         "features": features, "bodies": {}, "rollback": None}
    if pr is not None:
        p["print"] = pr
    p.update(extra)
    return p


def two(slicing=None, auto=True, **pr):
    return proj([box("a", [30, 20, 10]), box("b", [30, 20, 10], 60)], {"autoSettings": auto, "slicing": slicing or {}, **pr})


def members(path):
    with zipfile.ZipFile(path) as z:
        return {n: z.read(n) for n in z.namelist()}


def wait(st, limit=30):
    t = time.time()
    while st["status"] in ("queued", "running") and time.time() - t < limit:
        time.sleep(0.05)
        st = service.slice_status(st["id"])
    return st


def alive(pid):
    if os.name == "nt":
        r = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True)
        return str(pid) in r.stdout
    try:
        os.kill(pid, 0)
        return True
    except OSError:
        return False


FX.install(TMP / "inst")

# ------------------------------------------------------------------ presets
st = P.store()
m = st.flat("machine", FX.MACHINE)
check("flatten: parent keys come through", m["printable_height"] == "300")
check("flatten: an included template beats the parent", m["machine_start_gcode"] == "G28\nG1 Z5")
check("flatten: no bookkeeping keys", not [k for k in P._META if k in m])
n = st.flat("process", "0.28 Draft")
check("flatten: two levels, arrays kept whole", n["layer_height"] == "0.28" and n["outer_wall_speed"] == ["200", "500", "200", "500"] and n["wall_loops"] == "2")
u = st.flat("process", "My strong")
check("user preset: differences on the system preset", u["wall_loops"] == "4" and u["layer_height"] == "0.2" and u["enable_support"] == "1")
check("user preset: arrays matched by nozzle variant, nil = parent", u["outer_wall_speed"] == ["150", "500", "200", "444"], u["outer_wall_speed"])
check("user preset: variant list stays the parent's", u["print_extruder_variant"] == FX.EVAR)
check("user filament: nil entry from the parent", st.flat("filament", "My PLA")["nozzle_temperature"] == ["230", "225"])
check("compatible: only what fits the printer", [x for x, _ in st.names("process", FX.MACHINE)] == ["My strong", "0.20 Normal", "0.28 Draft"], st.names("process", FX.MACHINE))
check("missing parent = clear error", raises(lambda: P.merge_user and st.flat("process", "nope"), "not found"))
lu = P.last_used(st.inst)
check("last used: only the allowed keys", lu == {"machine": FX.MACHINE, "process": "0.28 Draft", "filament": "My PLA", "plateType": "High Temp Plate", "version": "02.03.04.05"}, lu)
ls = service.slicing_presets(two())
check("listing: user presets first, material and layer height", ls["available"] and ls["processes"][0] == {"name": "My strong", "user": True, "layerHeight": "0.2"}
      and {f["name"]: f["material"] for f in ls["filaments"]} == {"My PLA": "PLA", "Plain PETG": "PETG", "Plain PLA": "PLA"}, ls["processes"])
check("listing: plate types of the printer, bed temperature known", {p["value"]: p["filamentOk"] for p in ls["plateTypes"]} ==
      {"Textured PEI Plate": True, "High Temp Plate": True, "Engineering Plate": False, "Supertack Plate": True}, ls["plateTypes"])
check("nothing private in the answers", "DO-NOT-READ" not in json.dumps(ls) + json.dumps(lu) and str(TMP) not in json.dumps(ls))

# default base: project > preference > last used > printer default
b = P.resolve_base(two())
check("base: last used", (b.process, b.sources["process"], b.filament, b.plateType) == ("0.28 Draft", "last used", "My PLA", "High Temp Plate"), b.sources)
service_prefs = prefs.save({"process": "My strong", "goal": "strong"})
b = P.resolve_base(two())
check("base: this computer's preference wins over last used", (b.process, b.sources["process"]) == ("My strong", "preference") and b.sources["filament"] == "last used")
b = P.resolve_base(two({"process": "0.20 Normal", "plateType": "Textured PEI Plate"}))
check("base: the project wins over the preference", (b.process, b.sources["process"], b.plateType) == ("0.20 Normal", "project", "Textured PEI Plate"))
b = P.resolve_base(two(printer={"name": "Bambu Lab A1", "nozzle": 0.4}))
check("base: another printer: its own process + a note, the filament still fits", (b.machine, b.process, b.filament) == (FX.MACHINE_ONE, "0.20 One", "My PLA")
      and any("default process" in x for x in b.notes), b.notes)
b = P.resolve_base(two({"process": "gone"}))
check("base: a preset that is gone is skipped with a note", b.process == "My strong" and "gone" in b.notes[0], b.notes)
check("base: a damaged file (wrong types) is no crash", P.resolve_base(two({"process": ["x"], "filament": 3})).process == "My strong"
      and service.slicing_settings(two({"overrides": {"plate": [1], "bodies": {"a": 5}}, "goal": 7}))["changed"] == 0)
check("base: other printers / nozzles are refused", raises(lambda: P.resolve_base(two(printer={"name": "Prusa MK4 / MK4S"})), "Bambu Lab printer")
      and raises(lambda: P.resolve_base(two(printer={"name": "Bambu Lab H2D", "nozzle": 0.8})), "0.8 mm nozzle"))
check("prefs: goal used, null removes, bad values refused", service.slicing_settings(two())["goal"] == "strong" and "goal" not in prefs.save({"goal": None})
      and raises(lambda: prefs.save({"goal": "x"})) and raises(lambda: prefs.save({"foo": 1})) and prefs.load() == {"process": "My strong"}, prefs.load())
prefs.save({"process": None})

# ------------------------------------------------------------------ validation
cfg = b.config
ok = [("wall_loops", 6, "6"), ("wall_loops", "6.0", "6"), ("sparse_infill_density", 40, "40%"), ("sparse_infill_density", "33.5 %", "33.5%"), ("enable_support", True, "1"),
      ("enable_support", "off", "0"), ("layer_height", "0,16", "0.16"), ("sparse_infill_pattern", "Gyroid", "gyroid"), ("outer_wall_speed", "x0.8", "x0.8"),
      ("outer_wall_speed", 120, "120"), ("printable_height", "250", "250")]
check("validate: normalised", all(K.validate(k, v, "plate", cfg) == w for k, v, w in ok), [K.validate(k, v, "plate", cfg) for k, v, _ in ok])
bad = [("wall_loops", 2.5), ("wall_loops", "many"), ("wall_loops", -1), ("sparse_infill_density", 140), ("sparse_infill_pattern", "stripes"), ("nope", 1),
       ("layer_height", float("nan")), ("layer_height", ""), ("machine_start_gcode", "M104 S300"), ("print_settings_id", "x"), ("outer_wall_speed", "x50"),
       ("post_process", "calc.exe"), ("enable_support", "maybe"), ("wall_loops", [3]), ("wall_loops", None)]
check("validate: refused", all(raises(lambda k=k, v=v: K.validate(k, v, "plate", dict(cfg, post_process=""))) for k, v in bad),
      [k for k, v in bad if not raises(lambda k=k, v=v: K.validate(k, v, "plate", dict(cfg, post_process="")))])
check("validate: plate-only keys are refused per part", raises(lambda: K.validate("nozzle_temperature", 230, "a", cfg), "whole plate"))
check("apply: factor and value on an array", K.apply_value(["200", "nil", "500"], "x0.5") == ["100", "nil", "250"] and K.apply_value(["200", "500"], "90") == ["90", "90"])
check("same value", K.same_value("0.20", "0.2") and K.same_value('"A b"', "A b") and not K.same_value("20", "20%") and not K.same_value(["1"], ["1", "1"]))

# ------------------------------------------------------------------ settings payload, rules hook
ov = {"process": "My strong", "overrides": {"plate": {"wall_loops": 5, "outer_wall_speed": "x0.5", "nozzle_temperature": 225, "bogus": 1},
                                           "bodies": {"b": {"sparse_infill_density": 60, "brim_type": "outer_only", "nozzle_temperature": 1}, "gone": {"wall_loops": 9}}}}
pay = service.slicing_settings(two(ov))
it = {(i["scope"], i["key"]): i for i in pay["settings"]}
check("payload: user value over the preset", it["plate", "wall_loops"]["value"] == "5" and it["plate", "wall_loops"]["base"] == "4" and it["plate", "wall_loops"]["source"] == "user")
check("payload: array factor", (it["plate", "outer_wall_speed"]["value"], it["plate", "outer_wall_speed"]["factor"]) == ("75", "x0.5"))
check("payload: part value with the plate's beside it", it["b", "sparse_infill_density"]["value"] == "60%" and it["b", "sparse_infill_density"]["plate"] == "15%")
check("payload: untouched settings = preset", it["plate", "layer_height"]["source"] == "preset" and it["plate", "enable_support"]["value"] == "1")
check("payload: every item has the contract's keys", all({"key", "label", "group", "value", "base", "source", "reason", "scope", "level", "type", "unit", "editable", "main"}
      <= set(i) for i in pay["settings"]) and pay["changed"] == 5, pay["changed"])
check("payload: refused overrides listed, a missing part ignored", sorted((i["scope"], i["key"]) for i in pay["invalid"]) == [("b", "nozzle_temperature"), ("plate", "bogus")], pay["invalid"])
check("payload is plain JSON", bool(json.dumps(pay)))
calls = []


def fake_rules(project, state, base, goal):
    calls.append((base.process, goal, len(state.bodies)))
    return [{"key": "process", "value": "0.28 Draft", "reason": "fast"}, {"key": "wall_loops", "value": 3, "reason": "thin"},
            {"key": "sparse_infill_density", "value": "15%", "reason": "same as the preset"}, {"key": "wall_loops", "value": 6, "reason": "loaded", "scope": "b"},
            {"key": "seam_position", "value": "back", "reason": "face", "scope": "a"}, {"key": "nonsense", "value": 1, "reason": ""}]


state = service.rebuild(two())[0]
r = S.resolve(two({"goal": "fast"}), state, fake_rules)
check("rules: called with base / goal, again after a preset switch", r.base.process == "0.28 Draft" and len(calls) == 2 and calls[0][1:] == ("fast", 2), calls)
ri = {(i["scope"], i["key"]): i for i in S.items(r)}
check("rules: value + reason, no-change dropped, bad one noted", ri["plate", "wall_loops"]["source"] == "rule" and ri["plate", "wall_loops"]["reason"] == "thin"
      and ri["plate", "sparse_infill_density"]["source"] == "preset" and any("nonsense" in x for x in r.notes), r.notes)
r = S.resolve(two({"process": "0.20 Normal", "overrides": {"plate": {"wall_loops": 2}}}), state, fake_rules)
ri = {(i["scope"], i["key"]): i for i in S.items(r)}
check("rules: the project's preset is not switched", r.base.process == "0.20 Normal" and r.base.sources["process"] == "project")
check("rules: the user's plate value beats plate and part rules, the rule stays known", ri["plate", "wall_loops"]["source"] == "user" and ri["plate", "wall_loops"]["value"] == "2"
      and ri["plate", "wall_loops"]["rule"]["value"] == "3" and ("b", "wall_loops") not in ri and ("a", "seam_position") in ri)

# ------------------------------------------------------------------ switched off = the plain file, byte for byte
clock = time.localtime
try:
    time.localtime = lambda *_: time.struct_time((2026, 1, 2, 3, 4, 6, 4, 2, 0))      # zip entries carry the time
    plain = two(ov)
    plain.pop("print")
    r0 = service.print_3mf(plain, TMP / "p0.3mf")
    r1 = service.print_3mf(two(ov, auto=False), TMP / "p1.3mf")
    r2 = service.print_3mf(proj(plain["features"], {}), TMP / "p2.3mf")
finally:
    time.localtime = clock
b0 = (TMP / "p0.3mf").read_bytes()
check("off: byte-identical 3MF", b0 == (TMP / "p1.3mf").read_bytes() == (TMP / "p2.3mf").read_bytes() and "auto" not in r1)
sha = hashlib.sha1(members(TMP / "p0.3mf")["3D/3dmodel.model"]).hexdigest()
check("off: same model text as before Stage 9", sha == "2b7a378dfaf4b982e80051a80555063376411be9", sha)

# ------------------------------------------------------------------ 3MF project
r3 = service.print_3mf(two(ov), TMP / "auto.3mf")
f = members(TMP / "auto.3mf")
check("3MF: settings inside", r3["auto"]["used"] and set(f) == {"[Content_Types].xml", "_rels/.rels", MODEL, PROJ, OBJ}, r3["auto"])
root = ElementTree.fromstring(f[MODEL])
ns = "{http://schemas.microsoft.com/3dmanufacturing/core/2015/02}"
check("3MF: made for the installed version", root.find(f"{ns}metadata[@name='Application']").text == "BambuStudio-02.03.04.05")
c = json.loads(f[PROJ])
check("3MF: values are text or lists of text", all(isinstance(v, str) or all(isinstance(x, str) for x in v) for v in c.values()))
check("3MF: preset names", (c["printer_settings_id"], c["print_settings_id"], c["filament_settings_id"]) == (FX.MACHINE, "My strong", ["My PLA"]))
check("3MF: parents", c["inherits_group"] == ["0.20 Normal", "Plain PLA", ""], c["inherits_group"])
check("3MF: changed keys listed against the system preset", c["different_settings_to_system"] == ["enable_support;outer_wall_speed;wall_loops", "nozzle_temperature", ""], c["different_settings_to_system"])
check("3MF: plate values", c["wall_loops"] == "5" and c["outer_wall_speed"] == ["75", "250", "100", "222"] and c["nozzle_temperature"] == ["225", "225"] and c["curr_bed_type"] == "High Temp Plate")
check("3MF: material code and one owner entry per filament variant", c["filament_ids"] == ["T00"] and c["filament_self_index"] == ["1", "1"])
check("3MF: the settings are not the user's folder or account", str(TMP) not in f[PROJ].decode() and "user_id" not in c)
ms = ElementTree.fromstring(f[OBJ])
mo = {o.find("metadata[@key='name']").get("value"): {x.get("key"): x.get("value") for x in o.findall("metadata")} for o in ms.findall("object")}
names = [x["name"] for x in pay["bodies"]]
check("3MF: part settings on their object only", mo[names[1]] == {"name": names[1], "extruder": "1", "sparse_infill_density": "60%", "brim_type": "outer_only"}
      and mo[names[0]] == {"name": names[0], "extruder": "1"}, mo)


def placed(files):
    """{object name: [min, max]} of the drawn positions."""
    rt = ElementTree.fromstring(files[MODEL])
    ob = {o.get("id"): o for o in rt.iter(ns + "object")}
    out = {}
    for item in rt.iter(ns + "item"):
        t = np.array([float(x) for x in item.get("transform").split()])
        o = ob[item.get("objectid")]
        V = np.array([[float(v.get(k)) for k in "xyz"] for cp in o.iter(ns + "component") for v in ob[cp.get("objectid")].iter(ns + "vertex")])
        V = V @ t[:9].reshape(3, 3) + t[9:]
        out[o.get("name")] = [V.min(0), V.max(0)]
    return out


def lay_box(state, lay, bid):
    from cad import printing
    V = printing.body_mesh(state.body(bid)["shape"], 0.01, 0.1)[0]
    M = np.array(lay["bodies"][bid]["m"]).reshape(4, 4)
    V = V @ M[:3, :3].T + M[:3, 3]
    return [V.min(0), V.max(0)]


pl, lay = placed(f), r3["layout"]
shift = np.array([175.0, 160.0, 0.0])
check("3MF: positions = our layout, centred on the slicer's plate", all(np.allclose(pl[nm], np.array(lay_box(state, lay, i)) + shift, atol=1e-4) for nm, i in zip(names, "ab")), pl)
wide = proj([box("w", [320, 40, 5])], {"autoSettings": True})
service.print_3mf(wide, TMP / "wide.3mf")
x0, x1 = (v[0] for v in list(placed(members(TMP / "wide.3mf")).values())[0])
check("3MF: a part too wide for both nozzles lies in the first nozzle's area", abs(x0 - 2.5) < 1e-4 and abs(x1 - 322.5) < 1e-4, [x0, x1])

# plates
check("plate grid: 2, 3, 5 plates", [bambu3mf.plate_origin(k, 2, 100, 100) for k in range(2)] == [(0, 0), (120, 0)] and bambu3mf.plate_origin(2, 3, 100, 100) == (0, -120)
      and bambu3mf.plate_origin(4, 5, 100, 50) == (120, -60) and bambu3mf.plate_origin(3, 4, 100, 100) == (120, -120))
many = proj([box("p1", [200, 200, 10]), box("p2", [200, 200, 10], 300), box("p3", [200, 200, 10], 600)], {"autoSettings": True, "slicing": {"overrides": {"bodies": {"p2": {"wall_loops": 9}}}}})
rm = service.print_3mf(many, TMP / "many.3mf")
fm = members(TMP / "many.3mf")
mp = placed(fm)
cs = [[round(float(v), 3) for v in (a + b2) / 2][:2] for a, b2 in mp.values()]
check("3MF: three plates on the slicer's grid", rm["layout"]["plates"] == 3 and cs == [[175, 160], [595, 160], [175, -224]], cs)
pm = [[x.get("value") for x in p.iter("metadata") if x.get("key") == "object_id"] for p in ElementTree.fromstring(fm[OBJ]).findall("plate")]
check("3MF: each object on its plate", [len(x) for x in pm] == [1, 1, 1] and len({x[0] for x in pm}) == 3, pm)

# print in place: one object with parts
with open(os.path.join(HERE, "regress", "library_hinge_flat.cadproj.json"), encoding="utf-8") as fh:
    hinge = json.load(fh)
hinge.pop("expect", None)
hs = service.rebuild(hinge)[0]
hb = S.printed_bodies(hinge, hs)
g1, g2 = [x["id"] for x in hb if x.get("group")][:2]
hinge.setdefault("print", {}).update(autoSettings=True, slicing={"overrides": {"bodies": {g1: {"wall_loops": 4, "enable_support": False}, g2: {"wall_loops": 7, "enable_support": True}}}})
rh = service.print_3mf(hinge, TMP / "hinge.3mf")
fh_ = members(TMP / "hinge.3mf")
ho = [o for o in ElementTree.fromstring(fh_[OBJ]).findall("object") if len(o.findall("part")) == 2]
check("in place: one object, two parts", len(ho) == 1, [x.get("id") for x in ho])
val = lambda el, k: next((x.get("value") for x in el.findall("metadata") if x.get("key") == k), None)  # noqa: E731
check("in place: walls per part, supports for the whole object (first one wins, noted)", [val(p, "wall_loops") for p in ho[0].findall("part")] == ["4", "7"]
      and val(ho[0], "enable_support") == "0" and val(ho[0], "wall_loops") is None and any("prints in place" in x for x in rh["auto"]["notes"]), rh["auto"]["notes"])
hp = list(placed(fh_).values())[0]
hl = [lay_box(hs, rh["layout"], g) for g in (g1, g2)]
check("in place: the parts keep their places", np.allclose(np.array(hp) - shift, [np.min([x[0] for x in hl], 0), np.max([x[1] for x in hl], 0)], atol=1e-4))

# ------------------------------------------------------------------ test slice with the stand-in program
slicer.clear_cache()
s1 = service.slice_start(two(ov), wait=True)
res = s1["result"]
check("slice: verified, plate and part values counted", s1["status"] == "done" and res["verified"] and not res["missing"] and res["checked"]["parts"] == 2, [s1.get("error"), res and res["missing"]])
check("slice: time, grams, per feature", res["grams"] == 27.5 and res["model_time_s"] == 2750 and res["time_s"] == 3050 and res["features"]["Outer wall"] == 1100, res)
vol = 2.5 * np.pi * 1.75 ** 2 / 4 * 1.25 / 1000
check("slice: supports used, their time and grams", res["support"]["used"] and res["support"]["time_s"] == 50 and abs(res["support"]["g"] - vol) < 0.006, res["support"])
check("slice: cached by content", service.slice_start(two(ov))["result"]["cached"] and service.slice_start(two(ov), peek=True)["status"] == "done"
      and service.slice_start(two({"process": "0.20 Normal"}), peek=True)["status"] == "none")
s2 = service.slice_start(two({"process": "0.20 Normal"}), wait=True)["result"]
check("slice: other settings, other answer, no supports", s2["grams"] == 11 and s2["support"] == {"used": False, "time_s": 0, "g": 0.0}, s2["support"])
s3 = service.slice_start(many, wait=True)["result"]
check("slice: several plates", [p["plate"] for p in s3["plates"]] == [1, 2, 3] and s3["verified"] and abs(sum(p["grams"] for p in s3["plates"]) - s3["grams"]) < 0.01)
check("slice: parts printed in place checked too", service.slice_start(hinge, wait=True)["result"]["checked"]["parts"] == 3)


def fake(mode, p=None, **kw):
    os.environ["FAKE_SLICER"] = mode
    slicer.clear_cache()
    try:
        return service.slice_start(p or two(ov), wait=True, **kw)
    finally:
        os.environ.pop("FAKE_SLICER")


x = fake("ignore")
check("not verified: settings ignored although the program reports success", x["status"] == "done" and not x["result"]["verified"]
      and {"wall_loops", "print_settings_id", "curr_bed_type"} <= {q["key"] for q in x["result"]["missing"]}, x["result"]["missing"][:3])
x = fake("drop:wall_loops")["result"]
check("not verified: the one lost plate value is named", [(q["scope"], q["key"], q["want"], q["got"]) for q in x["missing"]] == [("plate", "wall_loops", "5", None)], x["missing"])
x = fake("drop:brim_type")["result"]
check("not verified: the one lost part value is named", [(q["scope"], q["key"]) for q in x["missing"]] == [("b", "brim_type")], x["missing"])
x = fake("crash_export")
check("crash while writing back: time / grams still known, part values unproven", x["status"] == "done" and x["result"]["grams"] == 27.5 and not x["result"]["verified"]
      and {q["scope"] for q in x["result"]["missing"]} == {"b"}, x.get("error"))
x = fake("refuse")
check("refused plate: the slicer's reason", x["status"] == "error" and "boundary of the heated bed" in x["error"], x["error"])
check("no result at all = error", fake("crash")["status"] == "error")
tmp0 = {p for p in os.listdir(tempfile.gettempdir()) if p.startswith("compucad_slice_")}
log = TMP / "log.txt"
os.environ["FAKE_SLICER_LOG"] = str(log)
t0 = time.time()
x = fake("hang", limit=2)
pids = [int(v) for v in log.read_text().split()]
time.sleep(0.3)
check("time limit: stopped with its child process", x["status"] == "error" and "longer than 2 s" in x["error"] and time.time() - t0 < 15 and not any(alive(v) for v in pids), [x["error"], pids])
log.unlink()
os.environ["FAKE_SLICER"] = "hang"
slicer.clear_cache()
a1 = service.slice_start(two(ov))
a2 = service.slice_start(two({"process": "0.20 Normal"}))
for _ in range(200):
    if log.exists() and log.read_text().strip():
        break
    time.sleep(0.05)
free = threading.Event()
th = threading.Thread(target=lambda: (service.GEOM_LOCK.acquire(), free.set(), service.GEOM_LOCK.release()))
th.start()
check("the model stays free during a slice", free.wait(2))
check("one slice at a time, the second waits", service.slice_status(a1["id"])["status"] == "running" and service.slice_status(a2["id"])["status"] == "queued")
service.slice_cancel(a2["id"])
service.slice_cancel(a1["id"])
e1, e2 = wait(service.slice_status(a1["id"])), wait(service.slice_status(a2["id"]))
time.sleep(0.3)
pids = [int(v) for v in log.read_text().split()]
check("cancel: both ended, only one had started, its processes are gone", e1["status"] == e2["status"] == "cancelled" and len(pids) == 2 and not any(alive(v) for v in pids), [e1["status"], e2["status"], pids])
del os.environ["FAKE_SLICER"], os.environ["FAKE_SLICER_LOG"]
time.sleep(0.5)
check("temporary folders removed", {p for p in os.listdir(tempfile.gettempdir()) if p.startswith("compucad_slice_")} <= tmp0)

# ------------------------------------------------------------------ API and fallback to the plain file
from cad import server as SV  # noqa: E402


def api(fn, **kw):
    q = fn(SV.SlicingReq(**kw))
    return getattr(q, "status_code", 200), json.loads(q.body)


check("API: presets, settings, slice, status, cancel", api(SV.api_slicing_presets, project=two())[1]["available"] and api(SV.api_slicing_settings, project=two(ov))[1]["changed"] == 5)
c0, j = api(SV.api_slicing_slice, project=two(ov))
j = wait(j)
check("API: slice result", c0 == 200 and j["status"] == "done" and j["result"]["verified"], j.get("error"))
q = SV.api_slicing_status("nope")
check("API: unknown job = 400", q.status_code == 400 and json.loads(q.body)["sliceError"])
os.environ["FORGE_NO_SLICER"] = "1"
real_exports, SV.EXPORTS = SV.EXPORTS, TMP
real_rel, SV._rel = SV._rel, str
try:
    from cad import printing
    find, printing.find_slicers = printing.find_slicers, lambda: [{"key": "bambu", "label": "Bambu Studio", "path": "x"}, {"key": "orca", "label": "Orca", "path": "y"}]
    q = json.loads(SV.api_print_send(SV.PrintReq(project=two(ov), dry=True)).body)
    check("send: file with settings", q["auto"]["used"] and q["auto"]["base"]["process"] == "My strong" and PROJ in members(TMP / "print" / "slicing test.3mf"), q)
    q = json.loads(SV.api_print_send(SV.PrintReq(project=two(ov), dry=True, slicer="orca")).body)
    check("send: another slicer gets the plain file and says so", not q["auto"]["used"] and "Bambu Studio" in q["auto"]["message"] and PROJ not in members(TMP / "print" / "slicing test.3mf"), q["auto"])
    q = SV.api_print_3mf(SV.PrintReq(project=two(ov)))
    check("download: header says automatic", q.headers["X-Print-Auto"] == "1")
    q = SV.api_print_3mf(SV.PrintReq(project=two(ov, auto=False)))
    check("download: no header when off", "X-Print-Auto" not in q.headers)
    os.environ["FORGE_BBL_EXE"] = "none"
    q = SV.api_print_3mf(SV.PrintReq(project=two(ov)))
    check("no slicer: plain file + reason", q.headers["X-Print-Auto"] == "0" and "not found" in q.headers["X-Print-Note"], dict(q.headers))
    check("no slicer: payload and lists say why", not service.slicing_settings(two())["available"] and "not found" in service.slicing_presets(two())["message"]
          and api(SV.api_slicing_slice, project=two())[0] == 400)
finally:
    SV.EXPORTS, SV._rel, printing.find_slicers = real_exports, real_rel, find

# panel additions: plate types and "last used" for the pickers, the checkbox choice for new projects
FX.install(TMP / "panel")
q = api(SV.api_slicing_settings, project=two(ov))[1]
check("payload: plate types of the chosen filament", {"value", "label", "filamentOk", "default"} <= set(q["plateTypes"][0]) and any(p["value"] == q["base"]["plateType"] for p in q["plateTypes"]), q["plateTypes"][:2])
q = api(SV.api_slicing_presets, project=two())[1]
check("lists: what the slicer had last, names only", set(q["lastUsed"]) == {"machine", "process", "filament", "plateType"}
      and (q["lastUsed"]["process"], q["lastUsed"]["filament"]) == ("0.28 Draft", "My PLA"), q["lastUsed"])
keep = SV.PROJECTS, SV._set_current
SV.PROJECTS, SV._set_current = TMP / "new", lambda p: None
try:
    prefs.save({"autoSettings": True})
    a = SV.new_project(SV.NewReq(name="n"))["project"]
    prefs.save({"autoSettings": False})
    b = SV.new_project(SV.NewReq(name="n"))["project"]
    check("new project: ticked only when the box was ticked last", a.get("print") == {"autoSettings": True} and "print" not in b, [a.get("print"), b.get("print")])
finally:
    SV.PROJECTS, SV._set_current = keep
    prefs.save({"autoSettings": None})

# broken presets
FX.install(TMP / "broken")
(TMP / "broken/profiles/BBL/process/0.20 Normal.json").write_text("{ not json")
(TMP / "broken/config/user/u1/process/x.json").write_text("{ no")
(TMP / "broken/config/BambuStudio.conf").write_text("garbage")
q = service.print_3mf(two({"process": "0.20 Normal"}), TMP / "broken.3mf")
check("unreadable presets: plain file with a message", not q["auto"]["used"] and PROJ not in members(TMP / "broken.3mf"), q["auto"]["message"])

r = subprocess.run([sys.executable, "cadctl.py", "slice", "-h"], cwd=os.path.dirname(HERE), capture_output=True, text=True)
check("cadctl slice is there", r.returncode == 0 and "--no-run" in r.stdout)
FX.install(TMP / "inst")
(TMP / "cli.cadproj.json").write_text(json.dumps(two({})))
r = subprocess.run([sys.executable, "cadctl.py", "slice", str(TMP / "cli.cadproj.json"), "--process", "My strong", "--set", "wall_loops=6", "--set", "b:brim_type=no_brim", "-o", str(TMP / "cli.3mf")],
                   cwd=os.path.dirname(HERE), capture_output=True, text=True)
check("cadctl slice: time, grams, verified, file", r.returncode == 0 and "Verified: yes" in r.stdout and "27 g" in r.stdout and PROJ in members(TMP / "cli.3mf"), r.stdout + r.stderr)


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
        bb = P.resolve_base({})
    except SliceError as exc:
        print("skip  real slicer:", exc)
        return
    print(f"      real slicer {bb.version}: {bb.machine} / {bb.process} / {bb.filament}")
    check("real: printer default presets", set(bb.sources.values()) == {"printer default"}, bb.sources)
    strong = {"wall_loops": 6, "sparse_infill_density": 60}
    size = [40, 40, 40]

    def run(plate=None, bodies=None, p=None):
        q = p or proj([box("a", size), box("b", size, 60)], {})
        q["print"] = {**(q.get("print") or {}), "autoSettings": True, "slicing": {"overrides": {"plate": plate or {}, "bodies": bodies or {}}}}
        s = service.slice_start(q, wait=True)
        rs = s.get("result") or {}
        print(f"      {plate} {bodies}: {s['status']} {s.get('error', '')} {rs.get('time_s')} s, {rs.get('grams')} g, missing {rs.get('missing')}")
        return rs
    base = run()
    check("real: base verified", base.get("verified"), base.get("missing"))
    allp = run(plate={**strong, "outer_wall_speed": "x0.5", "nozzle_temperature": 215})
    check("real: plate values echoed and used", allp["verified"] and allp["grams"] > 1.5 * base["grams"], allp["missing"])
    both = run(bodies={"a": strong, "b": strong})
    plate_only = run(plate=strong)
    check("real: the same values per part give the same print as on the plate", both["verified"] and both["checked"]["parts"] == 4 and abs(both["grams"] - plate_only["grams"]) < 0.01 * plate_only["grams"],
          [both["grams"], plate_only["grams"]])
    one = run(bodies={"b": strong})
    check("real: values on one of two parts change that part only", one["verified"] and abs(one["grams"] - (base["grams"] + both["grams"]) / 2) < 0.02 * one["grams"], [base["grams"], one["grams"], both["grams"]])
    sup = proj([{"id": "s", "type": "box", "size": [10, 10, 20], "position": [0, 0, 0], "operation": "new"},
                {"id": "t", "type": "box", "size": [50, 30, 4], "position": [0, 0, 20], "operation": "join"}], {})
    off, on = run(plate={"enable_support": False}, p=json.loads(json.dumps(sup))), run(plate={"enable_support": True}, p=sup)
    check("real: supports switched on are printed and weighed", not off["support"]["used"] and on["support"]["used"] and 0 < on["support"]["g"] < on["grams"]
          and abs(on["grams"] - on["support"]["g"] - off["grams"]) < 0.25 * off["grams"], [off["grams"], on["grams"], on["support"]])
    big = proj([box("p1", [200, 200, 2]), box("p2", [200, 200, 2], 300)], {})
    pp = run(bodies={"p2": {"layer_height": 0.24}}, p=big)
    check("real: two plates, one part per plate", [p["plate"] for p in pp["plates"]] == [1, 2] and pp["verified"] and pp["plates"][0]["grams"] > 10, pp["missing"])
    hg = json.loads(json.dumps(hinge))
    h0, h1 = run(p=json.loads(json.dumps(hg))), run(bodies={g2: strong}, p=hg)
    check("real: walls of one print-in-place part", h1["verified"] and h1["checked"]["parts"] == 2 and h1["grams"] > h0["grams"] * 1.02, [h0["grams"], h1["grams"]])
    # the echo check against the real program: a file it does not accept as its own
    with service.GEOM_LOCK:
        q = two({"overrides": {"plate": {"wall_loops": 5}, "bodies": {"b": {"brim_type": "outer_only"}}}})
        job = service._slicing_job(q, service.rebuild(q)[0])
    job["files"][MODEL] = re.sub("BambuStudio-[0-9.]+", "CompuCAD", job["files"][MODEL])
    job["key"] = "foreign"
    s = slicer.start(job, wait=True)
    check("real: settings it ignored are found out", s["status"] == "error" or not s["result"]["verified"], [s["status"], s.get("error")])


real()
import shutil  # noqa: E402
shutil.rmtree(TMP, ignore_errors=True)
print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'all slicing checks passed'}")
sys.exit(1 if FAILS else 0)
