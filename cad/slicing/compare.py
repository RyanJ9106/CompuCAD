"""Compare print settings (Stage 9C): the four goals sliced and strength checked side by side, plus the lightest
settings that still meet the load case's safety target.

Nothing is written to the project: every row is computed on a copy. One background job (one at a time: a new one stops
the one before), with rows that fill as they finish and Cancel that stops only the processes started here.

What a row holds
- The settings of a goal = preset < rules < the user's own values, as Send computes them, with ONE difference: the rule
  that keeps a passed strength check's walls / infill as a floor is left out (the load case is not shown to the rules).
  Every row is strength checked for its own walls / infill anyway, and the floor depends on which results happen to be in
  memory: without this the same comparison would answer differently the second time.
- "Current settings": only when what Send would use now differs from every goal (e.g. that floor raises it).
- Strength: the load case run for the row's walls / infill / pattern of the checked body, printed as the PRINT tab has it
  (layer direction "print"), Draft mesh unless asked otherwise. Results are kept in this module and never put into the
  strength check's own cache, so comparing changes nothing for the rules or the SIMULATE tab.
- "Lightest that still holds": walls x infill is searched with the simulation alone (Balanced settings otherwise: the
  preset's shells and pattern), then the lightest candidates are sliced; the row with the fewest grams that meets the
  target wins (a goal row can win). Own values for walls or infill are not searched over.

`apply` of a row = {"goal", "set": [[scope, key, value]]}: the goal and the values to store as overrides. The values are
also listed in `print.slicing.fromCompare`: they count as the comparison's choice, not as the user's own, so a later
comparison starts without them (as long as they are unchanged).
"""
from __future__ import annotations

import copy
import threading
import time
import uuid
from collections import OrderedDict

from . import GOALS, SliceError, rules, settings as S, slicer

LABELS = {"current": "Current settings", "strong": "Strong", "balanced": "Balanced", "fast": "Fast", "least": "Least filament",
          "lightest": "Lightest that still holds"}
STRENGTH_KEYS = ("wall_loops", "sparse_infill_density", "sparse_infill_pattern")
INFILLS = (10, 15, 20, 30, 40, 60, 80, 100)     # percent: the ladder of the lightest search
MAX_WALLS = 6                                   # ... and no more walls than this
MAX_SEARCH = 16                                 # simulations of the search (beyond the rows' own)
MAX_LIGHT_SLICES = 3                            # candidates of the search that are sliced
# slicer infill pattern -> pattern of the strength check's infill model; anything else counts as the weakest ("lines")
SIM_PATTERNS = {"gyroid": "gyroid", "grid": "grid", "cubic": "cubic", "triangles": "triangles", "tri-hexagon": "triangles",
                "honeycomb": "honeycomb", "3dhoneycomb": "honeycomb", "crosshatch": "gyroid", "concentric": "concentric"}

_JOBS: "OrderedDict[str, _Job]" = OrderedDict()
_SIMS: "OrderedDict[str, dict]" = OrderedDict()   # strength job key -> summary (never the worker's cache)
_SIMS_MAX = 200
_LOCK = threading.Lock()


class _Cancelled(Exception):
    pass


def clear_cache():
    _SIMS.clear()


# ------------------------------------------------------------------ choices stored in the project

def own_values(project: dict) -> dict:
    """A copy of the project without the values an earlier "Use this" stored (the user's own values stay)."""
    q = copy.deepcopy(project)
    sl = (q.get("print") or {}).get("slicing")
    if not isinstance(sl, dict):
        return q
    ov = sl.get("overrides") if isinstance(sl.get("overrides"), dict) else {}
    for row in sl.pop("fromCompare", None) or []:
        if not (isinstance(row, (list, tuple)) and len(row) == 3):
            continue
        scope, key, value = row
        bodies = ov.get("bodies") or {}
        d = ov.get("plate") if scope == "plate" else bodies.get(scope)
        if isinstance(d, dict) and str(d.get(key)) == str(value):
            d.pop(key)
    return q


