"""Compare print settings (cad/slicing/compare.py): the goals side by side, strength with each row's walls / infill, the
lightest settings that still hold, and what "Use this" stores.

    .venv/Scripts/python tests/slicing_compare_test.py [--no-real]
Made-up presets and the stand-in slicer (slicing_fixtures.py, fake_slicer.py); the strength check is the real one (Draft, the
bracket of sim_bracket.cadproj.json). The last part uses the installed slicer when there is one (system presets only, no
window) and is skipped otherwise. Exit code 0 when every check passes.
"""
import copy
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path[:0] = [ROOT, HERE]
os.environ["FORGE_NO_SLICER"] = "1"
for _k in ("FORGE_BBL_EXE", "FORGE_BBL_PROFILES", "FORGE_BBL_CONFIG", "FORGE_BBL_VERSION", "FORGE_PRINT_PREFS", "FAKE_SLICER"):
    os.environ.pop(_k, None)
import slicing_fixtures as FX  # noqa: E402
from cad import service  # noqa: E402
from cad.sim import worker  # noqa: E402
from cad.slicing import SliceError, compare, presets as P, slicer  # noqa: E402

FAILS = []
TMP = Path(tempfile.mkdtemp(prefix="compare_test_"))
FX.install(TMP)
LOG = TMP / "runs.log"
os.environ["FAKE_SLICER_LOG"] = str(LOG)
BRACKET = json.loads(Path(HERE, "sim_bracket.cadproj.json").read_text(encoding="utf-8"))
GOALS = ["strong", "balanced", "fast", "least"]


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:500]}]"))
    if not cond:
        FAILS.append(name)


def bracket(load="2 kg", **print_):
    p = copy.deepcopy(BRACKET)
    p["simulations"][0]["loads"][0]["value"] = load
    if print_:
        p["print"] = print_
    return p


def run(p, **kw):
    return service.compare_start(p, wait=True, **kw)


def rows(st):
    return {r["id"]: r for r in st["rows"]}


def table(st):
    """What the user reads (no ids of the run)."""
    return [(r["id"], r["values"], r["current"], r["sameAs"], (r["slice"] or {}).get("grams"), (r["slice"] or {}).get("time_s"),
             (r["strength"] or {}).get("sf"), r.get("none"), r["apply"]) for r in st["rows"]], st["notes"], st["lightestNote"]


def used(p, row):
    """The project after "Use this" on a row, as the panel stores it."""
    q = copy.deepcopy(p)
    s = q.setdefault("print", {}).setdefault("slicing", {})
    compare_values = s.pop("fromCompare", [])
    for scope, key, value in compare_values:
        ov = s.get("overrides", {})
        d = ov.get("plate", {}) if scope == "plate" else ov.get("bodies", {}).get(scope, {})
        if d.get(key) == value:
            d.pop(key)
    s["goal"] = row["apply"]["goal"]
    for scope, key, value in row["apply"]["set"]:
        ov = s.setdefault("overrides", {})
        d = ov.setdefault("plate", {}) if scope == "plate" else ov.setdefault("bodies", {}).setdefault(scope, {})
        d[key] = value
    if row["apply"]["set"]:
        s["fromCompare"] = row["apply"]["set"]
    return q


def single(p):
    """One ordinary test slice of a project."""
    st = service.slice_start(p, wait=True)
    return st["result"]


def simulate(p, values, level="draft"):
    """An ordinary strength check with these walls / infill / pattern."""
    q = copy.deepcopy(p)
    s = q["simulations"][0]
    s["print"] = {**(s.get("print") or {}), "walls": values["walls"], "infill": values["infill"], "layerDir": "print",
                  "pattern": compare.SIM_PATTERNS.get(values["pattern"], "lines")}
    st = service.sim_run(q, s["id"], level=level, wait=True)
    return st["result"]["summary"]


def alive(pid):
    out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True).stdout
    return str(pid) in out


