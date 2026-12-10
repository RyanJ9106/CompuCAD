"""Motion checks (Stage 5B): collision stop for driving joints along a path.

`collide(project, spec)` walks the joints from the pose `from` to the pose `to` (both {joint id: {key: value}}), in `steps`
equal steps, and finds the first pose where two components that move relative to each other overlap (volume above
analysis.OVERLAP_MIN). Between the last free step and the first colliding one it bisects on the path parameter until the
largest value change is below `tolerance` (degrees / mm), so the stop pose is within that of the real contact.

Cost per pose: the joint solve (origins are resolved once per call, joints._prep) plus one overlap test for every pair of
components whose RELATIVE placement differs from the start pose. Each pair test is bounding-box filtered first and cached on
(shape keys, rounded relative matrix) (analysis.pair_overlap), so poses already visited cost nothing. Pairs that already
overlap at the start pose are ignored (a part that starts inside another is not "hit").
"""
from __future__ import annotations

import time

import numpy as np

from ..core import analysis, assembly
from . import joints


def _lerp(a, b, t):
    return a + (b - a) * t


def _pose(frm, to, t):
    out = {}
    for jid in set(frm) | set(to):
        f, g = frm.get(jid) or {}, to.get(jid) or {}
        out[jid] = {k: _lerp(float(f.get(k, g.get(k, 0.0))), float(g.get(k, f.get(k, 0.0))), t) for k in set(f) | set(g)}
    return out


def collide(project, state, values, spec) -> dict:
    t0 = time.perf_counter()
    frm, to = spec.get("from") or {}, spec.get("to") or {}
    steps = max(1, min(int(spec.get("steps") or 24), 400))
    tol = max(float(spec.get("tolerance") or 0.25), 1e-4)
    comps = assembly.components_of(project)
    names = {c: (d.get("name") or c) for c, d in comps.items()}
    names[assembly.ROOT] = "Root"
    stats0 = dict(analysis.PAIR_STATS)
    cache = {}

    def solved(t):
        k = round(t, 9)
        if k not in cache:
            ov = _pose(frm, to, t)
            mats, rep = joints.solve(project, values, state, ov)
            cache[k] = (ov, {c: np.asarray(m, float) for c, m in mats.items()}, rep)
        return cache[k]

    base_mats = solved(0.0)[1]
    allc = [assembly.ROOT] + list(comps)
    eye = np.eye(4)
    mat = lambda mats, c: mats.get(c, eye)   # noqa: E731

    base_hits = {}

    def moving_pairs(mats):
        """pairs of components whose relative placement differs from the start pose"""
        out = set()
        for i, ca in enumerate(allc):
            for cb in allc[i + 1:]:
                ra = assembly.invert(mat(mats, ca)) @ mat(mats, cb)
                r0 = assembly.invert(mat(base_mats, ca)) @ mat(base_mats, cb)
                if not np.allclose(ra, r0, atol=1e-7):
                    out.add((ca, cb))
        return out

    def hits_at(t):
        ov, mats, _rep = solved(t)
        pairs = moving_pairs(mats)
        if not pairs:
            return []
        involved = {c for p in pairs for c in p}
        res = analysis.component_pairs(project, state, mats, only=involved)
        out = []
        for r in res:
            key = (r["a"], r["b"])
            if key not in pairs and (key[1], key[0]) not in pairs:
                continue
            if r["volume"] < 0:
                continue
            bk = (r["bodyA"], r["bodyB"])
            if bk not in base_hits:
                base_hits[bk] = base_overlap(r)
            if base_hits[bk]:
                continue   # already overlapping at the start pose: not a new contact
            out.append(r)
        return out

    def base_overlap(r):
        bodies = {b["id"]: b for b in state.bodies}
        a, b = bodies[r["bodyA"]], bodies[r["bodyB"]]
        bm = assembly.body_components(project, state)
        ca, cb = bm.get(a["id"], assembly.ROOT), bm.get(b["id"], assembly.ROOT)
        res = analysis.pair_overlap(a, b, assembly.invert(mat(base_mats, ca)) @ mat(base_mats, cb))
        return res["volume"] != 0

    span = max([abs(float(g.get(k, 0)) - float((frm.get(j) or {}).get(k, g.get(k, 0))))
                for j, g in to.items() for k in g] or [0.0])
    hit_idx, last_free = None, 0.0
    for i in range(1, steps + 1):
        t = i / steps
        h = hits_at(t)
        if h:
            hit_idx, hit = i, h
            break
        last_free = t
    out = {"hit": hit_idx is not None, "steps": steps, "span": span}
    if hit_idx is not None:
        lo, hi = last_free, hit_idx / steps
        hit_pairs = hit
        n = 0
        while (hi - lo) * span > tol and n < 24:
            mid = (lo + hi) / 2
            h = hits_at(mid)
            if h:
                hi, hit_pairs = mid, h
            else:
                lo = mid
            n += 1
        out.update(t=lo, tHit=hi, bisections=n)
        bm = assembly.body_components(project, state)
        out["pairs"] = [{"a": r["a"], "b": r["b"], "aName": names.get(r["a"]), "bName": names.get(r["b"]), "bodyA": r["bodyA"],
                         "bodyB": r["bodyB"], "volume": r["volume"], "center": r["center"]} for r in hit_pairs]
        out["poses"] = _pose(frm, to, lo)
    else:
        out.update(t=1.0, pairs=[], poses=_pose(frm, to, 1.0))
    # joints the pose changes through motion links: report the solved values at the stop pose
    rep = solved(out["t"])[2]
    out["values"] = {r["id"]: r.get("values") for r in rep["joints"] if r.get("values")}
    st = analysis.PAIR_STATS
    out["stats"] = {"poses": len(cache), "intersections": st["intersections"] - stats0["intersections"],
                    "cacheHits": st["hits"] - stats0["hits"], "bboxSkips": st["bbox_skips"] - stats0["bbox_skips"],
                    "ms": round((time.perf_counter() - t0) * 1000, 1)}
    return out