def _variant(base: dict, goal: str, put=()) -> dict:
    """`base` (own values only) with a goal and extra overrides, and no load cases (see the module text)."""
    q = copy.deepcopy(base)
    q.pop("simulations", None)
    sl = q.setdefault("print", {}).setdefault("slicing", {})
    sl["goal"] = goal
    for scope, key, value in put:
        ov = sl.setdefault("overrides", {})
        d = ov.setdefault("plate", {}) if scope == "plate" else ov.setdefault("bodies", {}).setdefault(scope, {})
        d[key] = value
    return q


def _values(r, ids) -> dict:
    """{walls, infill, pattern, layer} a slicer configuration gives the bodies `ids` (the weakest of them); the plate's
    values without ids."""
    def one(bid):
        own = {}
        if bid is not None:
            n = next((x for x in r.names if x["id"] == bid), None)
            own = S.body_values(r, bid, (n or {}).get("of", bid))

        def v(k):
            return own.get(k, r.plate.get(k, r.base.scalar(k)))
        num = lambda k: float(str(v(k)).strip().rstrip("%") or 0)  # noqa: E731
        return {"walls": int(num("wall_loops")), "infill": num("sparse_infill_density"), "pattern": str(v("sparse_infill_pattern")),
                "layer": num("layer_height")}
    got = [one(b) for b in (ids or [None])]
    return min(got, key=lambda x: (x["infill"], x["walls"]))


def _pins(free, now, ids, printed) -> list:
    """The walls / infill / pattern of the row (`free`) that must be stored because the settings Send computes with the
    load case (`now`) would differ: the floor of a passed strength check."""
    out = []
    scopes = ["plate"] + [b for b in printed if b in free.bodies or b in now.bodies]
    for scope in scopes:
        for key in STRENGTH_KEYS:
            def val(r):
                v = r.bodies.get(scope, {}).get(key) if scope != "plate" else None
                return str(v if v is not None else r.plate.get(key, r.base.scalar(key)))
            if val(free) != val(now):
                out.append([scope, key, val(free)])
    return out


# ------------------------------------------------------------------ the job

class _SimRec(dict):
    """Registry record handed to the solver worker: Cancel comes from the comparison."""

    def __init__(self, job):
        super().__init__()
        self.job = job

    def get(self, k, d=None):
        return self.job.cancel if k == "cancel" else super().get(k, d)