# ------------------------------------------------------------------ the table
p = bracket()
before = json.dumps(p)
worker.clear_cache()
st = run(p)
r = rows(st)
check("compare: done, the four goals and the lightest", st["status"] == "done" and [x["id"] for x in st["rows"]] == GOALS + ["lightest"], [st["status"], st.get("error"), list(r)])
check("the project passed in is not changed", json.dumps(p) == before)
check("every row is sliced and confirmed", all(x["slice"]["verified"] and x["slice"]["grams"] > 0 for x in st["rows"]), [x["slice"] for x in st["rows"]])
check("every row is strength checked: safety factor and max load in kg", all(x["strength"]["sf"] > 0 and "kg" in x["strength"]["maxLoad"] for x in st["rows"]), [x["strength"] for x in st["rows"]])
check("load case named, with its target", st["sim"] == "sim1" and st["target"] == 2 and st["sims"] == [{"id": "sim1", "name": "Shelf load"}], [st["sim"], st["target"]])
check("strong: more filament and stronger than least", r["strong"]["slice"]["grams"] > r["least"]["slice"]["grams"] and r["strong"]["strength"]["sf"] > r["least"]["strength"]["sf"])
check("current = the goal Send uses now", [x["id"] for x in st["rows"] if x["current"]] == ["balanced"], [x["id"] for x in st["rows"] if x["current"]])
check("the same settings are said and sliced once", r["fast"]["sameAs"] == "balanced" and r["fast"]["slice"] == r["balanced"]["slice"], r["fast"]["sameAs"])
check("... so there are fewer slices than rows", st["stats"]["slices"] <= 4, st["stats"])
check("estimate is said to be one", any("estimate" in n for n in st["notes"]), st["notes"])
light = r["lightest"]
meeting = [x["slice"]["grams"] for x in st["rows"] if x["strength"]["meets"]]
check("lightest: meets the target with the least filament of all", light["strength"]["meets"] and light["slice"]["grams"] == min(meeting), [light["slice"]["grams"], meeting])
for x in st["rows"][:4]:
    s = simulate(p, x["values"])
    if abs(s["minSafety"]["value"] - x["strength"]["sf"]) > 1e-4 or s["maxLoad"]["text"] != x["strength"]["maxLoad"]:
        check(f"{x['id']}: safety factor as a separate check gives it", False, [s["minSafety"]["value"], x["strength"]])
check("safety factors = separate strength checks with those walls and infill",
      all(abs(simulate(p, x["values"])["minSafety"]["value"] - x["strength"]["sf"]) < 1e-4 for x in st["rows"]))
check("grams and time = a separate test slice of each row used", all((lambda s: (s["grams"], s["time_s"]) == (x["slice"]["grams"], x["slice"]["time_s"]))(single(used(p, x))) for x in st["rows"]))

# ------------------------------------------------------------------ the same answer again; nothing left behind for the rules
worker.clear_cache()
compare.clear_cache()
slicer.clear_cache()
first = run(p)
n_cache = len(worker._CACHE)
second = run(p)
check("run twice: the same table", table(first) == table(second) == table(st), [table(first)[0][:2], table(second)[0][:2]])
check("... the second without any new slice or strength check", second["stats"] == {"slices": 0, "sims": 0}, second["stats"])
check("comparing leaves no result the strength rule could pick up", n_cache == 0 and len(worker._CACHE) == 0, len(worker._CACHE))

# ------------------------------------------------------------------ the lightest search
heavy = bracket("10 kg")
st = run(heavy)
r = rows(st)
light = r["lightest"]
check("10 kg: balanced is too weak", not r["balanced"]["strength"]["meets"] and r["strong"]["strength"]["meets"], [r["balanced"]["strength"], r["strong"]["strength"]])
check("lightest: found by searching walls and infill", light["strength"]["meets"] and light["apply"]["goal"] == "balanced" and len(light["apply"]["set"]) == 2 and light["sameAs"] is None, light)
check("... lighter than strong", light["slice"]["grams"] < r["strong"]["slice"]["grams"], [light["slice"]["grams"], r["strong"]["slice"]["grams"]])
check("... its strength was simulated for exactly its walls and infill", abs(simulate(heavy, light["values"])["minSafety"]["value"] - light["strength"]["sf"]) < 1e-4)
check("... its grams were sliced from exactly its settings", single(used(heavy, light))["grams"] == light["slice"]["grams"])
check("... bounded", st["stats"]["sims"] <= len(GOALS) + compare.MAX_SEARCH and st["stats"]["slices"] <= len(GOALS) + compare.MAX_LIGHT_SLICES, st["stats"])
after = used(heavy, light)
again = run(after)
a = rows(again)
check("after Use this: the same table (the stored values count as Compare's, not the user's)",
      [(x["id"], x["values"], (x["slice"] or {}).get("grams")) for x in again["rows"]] == [(x["id"], x["values"], (x["slice"] or {}).get("grams")) for x in st["rows"]],
      [list(a), [x["values"] for x in again["rows"]]])
