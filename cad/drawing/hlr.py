"""View projection for drawings: exact hidden-line removal with a time limit, mesh-based fallback, cache, edge names.

compute_view(project, state, values, statuses, drawing, sheet, view) -> view result (sheet mm), see `to_sheet`.

The exact projection (hlr_core.project_exact) runs in a worker process (`python -m cad.drawing.hlr_core`) that is
killed when it takes longer than the time limit (env FORGE_HLR_LIMIT, seconds, default 6); the view is then projected
with the mesh-based algorithm in a fresh worker and marked `approx`. FORGE_HLR_WORKER=0 runs the exact projection in
this process instead (no time limit). The caller holds service.GEOM_LOCK only while the shapes are written out
(`prepare`); the projection itself runs without it, so the 3D workspace is never blocked by a slow view.

Results are cached per (body shape keys, placements, view frame): moving a view, changing its scale or editing the
title block never projects again. Lines keep the names of the model edges they came from: `ft` = the primary face
names on both sides of the edge, an outline (silhouette of a curved face) the face name `tag`.
"""
from __future__ import annotations

import math
import os
import queue
import subprocess
import sys
import threading
import time
from collections import OrderedDict
from pathlib import Path

import numpy as np

from . import hlr_core
from . import model as dm

ROOT = Path(__file__).resolve().parent.parent.parent
_CACHE: "OrderedDict[tuple, dict]" = OrderedDict()
_BREP: "OrderedDict[tuple, bytes]" = OrderedDict()
_CACHE_MAX = 300
STATS = {"hits": 0, "misses": 0, "fallbacks": 0}


def time_limit():
    try:
        return float(os.environ.get("FORGE_HLR_LIMIT", "6"))
    except ValueError:
        return 6.0