class _Job:
    def __init__(self, project, sim, level, limit):
        self.id = uuid.uuid4().hex[:12]
        self.project, self.sim_id, self.level, self.limit = copy.deepcopy(project), sim, level or "draft", limit
        self.cancel = False
        self.t0 = time.time()
        self.lock = threading.Lock()
        self.done_steps, self.total = 0, 10
        self.slices = {}          # 3MF content key -> (result | error text)
        self.rec = {"id": self.id, "status": "queued", "progress": 0.0, "message": "Waiting", "rows": [], "notes": [], "sims": [],
                    "sim": None, "simProblem": "", "target": None, "level": self.level, "lightestNote": "", "goal": None,
                    "stats": {"slices": 0, "sims": 0}}

    # -------------------------------------------------------- record
    def set(self, **kw):
        with self.lock:
            self.rec.update(kw)

    def put(self, row):
        shown = copy.deepcopy({k: v for k, v in row.items() if k != "_job"})     # the slicer job stays out of the record
        with self.lock:
            rows = self.rec["rows"]
            for i, x in enumerate(rows):
                if x["id"] == shown["id"]:
                    rows[i] = shown
                    return
            rows.append(shown)

    def note(self, text):
        with self.lock:
            if text not in self.rec["notes"]:
                self.rec["notes"].append(text)

    def status(self):
        with self.lock:
            out = copy.deepcopy(self.rec)
        out["elapsed"] = round((getattr(self, "t1", None) or time.time()) - self.t0, 2)
        return out

    def step(self, message):
        self.check()
        frac = self.done_steps / max(self.total, self.done_steps + 1)
        self.set(message=message, progress=round(max(self.rec["progress"], min(0.98, frac)), 3))
        self.done_steps += 1

    def check(self):
        if self.cancel:
            raise _Cancelled

    # -------------------------------------------------------- the work
    def run(self):
        try:
            self.check()
            self.set(status="running", message="Looking at the parts")
            self._run()
            self.check()
            self.set(status="done", progress=1.0, message="Done")
        except _Cancelled:
            self.set(status="cancelled", message="Cancelled")
        except (SliceError, ValueError) as exc:
            self.set(status="error", error=str(exc), message=str(exc))
        except Exception as exc:  # noqa: BLE001
            self.set(status="error", error=f"{exc.__class__.__name__}: {exc}", message=str(exc))
        finally:
            self.t1 = time.time()

    def _job_of(self, project):
        from .. import service
        self.check()
        with service.GEOM_LOCK:
            state = service.rebuild(project)[0]
            return service._slicing_job(project, state)

    def _run(self):
        from .. import service
        from . import facts
        own = own_values(self.project)
        now = self._job_of(self.project)           # what Send would use
        if not now["exe"]:
            raise SliceError("Bambu Studio was not found on this computer")
        r_now = now["resolved"]
        self.now_key = now["key"]
        printed = [n["id"] for n in r_now.names]
        with service.GEOM_LOCK:
            state = service.rebuild(self.project)[0]
            self.parts = facts.of(self.project, state)["parts"]
        self.set(goal=r_now.goal)
        ids = self._load_case()

        rows = []
        for goal in GOALS:
            job = self._job_of(_variant(own, goal))
            free = job["resolved"]
            # what Send would compute after choosing this goal (a passed strength check may raise it): pin if so
            put = []
            if self.project.get("simulations"):
                q = copy.deepcopy(own)
                q.setdefault("print", {}).setdefault("slicing", {})["goal"] = goal
                put = _pins(free, self._job_of(q)["resolved"], ids, printed)
                if put:
                    job = self._job_of(_variant(own, goal, put))
                    free = job["resolved"]
            rows.append(self._row(goal, goal, job, free, ids, {"goal": goal, "set": put}))
        same = next((x for x in rows if x["key"] == now["key"]), None)
        if same is not None:
            # the goal the project has wins over an identical one listed before it
            mine = next((x for x in rows if x["id"] == r_now.goal and x["key"] == now["key"]), same)
            mine["current"] = True
        else:
            cur = self._row("current", r_now.goal, now, r_now, ids, None)
            cur["current"] = True
            rows.insert(0, cur)
        first = {}
        for row in rows:
            row["sameAs"] = first.get(row["key"])
            first.setdefault(row["key"], row["id"])
            self.put(row)
        ov = ((own.get("print") or {}).get("slicing") or {}).get("overrides") or {}
        mine_ = [ov.get("plate") or {}, *(ov.get("bodies") or {}).values()]
        pinned = [k for k in STRENGTH_KEYS if any(k in d for d in mine_ if isinstance(d, dict))]
        if pinned:
            words = " and ".join({"wall_loops": "walls", "sparse_infill_density": "infill", "sparse_infill_pattern": "infill pattern"}[k]
                                 for k in pinned)
            self.note(f"Your own {words} are kept in every row. Reset them in the settings list to compare without.")
        self.total = 2 * len(rows) + (10 if ids else 0)

        for row in rows:
            row["state"] = "running"
            self.put(row)
            if ids:
                self.step(f"Checking the strength of {row['label']}")
                row["strength"] = self._strength(row["values"])
                self.put(row)
            self.step(f"Slicing {row['label']}")
            row["slice"] = self._slice(row["_job"])
            row["state"] = "done"
            self.put(row)
        if ids:
            self._lightest(own, rows, ids, printed)

    def _row(self, rid, goal, job, r, ids, apply):
        return {"id": rid, "label": LABELS[rid], "goal": goal, "key": job["key"], "values": _values(r, ids), "state": "waiting",
                "slice": None, "strength": None, "current": False, "sameAs": None, "apply": apply, "_job": job}

    # -------------------------------------------------------- strength
    def _load_case(self) -> list:
        """Chooses the load case; returns the ids of the checked bodies ([] = no strength column)."""
        from .. import service
        from ..sim import SimError
        sims = [s for s in self.project.get("simulations") or [] if isinstance(s, dict)]
        self.set(sims=[{"id": s.get("id"), "name": s.get("name") or s.get("id")} for s in sims])
        if not sims:
            self.set(simProblem="Add a load case in SIMULATE to compare strength.")
            return []
        chosen = [s for s in sims if self.sim_id in (s.get("id"), s.get("name"))] if self.sim_id else sims
        if not chosen:
            raise SliceError(f"Load case '{self.sim_id}' not found")
        problem = None
        for s in chosen:
            self.check()
            try:
                if s.get("study") == "snap" or any(x.get("kind") == "displacement" and not x.get("suppressed") for x in s.get("loads") or []):
                    raise SimError("it tests how far something bends, not what load the part holds")
                job = service.sim_job(self.project, s, self.level)
            except Exception as exc:  # noqa: BLE001 - any broken load case: shown, never fatal
                problem = problem or (s, str(exc))
                continue
            self.entry = s
            self.set(sim=s.get("id"), target=job["target"])
            names = {p["body"]: p["name"] for p in self.parts}
            ids = list(job["bodies"])
            if len(self.parts) > len(ids):
                self.note(f"Strength is checked for {' + '.join(names.get(b, b) for b in ids)} only.")
            if len(ids) > 1:
                self.note("The load case joins several bodies: the weakest walls and infill among them are used.")
            if not job["material"].get("layered"):
                self.note(f"Walls and infill do not change the strength of {job['material'].get('name')}.")
            self.material = str(job["material"].get("name"))
            self.note("Strength is an estimate: infill as a weaker solid inside the walls, top and bottom layers not modelled separately.")
            return ids
        s, why = problem
        self.set(sim=s.get("id"), simProblem=f"No strength: {s.get('name') or s.get('id')}: {why}")
        return []

    def _strength(self, values) -> dict:
        from .. import service
        from ..sim import worker
        self.check()
        try:
            entry = copy.deepcopy(self.entry)
            pr = dict(entry.get("print") or {})
            pr.pop("solid", None)
            pr.update(infill=values["infill"], walls=values["walls"], layerDir="print",
                      pattern=SIM_PATTERNS.get(values["pattern"], "lines"))
            entry["print"] = pr
            q = copy.deepcopy(self.project)
            q["simulations"] = [entry]
            job = service.sim_job(q, entry, self.level)
            sm = _SIMS.get(job["key"])
            if sm is None:
                hit = worker._CACHE.get(job["key"])          # read only: the same job gives the same answer
                if hit is None:
                    while not worker._RUN_LOCK.acquire(timeout=0.1):
                        self.check()
                    try:
                        self.check()
                        self.rec["stats"]["sims"] += 1
                        hit = worker._execute(_SimRec(self), job, worker.time_limit())
                    finally:
                        worker._RUN_LOCK.release()
                sm = hit["summary"]
                _SIMS[job["key"]] = sm
                while len(_SIMS) > _SIMS_MAX:
                    _SIMS.popitem(last=False)
            sf = sm["minSafety"]["value"]
            load = sm.get("maxLoad") or {}
            burst = sm.get("burst")
            text = f"{burst['bar']:.3g} bar" if burst else (load.get("text") or (load.get("pressure") or {}).get("text")
                                                          or (load.get("torque") or {}).get("text") or "")
            return {"sf": sf, "meets": sf is None or sf >= job["target"], "maxLoad": text, "kg": load.get("kg"),
                    "deflection": sm["maxDeflection"]["value"]}
        except _Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001 - one row without a strength value, the rest goes on
            self.check()
            return {"error": str(exc)}

    # -------------------------------------------------------- slicing
    def _slice(self, job) -> dict:
        self.check()
        hit = self.slices.get(job["key"])
        if hit is not None:
            return hit
        rec = slicer.start(job, self.limit)
        if not (rec.get("result") or {}).get("cached"):
            self.rec["stats"]["slices"] += 1
        while rec["status"] in ("queued", "running"):
            if self.cancel:
                slicer.cancel(rec["id"])
                while rec["status"] in ("queued", "running"):     # our slicer process is gone before we say "cancelled"
                    time.sleep(0.05)
                raise _Cancelled
            time.sleep(0.05)
        self.check()
        if rec["status"] != "done":
            out = {"error": rec.get("error") or rec.get("message") or "The test slice failed"}
        else:
            x = rec["result"]
            out = {"time_s": x["time_s"], "grams": x["grams"], "plates": len(x["plates"]), "support": x["support"],
                   "verified": x["verified"], "warnings": x["warnings"], "missing": len(x["missing"])}
        self.slices[job["key"]] = out
        return out

    # -------------------------------------------------------- the lightest that still holds
    def _lightest(self, own, rows, ids, printed):
        row = {"id": "lightest", "label": LABELS["lightest"], "goal": "balanced", "key": None, "values": None, "state": "running",
               "slice": None, "strength": None, "current": False, "sameAs": None, "apply": None}
        self.put(row)
        try:
            self._search(own, rows, ids, printed, row)
        except _Cancelled:
            raise
        except Exception as exc:  # noqa: BLE001
            row["slice"] = {"error": str(exc)}
            row["state"] = "done"
            self.put(row)

    def _search(self, own, rows, ids, printed, row):
        base_job = self._job_of(_variant(own, "balanced"))
        r = base_job["resolved"]
        base = _values(r, ids)
        scopes = ["plate"] if len(printed) == 1 else [b for b in ids if b in printed] or ["plate"]
        fixed = {k for k in STRENGTH_KEYS[:2] for s in ["plate", *ids] if (s, k) in r.user}
        parts = [p for p in self.parts if p["body"] in ids or p["id"] in ids]
        solid = sum(p["volume"] for p in parts)
        skin = sum(p["area"] for p in parts) * 1.1 * float(r.base.scalar("nozzle_diameter") or 0.4)

        def cost(w, i):     # solid-equivalent volume: only to rank the candidates before slicing
            wall = min(solid, skin * w)
            return wall + (solid - wall) * i / 100
        # walls a rule wants regardless of strength (inserts, printed threads) stay
        least_w = rules.T["insert_walls"] if any(p["insert"] or p["thread"] for p in parts) else rules.T["least_walls"]
        most_w = max([rules.T["strong_walls"], least_w, base["walls"]] + [x["values"]["walls"] for x in rows])
        walls = [base["walls"]] if "wall_loops" in fixed else list(range(least_w, min(most_w, max(MAX_WALLS, least_w)) + 1))
        infills = [base["infill"]] if "sparse_infill_density" in fixed else list(INFILLS)
        seen, used = {}, [0]

        def test(w, k):
            if (w, k) not in seen and infills[k] >= 100:          # solid: the walls make no difference
                seen.update({(w, k): v for (_w, j), v in list(seen.items()) if j == k})
            if (w, k) not in seen:
                if used[0] >= MAX_SEARCH:
                    return None
                used[0] += 1
                self.step(f"Looking for the lightest: {w} walls, {infills[k]:g} % infill")
                got = self._strength({"walls": w, "infill": infills[k], "pattern": base["pattern"]})
                if "error" in got:
                    raise SliceError(got["error"])
                seen[w, k] = got
            return seen[w, k]
        found = []          # (cost, walls, infill): the least infill that holds, per wall count
        top = test(walls[-1], len(infills) - 1)
        if top["meets"]:
            hi = len(infills) - 1
            for w in walls:
                t = test(w, hi)
                if t is None:
                    break
                if not t["meets"]:
                    continue
                lo, up = 0, hi
                while lo < up:
                    mid = (lo + up) // 2
                    t = test(w, mid)
                    if t is None:
                        break
                    lo, up = (lo, mid) if t["meets"] else (mid + 1, up)
                hi = up
                if not found or infills[up] < found[-1][2]:       # more walls only count when they save infill
                    found.append((cost(w, infills[up]), w, infills[up]))

        # goal rows that hold are candidates as they are
        best = None
        for x in rows:
            s, sl = x.get("strength") or {}, x.get("slice") or {}
            if s.get("meets") and "grams" in sl and x["apply"] is not None and (best is None or sl["grams"] < best[0]):
                best = (sl["grams"], x, None)
        for _c, w, i in sorted(found)[:MAX_LIGHT_SLICES]:
            put = [[s, k, v] for s in scopes for k, v in (("wall_loops", str(w)), ("sparse_infill_density", f"{i:g}%"))
                   if k not in fixed]
            job = self._job_of(_variant(own, "balanced", put))
            values = _values(job["resolved"], ids)
            strength = self._strength(values)            # of what the file really holds
            if not strength.get("meets"):
                continue
            self.step(f"Slicing {w} walls, {i:g} % infill")
            got = self._slice(job)
            if "grams" not in got:
                continue
            if best is None or got["grams"] < best[0] - 0.005:
                cand = dict(row, key=job["key"], values=values, slice=got, strength=strength,
                            apply={"goal": "balanced", "set": put})
                best = (got["grams"], None, cand)
        row["state"] = "done"
        if best is None:
            tried = [(x["strength"], x["values"]) for x in rows if "sf" in (x.get("strength") or {})]
            tried += [(s, {"walls": w, "infill": infills[k]}) for (w, k), s in seen.items()]
            target = self.rec["target"]
            holds = [s for s, _v in tried if s["meets"]]
            if holds:
                text = "Settings that hold were found, but none of them could be sliced."
            else:
                s, v = max(tried, key=lambda t: 1e9 if t[0]["sf"] is None else t[0]["sf"])
                text = (f"Nothing meets the safety target of {target:g}. The best found is a safety factor of {s['sf']:.2g} "
                        f"({v['walls']} walls, {v['infill']:g} % infill): make the part stronger or choose another material.")
            row["none"] = text
            self.set(lightestNote=text)
        elif best[1] is not None:
            x = best[1]
            row.update(key=x["key"], values=x["values"], slice=x["slice"], strength=x["strength"], apply=x["apply"],
                       goal=x["goal"], sameAs=x["id"], current=x["current"])
        else:
            row = best[2]
            row["state"] = "done"
            row["current"] = any(x["current"] and x["key"] == row["key"] for x in self.rec["rows"])
            twin = next((x for x in self.rec["rows"] if x["id"] != "lightest" and x.get("key") == row["key"]), None)
            row["sameAs"] = twin["id"] if twin else None
        if fixed and len(fixed) == 2:
            self.note("Walls and infill are your own values, so the lightest search cannot change them.")
        if row["key"] == self.now_key:          # what Send uses now is this row: no separate "Current settings"
            row["current"] = True
            if row["sameAs"] == "current":
                row["sameAs"] = None
            with self.lock:
                self.rec["rows"] = [x for x in self.rec["rows"] if x["id"] != "current"]
        self.put(row)


# ------------------------------------------------------------------ the registry

def start(project: dict, sim=None, level=None, limit=None, wait=False) -> dict:
    """Start a comparison (an earlier one still running is stopped); returns its status record."""
    with _LOCK:
        for j in _JOBS.values():
            _stop(j)
        job = _Job(project, sim, level, limit)
        _JOBS[job.id] = job
        while len(_JOBS) > 10:
            _JOBS.popitem(last=False)
    if wait:
        job.run()
    else:
        threading.Thread(target=job.run, daemon=True).start()
    return job.status()


def _get(jid) -> _Job:
    job = _JOBS.get(jid)
    if job is None:
        raise SliceError(f"Unknown comparison '{jid}'")
    return job


def _stop(job):
    if job.rec["status"] in ("queued", "running"):
        job.cancel = True


def status(jid) -> dict:
    return _get(jid).status()


def cancel(jid) -> dict:
    job = _get(jid)
    _stop(job)
    return {"id": jid, "status": job.rec["status"]}