check("... and the lightest is now the current one", a["lightest"]["current"] and not a["balanced"]["current"], [x["id"] for x in again["rows"] if x["current"]])
changed = copy.deepcopy(after)
changed["print"]["slicing"]["overrides"]["plate"]["wall_loops"] = "4"
mine = run(changed)
check("a value changed afterwards is the user's own: kept in every row, and said", all(x["values"]["walls"] == 4 for x in mine["rows"] if x["values"])
      and any("Your own walls are kept" in n for n in mine["notes"]), [mine["notes"], [x["values"] for x in mine["rows"]]])
pinned = run(bracket("2 kg", slicing={"overrides": {"plate": {"wall_loops": 3, "sparse_infill_density": "20%"}}}))
check("own walls and infill: the rows that become identical are sliced once", any(x["sameAs"] for x in pinned["rows"]) and pinned["stats"]["slices"] <= 3, pinned["stats"])
check("... the lightest search says it has nothing to vary", any("cannot change them" in n for n in pinned["notes"]), pinned["notes"])

# ------------------------------------------------------------------ nothing meets the target
st = run(bracket("40 kg"))
r = rows(st)
check("40 kg: nothing holds, said plainly with the best found", r["lightest"]["apply"] is None and "Nothing meets the safety target of 2" in r["lightest"]["none"]
      and "best found is a safety factor of" in r["lightest"]["none"] and st["lightestNote"] == r["lightest"]["none"], r["lightest"])
check("... without a long search", st["stats"]["sims"] <= len(GOALS) + 1, st["stats"])

# ------------------------------------------------------------------ a passed strength check (the rules keep it as a floor)
floor = bracket()
floor["simulations"][0]["print"] = {"layerDir": "print", "infill": 35, "walls": 4, "pattern": "gyroid"}
worker.clear_cache()
compare.clear_cache()
free = run(floor)
check("no result yet: no floor, the goals as they are", rows(free)["balanced"]["values"]["infill"] == 15 and "current" not in rows(free), rows(free)["balanced"]["values"])
s = service.sim_run(floor, "sim1", wait=True)
check("the load case passes as stored", s["result"]["summary"]["verdict"] == "ok")
n_cache = len(worker._CACHE)
st = run(floor)
r = rows(st)
now = service.slicing_settings(floor)
check("with its result: Send keeps it as a floor, so there is a row Current settings", st["rows"][0]["id"] == "current" and r["current"]["current"]
      and r["current"]["values"]["infill"] == 35 and r["current"]["values"]["walls"] == 4 and r["current"]["apply"] is None
      and any(i["key"] == "sparse_infill_density" and i["value"] == "35%" for i in now["settings"]), r["current"]["values"])
check("... the goals answer the same as without it", [r[g]["values"] for g in GOALS] == [rows(free)[g]["values"] for g in GOALS], [r[g]["values"] for g in GOALS])
check("... Use this stores what the floor would otherwise raise", ["plate", "sparse_infill_density", "15%"] in r["balanced"]["apply"]["set"], r["balanced"]["apply"])
q = used(floor, r["balanced"])
got = {i["key"]: i["value"] for i in service.slicing_settings(q)["settings"] if i["scope"] == "plate"}
check("... and then Send really has the row's values", got["wall_loops"] == "2" and got["sparse_infill_density"] == "15%", got)
check("... grams = the row's", single(q)["grams"] == r["balanced"]["slice"]["grams"])
check("comparing adds nothing to the strength results", len(worker._CACHE) == n_cache, [n_cache, len(worker._CACHE)])
check("run twice with a floor: the same table", table(run(floor)) == table(st))
worker.clear_cache()

# ------------------------------------------------------------------ several parts, several load cases, no load case
two = bracket("10 kg")
two["features"].append({"id": "bx", "type": "box", "size": [20, 20, 10], "position": [60, 0, 0], "operation": "new"})
two["bodies"]["bx"] = {"name": "Spacer"}
two["simulations"].append(dict(copy.deepcopy(two["simulations"][0]), id="sim2", name="Light shelf"))
two["simulations"][1]["loads"][0]["value"] = "1 kg"
st = run(two)
light = rows(st)["lightest"]
check("two parts: strength is for the loaded one, and said", any("for Bracket only" in n for n in st["notes"]), st["notes"])
check("... the lightest changes only that part", light["apply"]["set"] and all(x[0] == "ex1" for x in light["apply"]["set"]), light["apply"])
check("... used: the other part keeps the preset", single(used(two, light))["grams"] == light["slice"]["grams"] and light["slice"]["grams"] < rows(st)["strong"]["slice"]["grams"])
check("two load cases: the first is used", st["sim"] == "sim1" and [x["id"] for x in st["sims"]] == ["sim1", "sim2"])
st2 = run(two, sim="sim2")
check("... or the chosen one", st2["sim"] == "sim2" and rows(st2)["balanced"]["strength"]["sf"] > 5 * rows(st)["balanced"]["strength"]["sf"], rows(st2)["balanced"]["strength"])
bad = copy.deepcopy(two)
bad["simulations"][0]["supports"] = []
st = run(bad)
check("a load case that can't run is skipped for the first usable one", st["sim"] == "sim2" and not st["simProblem"], [st["sim"], st["simProblem"]])
st = run(bad, sim="sim1")
check("... chosen: no strength and the reason, the slices still there", "Add a support" in st["simProblem"] and all(x["strength"] is None and x["slice"]["grams"] > 0 for x in st["rows"])
      and "lightest" not in rows(st), st["simProblem"])