# --------------------------------------------------------------------------- worker process
class _Worker:
    """One `python -m cad.drawing.hlr_core` process; requests are pickles with a 4-byte length prefix."""

    def __init__(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        flags = 0x08000000 if sys.platform == "win32" else 0   # CREATE_NO_WINDOW
        self.proc = subprocess.Popen([sys.executable, "-m", "cad.drawing.hlr_core"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=str(ROOT), env=env,
                                     creationflags=flags)
        self.q: "queue.Queue" = queue.Queue()
        self.reader = threading.Thread(target=self._read, daemon=True)
        self.reader.start()
        self.ready = False

    def _read(self):
        try:
            while True:
                m = hlr_core._read_msg(self.proc.stdout)
                if m is None:
                    break
                self.q.put(m)
        except Exception:  # noqa: BLE001
            pass
        self.q.put(None)

    def wait_ready(self, timeout):
        if self.ready:
            return True
        try:
            m = self.q.get(timeout=timeout)
        except queue.Empty:
            return False
        self.ready = bool(m and m.get("ready"))
        return self.ready

    def call(self, msg, timeout):
        """Reply dict, or None on timeout / a dead worker."""
        try:
            hlr_core._write_msg(self.proc.stdin, msg)
        except Exception:  # noqa: BLE001
            return None
        try:
            return self.q.get(timeout=timeout)
        except queue.Empty:
            return None

    def kill(self):
        try:
            if sys.platform == "win32":   # the venv launcher starts the real interpreter as a child: kill the tree
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True,
                               creationflags=0x08000000, timeout=10)
            self.proc.kill()
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass

    def alive(self):
        return self.proc.poll() is None


_WORKER = None
_WLOCK = threading.Lock()


def _worker():
    global _WORKER
    if _WORKER is not None and not _WORKER.alive():
        _WORKER = None
    if _WORKER is None:
        _WORKER = _Worker()
        if not _WORKER.wait_ready(60):
            _WORKER.kill()
            _WORKER = None
            raise RuntimeError("HLR worker did not start")
    return _WORKER


def _drop_worker():
    global _WORKER
    if _WORKER is not None:
        _WORKER.kill()
    _WORKER = None


def shutdown():
    with _WLOCK:
        _drop_worker()


def warm_up():
    """Start the projection worker ahead of the first drawing view (the server calls this in a background thread
    at start-up; ~1 s saved on the first view). No-op when views run in process."""
    if os.environ.get("FORGE_HLR_WORKER", "1") == "0":
        return
    with _WLOCK:
        try:
            _worker()
        except Exception:  # noqa: BLE001
            pass


def _project(breps, basis, limit, clip=None, tags=None, extra=None):
    """(segments, approx, error). Exact within `limit` seconds, else mesh-based. With `clip` (a section line) the shapes
    are cut first and `extra` (a dict) receives the pieces and the cut faces' outlines (hlr_core.section_shapes)."""
    def msg(mode=None):
        m = {"breps": breps, "basis": basis}
        if mode:
            m["mode"] = mode
        if clip is not None:
            m["clip"], m["tags"] = clip, tags
        return m

    def keep(r):
        if extra is not None:
            extra.update({k: r[k] for k in ("pieces", "hatch") if k in r})

    if os.environ.get("FORGE_HLR_WORKER", "1") == "0":
        if clip is not None:
            r = hlr_core.run_msg(msg())
            if not r.get("ok"):
                return [], False, r.get("error")
            keep(r)
            return r["segs"], False, None
        shapes = [hlr_core.read_brep(b) for b in breps]
        return hlr_core.project_exact(shapes, basis), False, None
    with _WLOCK:
        try:
            w = _worker()
        except Exception:  # noqa: BLE001  (no worker: exact in this process)
            r = hlr_core.run_msg(msg())
            if not r.get("ok"):
                return [], False, r.get("error")
            keep(r)
            return r["segs"], False, None
        r = w.call(msg(), limit) if limit > 0 else None   # limit 0: mesh-based only
        if r is not None and r.get("ok"):
            keep(r)
            return r["segs"], False, None
        if r is not None and r.get("final"):
            return [], False, r.get("error")
        err = r.get("error") if r else None
        if limit > 0:
            _drop_worker()   # timed out (or failed): stop it, the fallback gets a fresh one
        STATS["fallbacks"] += 1
        try:
            w = _worker()
            r = w.call(msg("poly"), max(limit, 10.0) * 3)
        except Exception as exc:  # noqa: BLE001
            r = {"ok": False, "error": str(exc)}
        if r is not None and r.get("ok"):
            keep(r)
            return r["segs"], True, err
        _drop_worker()
        return [], True, (r or {}).get("error") or "The view took too long to compute"


# --------------------------------------------------------------------------- preparing the shapes (GEOM_LOCK held)
def _mkey(M):
    return tuple(round(float(x), 6) for x in np.asarray(M, float).ravel())


def _occurrences_for(project, state, values, source):
    from .. import occurrences as occ_mod
    occs = occ_mod.occurrences(project, state, values)
    bodies = source.get("bodies")
    comps = source.get("components")
    if bodies:
        occs = [o for o in occs if o["id"] in bodies or o["body"] in bodies or o["name"] in bodies]
    if comps:
        occs = [o for o in occs if o["cid"] in comps]
    if source.get("hideComponents"):   # 6C: "" = the root component
        occs = [o for o in occs if o["cid"] not in source["hideComponents"]]
    if source.get("unplaced"):   # 6C: every part in its own component frame (drawing of one component)
        occs = [dict(o, M=np.eye(4)) for o in occs]
    return occs


_BOX: "OrderedDict[tuple, tuple]" = OrderedDict()


def _occ_box(o, key=None):
    """Bounding box of a placed occurrence, memoised per (body shape key, placement) when `key` is given."""
    from .. import occurrences as occ_mod
    k = (key, _mkey(o["M"])) if key is not None else None
    if k is not None and k in _BOX:
        _BOX.move_to_end(k)
        return _BOX[k]
    bb = occ_mod.placed(o).BoundingBox()
    if k is not None:
        _BOX[k] = bb
        while len(_BOX) > 400:
            _BOX.popitem(last=False)
    return bb


def _bbox(occs, keys=None):
    lo, hi = [math.inf] * 3, [-math.inf] * 3
    for o in occs:
        bb = _occ_box(o, (keys or {}).get(o["id"]))
        for i, (a, b) in enumerate(((bb.xmin, bb.xmax), (bb.ymin, bb.ymax), (bb.zmin, bb.zmax))):
            lo[i] = min(lo[i], a)
            hi[i] = max(hi[i], b)
    if not occs or lo[0] == math.inf:
        return None
    return (tuple(lo), tuple(hi))


def source_bbox(project, state, values, source):
    return _bbox(_occurrences_for(project, state, values, source or {}), {b["id"]: b["key"] for b in state.bodies if b.get("key") is not None})


def prepare(project, state, values, statuses, drawing, sheet, view):
    """Everything the projection needs, gathered while the caller holds GEOM_LOCK. Returns a job dict."""
    if view.get("kind") in ("section", "detail"):
        from . import section as dsec
        return dsec.prepare(project, state, values, statuses, drawing, sheet, view)
    from ..core import naming
    from .. import occurrences as occ_mod
    views = dm.views_by_id(sheet)
    projection = drawing.get("projection") or "first"
    basis = dm.basis_of(view, views, projection)
    root = dm.root_of(view, views)
    occs = _occurrences_for(project, state, values, dm.source_of(view, views))
    # reference point: centre of the root view's source box (shared by a view and its projected views)
    bkeys = {b["id"]: b["key"] for b in state.bodies if b.get("key") is not None}
    rbox = _bbox(_occurrences_for(project, state, values, root.get("source") or {}), bkeys)
    centre = tuple((a + b) / 2 for a, b in zip(*rbox)) if rbox else (0.0, 0.0, 0.0)
    keys, breps, tags, ids = [], [], [], []
    bmap = {b["id"]: b for b in state.bodies}
    for o in occs:
        b = bmap.get(o["id"])
        k = (b["key"] if b else o["id"], _mkey(o["M"]))
        keys.append(k)
        ids.append(o["id"])
        tags.append(naming.primary_tags(b) if b else None)
    vkey = (tuple(keys), tuple(tuple(round(x, 9) for x in a) for a in basis))
    job = {"key": vkey, "basis": basis, "ids": ids, "tags": tags, "centre": centre, "breps": None,
           "threads": _thread_lines(project, state, values, statuses, occs, basis)}
    if vkey not in _CACHE:
        out = []
        for o, k in zip(occs, keys):
            if k in _BREP:
                _BREP.move_to_end(k)
            else:
                _BREP[k] = hlr_core.write_brep(occ_mod.placed(o).wrapped)
                while len(_BREP) > 200:
                    _BREP.popitem(last=False)
            out.append(_BREP[k])
        job["breps"] = out
    return job


# --------------------------------------------------------------------------- cosmetic threads
def _thread_lines(project, state, values, statuses, occs, basis):
    """Thin lines of cosmetic threads (ISO 6410): the other diameter of the thread (internal: major, external: minor)
    as a 3/4 circle seen end-on or two lines seen from the side. Model-plane coordinates."""
    from ..core import assembly
    right, up, eye = basis
    ids = {o["id"]: o for o in occs}
    out = []
    for st in statuses or []:
        if st.get("status") not in ("ok", "warning") or not isinstance(st.get("cosmetic"), list):
            continue
        for t in st["cosmetic"]:
            bid = t.get("body")
            o = ids.get(bid) if bid else (occs[0] if len(occs) == 1 else None)
            if o is None:
                continue
            M = np.asarray(o["M"], float)
            org = (M @ np.array(list(t["origin"]) + [1.0]))[:3]
            d = M[:3, :3] @ np.asarray(t["dir"], float)
            d = d / (np.linalg.norm(d) or 1.0)
            r = float(t["rMajor"] if t.get("internal") else t["rMinor"])
            L = float(t.get("length") or 0)
            P = lambda p: [float(np.dot(p, right)), float(np.dot(p, up))]   # noqa: E731
            c = abs(float(np.dot(d, eye)))
            tag = {"feature": st.get("id"), "designation": t.get("designation")}
            if c > 0.999:
                cc = P(org)
                a0 = 0.0
                n = 36
                pts = [[cc[0] + r * math.cos(math.radians(a0 + 270 * i / n)), cc[1] + r * math.sin(math.radians(a0 + 270 * i / n))] for i in range(n + 1)]
                out.append({"p": pts, "g": {"t": "arc", "c": cc, "r": r, "a0": a0, "a1": a0 + 270.0}, "b": o["id"], **tag})
            elif c < 0.001:
                side = np.cross(d, np.asarray(eye, float))
                side = side / (np.linalg.norm(side) or 1.0)
                for sgn in (1, -1):
                    a = org + sgn * r * side
                    b = a + d * L
                    out.append({"p": [P(a), P(b)], "g": {"t": "line"}, "b": o["id"], **tag})
    return out


# --------------------------------------------------------------------------- projection + names (no lock)
def _seg_len(p):
    return sum(math.hypot(p[i + 1][0] - p[i][0], p[i + 1][1] - p[i][1]) for i in range(len(p) - 1))


def _drop_covered(hidden, visible, tol=1e-4):
    """Hidden pieces lying on a visible line / arc are not drawn (the visible line wins)."""
    lines = [v for v in visible if v["g"] and v["g"]["t"] == "line"]
    arcs = {}
    for v in visible:
        g = v["g"]
        if g and g["t"] in ("arc", "circle"):
            arcs.setdefault((round(g["c"][0], 4), round(g["c"][1], 4), round(g["r"], 4)), []).append(g)
    out = []
    for h in hidden:
        g = h["g"]
        if g and g["t"] in ("arc", "circle"):
            key = (round(g["c"][0], 4), round(g["c"][1], 4), round(g["r"], 4))
            cand = arcs.get(key, [])
            if any(c["t"] == "circle" for c in cand) or any(c["t"] == "arc" and g["t"] == "arc" and abs(c["a0"] - g["a0"]) < 1e-3 and abs(c["a1"] - g["a1"]) < 1e-3 for c in cand):
                continue
            out.append(h)
            continue
        if not g or g["t"] != "line":
            out.append(h)
            continue
        a, b = h["p"][0], h["p"][-1]
        L = math.hypot(b[0] - a[0], b[1] - a[1])
        if L < 1e-9:
            continue
        d = ((b[0] - a[0]) / L, (b[1] - a[1]) / L)
        cover = []
        for v in lines:
            p, q = v["p"][0], v["p"][-1]
            # both ends of v on the infinite line through a, b
            if abs((p[0] - a[0]) * d[1] - (p[1] - a[1]) * d[0]) > tol or abs((q[0] - a[0]) * d[1] - (q[1] - a[1]) * d[0]) > tol:
                continue
            t0 = (p[0] - a[0]) * d[0] + (p[1] - a[1]) * d[1]
            t1 = (q[0] - a[0]) * d[0] + (q[1] - a[1]) * d[1]
            lo, hi = min(t0, t1), max(t0, t1)
            if hi > tol and lo < L - tol:
                cover.append((max(lo, 0.0), min(hi, L)))
        if not cover:
            out.append(h)
            continue
        cover.sort()
        t = 0.0
        for lo, hi in cover + [(L, L)]:
            if lo - t > tol * 10:
                out.append({**h, "p": [[a[0] + d[0] * t, a[1] + d[1] * t], [a[0] + d[0] * lo, a[1] + d[1] * lo]]})
            t = max(t, hi)
    return out


def run(job, limit=None):
    """Project a prepared job (cached). Model-plane result:
    {visible, hidden, tangent: [line], approx, ms, error?}; line = {p, g, b (body id), ft?, tag?, kind}."""
    if job.get("kind") in ("section", "detail"):
        from . import section as dsec
        return dsec.run(job, limit)
    key = job["key"]
    if key in _CACHE:
        _CACHE.move_to_end(key)
        STATS["hits"] += 1
        return {**_CACHE[key], "cached": True}
    STATS["misses"] += 1
    t0 = time.perf_counter()
    segs, approx, err = _project(job["breps"], job["basis"], time_limit() if limit is None else limit)
    sets = sets_from(segs, lambda si: job["ids"][si] if si < len(job["ids"]) else None,
                     lambda si: job["tags"][si] if si < len(job["tags"]) else None)
    res = {**sets, "approx": approx, "ms": round((time.perf_counter() - t0) * 1000, 1)}
    if err:
        res["error"] = err
    if segs or not err:
        _CACHE[key] = res
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    return {**res, "cached": False}


def sets_from(segs, id_of, tags_of):
    """Worker segments -> {visible, hidden, tangent} line dicts {p, g, b (body id), kind, ft? | tag?}.
    id_of(s) / tags_of(s): body id and face names of the worker's shape number s (None = skip / unnamed)."""
    sets = {"visible": [], "hidden": [], "tangent": []}
    for sg in segs:
        si = sg["s"]
        bid = id_of(si)
        if bid is None:
            continue
        tags = tags_of(si)
        ln = {"p": [[round(x, 6), round(y, 6)] for x, y in sg["p"]], "g": _round_g(sg["g"]), "b": bid, "kind": sg["k"]}
        f = sg["f"]
        if tags is not None:
            if sg["k"] == "outline":
                if f and f[0] < len(tags) and tags[f[0]]:
                    ln["tag"] = tags[f[0]]
            elif len(f) >= 2 and all(i < len(tags) and tags[i] for i in f[:2]):
                ln["ft"] = [tags[f[0]], tags[f[1]]]
            elif len(f) == 1 and f[0] < len(tags) and tags[f[0]]:
                ln["ft"] = [tags[f[0]]]
        if sg["k"] == "tangent":
            if sg["vis"]:
                sets["tangent"].append(ln)
        else:
            sets["visible" if sg["vis"] else "hidden"].append(ln)
    sets["hidden"] = _drop_covered(sets["hidden"], sets["visible"])
    return sets


def _round_g(g):
    if not g:
        return None
    out = dict(g)
    if "c" in out:
        out["c"] = [round(out["c"][0], 6), round(out["c"][1], 6)]
    for k in ("r", "a0", "a1"):
        if k in out:
            out[k] = round(out[k], 6)
    return out


# --------------------------------------------------------------------------- sheet coordinates
def _xf_line(ln, at, s, c2):
    def X(p):
        return [round(at[0] + s * (p[0] - c2[0]), 5), round(at[1] + s * (p[1] - c2[1]), 5)]
    out = {**ln, "p": [X(p) for p in ln["p"]]}
    g = ln.get("g")
    if g:
        g = dict(g)
        if "c" in g:
            g["c"] = X(g["c"])
        if "r" in g:
            g["r"] = round(g["r"] * s, 6)
        out["g"] = g
    return out


def to_sheet(res, job, view, views, style):
    """Model-plane result -> sheet mm: {visible, hidden, tangent, thread, bbox, at, scale, approx, ms, cached}.
    Hidden / tangent / thread sets are empty when the view's style switches them off."""
    if job.get("kind") in ("section", "detail"):
        from . import section as dsec
        return dsec.to_sheet(res, job, view, views, style)
    return transform(res, job, dm.scale_of(view, views), dm.at_of(view, views), style)


def transform(res, job, s, at, style):
    """Model-plane result -> sheet mm at scale `s`, the job's reference point landing on `at` (see to_sheet)."""
    r, u, _e = job["basis"]
    c = job["centre"]
    c2 = (sum(a * b for a, b in zip(c, r)), sum(a * b for a, b in zip(c, u)))
    out = {"at": at, "scale": s, "scaleText": dm.fmt_scale(s), "approx": res.get("approx", False),
           "ms": res.get("ms"), "cached": res.get("cached", False), "c2": [round(c2[0], 6), round(c2[1], 6)]}
    if res.get("error"):
        out["error"] = res["error"]
    out["visible"] = [_xf_line(x, at, s, c2) for x in res["visible"]]
    out["hidden"] = [_xf_line(x, at, s, c2) for x in res["hidden"]] if style.get("hidden", True) else []
    out["tangent"] = [_xf_line(x, at, s, c2) for x in res["tangent"]] if style.get("tangent", False) else []
    out["thread"] = [_xf_line(x, at, s, c2) for x in job["threads"]] if style.get("threads", "cosmetic") not in (False, "none", "off") else []
    xs, ys = [], []
    for k in ("visible", "hidden", "tangent", "thread"):
        for ln in out[k]:
            for p in ln["p"]:
                xs.append(p[0])
                ys.append(p[1])
    out["bbox"] = [min(xs), min(ys), max(xs), max(ys)] if xs else [at[0] - 5, at[1] - 5, at[0] + 5, at[1] + 5]
    return out