bend = bracket()
bend["simulations"][0]["loads"] = [{"id": "d1", "kind": "displacement", "value": "1 mm", "faces": bend["simulations"][0]["loads"][0]["faces"]}]
st = run(bend)
check("a deflection check is not a load to hold", "bends" in st["simProblem"] and "lightest" not in rows(st), st["simProblem"])
none = bracket()
none.pop("simulations")
st = run(none)
check("no load case: time and grams only, with one line saying why", st["status"] == "done" and st["simProblem"] == "Add a load case in SIMULATE to compare strength."
      and [x["id"] for x in st["rows"]] == GOALS and all(x["strength"] is None and x["slice"]["grams"] > 0 for x in st["rows"]) and st["stats"]["sims"] == 0, st["simProblem"])
st = run(none, sim="nope")
check("... (a load case id is then ignored)", st["status"] == "done")
st = run(bracket(), sim="nope")
check("an unknown load case is an error", st["status"] == "error" and "nope" in st["error"], st.get("error"))
real_exec, worker._execute = worker._execute, lambda *a_, **k_: (_ for _ in ()).throw(RuntimeError("solver fell over"))
compare.clear_cache()
st = run(bracket("3 kg"))
worker._execute = real_exec
check("a failed strength check: a reason in the row, the comparison goes on", st["status"] == "done" and all("solver fell over" in rows(st)[g]["strength"]["error"]
      and rows(st)[g]["slice"]["grams"] > 0 for g in GOALS), [st["status"], rows(st)["strong"]["strength"]])

# ------------------------------------------------------------------ partial rows, cancel, one at a time
os.environ["FAKE_SLICER"] = "slow:1.5"
slicer.clear_cache()
st = service.compare_start(bracket())
seen, t0 = None, time.time()
while time.time() - t0 < 60:
    st = service.compare_status(st["id"])
    done = [x for x in st["rows"] if x["state"] == "done"]
    if done and st["status"] == "running":
        seen = (len(done), len(st["rows"]), st["progress"], st["message"])
        break
    time.sleep(0.1)
check("rows fill one by one, with progress and a message", seen and seen[0] < seen[1] and 0 < seen[2] < 1 and seen[3], seen)
os.environ["FAKE_SLICER"] = "hang"
slicer.clear_cache()
LOG.write_text("")
other = service.compare_start(bracket("5 kg"))
t0 = time.time()
while time.time() - t0 < 60 and not LOG.read_text().strip():
    time.sleep(0.1)
check("a new comparison stops the one before", service.compare_status(st["id"])["status"] == "cancelled", service.compare_status(st["id"])["status"])
time.sleep(0.5)
pids = [int(x) for x in LOG.read_text().split() if x.isdigit()]
check("the hanging slice runs", pids and all(alive(x) for x in pids), pids)
t0 = time.time()
service.compare_cancel(other["id"])
while time.time() - t0 < 20 and service.compare_status(other["id"])["status"] in ("queued", "running"):
    time.sleep(0.05)
check("cancel: stopped quickly", service.compare_status(other["id"])["status"] == "cancelled" and time.time() - t0 < 8, [service.compare_status(other["id"])["status"], time.time() - t0])
time.sleep(1.0)
check("... and our slicer processes are gone", pids and not any(alive(x) for x in pids), pids)
os.environ["FAKE_SLICER"] = "refuse"
slicer.clear_cache()
st = run(bracket())
check("a refused slice: the reason in the row, the rest goes on", st["status"] == "done" and all("refused" in rows(st)[g]["slice"]["error"] for g in GOALS), rows(st)["strong"]["slice"])
os.environ["FAKE_SLICER"] = "drop:wall_loops"
slicer.clear_cache()
st = run(bracket())
check("settings that did not arrive: the row says not confirmed", not rows(st)["strong"]["slice"]["verified"], rows(st)["strong"]["slice"])
os.environ.pop("FAKE_SLICER")
slicer.clear_cache()
exe, os.environ["FORGE_BBL_EXE"] = os.environ["FORGE_BBL_EXE"], "none"
st = run(bracket())
os.environ["FORGE_BBL_EXE"] = exe
check("no slicer: an error with the reason", st["status"] == "error" and "Bambu Studio" in st["error"], st.get("error"))
try:
    service.compare_status("nothing")
    check("unknown id", False)
except SliceError:
    check("unknown id", True)

# ------------------------------------------------------------------ the command line
f = TMP / "bracket.cadproj.json"
f.write_text(json.dumps(bracket("10 kg")), encoding="utf-8")
env = dict(os.environ, PYTHONIOENCODING="utf-8")
out = subprocess.run([sys.executable, os.path.join(ROOT, "cadctl.py"), "slice", str(f), "--compare", "--sim", "sim1"], capture_output=True, text=True, encoding="utf-8", env=env, timeout=600)
check("cadctl slice --compare: the table", out.returncode == 0 and all(s in out.stdout for s in ("Load case: Shelf load", "Strong", "Least filament", "* Balanced", "Lightest that still holds", "safety", "kg")),
      [out.returncode, out.stdout[-900:], out.stderr[-300:]])
check("... the project file is not changed", json.loads(f.read_text(encoding="utf-8")) == bracket("10 kg"))


# ------------------------------------------------------------------ the real program (skipped without one)
def real():
    for k in ("FORGE_BBL_EXE", "FORGE_BBL_PROFILES", "FORGE_BBL_VERSION", "FAKE_SLICER_LOG"):
        os.environ.pop(k, None)
    os.environ["FORGE_BBL_CONFIG"] = str(TMP / "empty")          # system presets only: the user's own are not looked at
    os.environ["FORGE_PRINT_PREFS"] = str(TMP / "empty.json")
    if "--no-real" in sys.argv or P.find_install() is None:
        print("skip  real slicer: not installed")
        return
    slicer.clear_cache()
    compare.clear_cache()
    worker.clear_cache()
    p = bracket("10 kg")
    t0 = time.time()
    st = run(p)
    if st["status"] == "error":
        print("skip  real slicer:", st["error"])
        return
    print(f"      real compare in {time.time() - t0:.0f} s, {st['stats']}")
    for x in st["rows"]:
        v, sl, sg = x["values"], x["slice"] or {}, x["strength"] or {}
        print(f"      {x['label']:<28}{v and (v['walls'], v['infill'], v['pattern'])}  {sl.get('time_s')} s  {sl.get('grams')} g  sf {sg.get('sf')}  {x.get('none') or ''}")
    r = rows(st)
    check("real: every row sliced and confirmed", st["status"] == "done" and all(x["slice"]["verified"] for x in st["rows"] if x["slice"]), [x["slice"] for x in st["rows"]])
    g = {k: r[k]["slice"]["grams"] for k in GOALS}
    check("real: strong > balanced >= least in filament", g["strong"] > g["balanced"] and g["balanced"] >= g["least"], g)
    check("real: the lightest holds and is the lightest that does", r["lightest"]["strength"]["meets"] and r["lightest"]["slice"]["grams"]
          == min(x["slice"]["grams"] for x in st["rows"] if x["strength"]["meets"]), r["lightest"]["slice"])
    slicer.clear_cache()
    singles = {x["id"]: single(used(p, x)) for x in st["rows"]}
    check("real: grams and time = separate single slices", all(singles[x["id"]]["grams"] == x["slice"]["grams"] and abs(singles[x["id"]]["time_s"] - x["slice"]["time_s"]) <= 1
          for x in st["rows"]), {k: (v["grams"], v["time_s"]) for k, v in singles.items()})
    worker.clear_cache()
    check("real: safety factors = separate strength checks", all(abs(simulate(p, x["values"])["minSafety"]["value"] - x["strength"]["sf"]) < 1e-4 for x in st["rows"]))
    worker.clear_cache()
    check("real: run twice, the same table", table(run(p)) == table(st))


try:
    real()
finally:
    slicer.shutdown()
    worker.shutdown()
print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s): {FAILS}")
sys.exit(1 if FAILS else 0)
