"""Body statistics, materials and interference analysis."""
from __future__ import annotations

from collections import OrderedDict

import cadquery as cq
import numpy as np

from .ops import _bbox_overlap_exact, _is_valid, _solid_volume, shape_bbox
from .state import _solids

MATERIALS = {"PLA": 1.24, "PETG": 1.27, "ABS": 1.04, "ASA": 1.07, "TPU": 1.21, "Nylon": 1.14,
             "PC": 1.20, "Resin": 1.15, "Aluminium": 2.70, "Steel": 7.85}


def body_stats(shape, density=1.24):
    bb = shape_bbox(shape)   # memoised
    vol = _solid_volume(shape)   # memoised (the checked booleans measured it already)
    try:
        area = shape.Area()
    except Exception:  # noqa: BLE001
        area = 0
    return {
        "volume": vol, "area": area, "mass": vol / 1000.0 * density,
        "bbox": [bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax],
        "size": [bb.xlen, bb.ylen, bb.zlen],
        "solids": len(_solids(shape)),
        "valid": _is_valid(shape),   # memoised BRepCheck (the validity gate checked it already)
        "com": _com(shape),
    }


def _com(shape):
    try:
        c = cq.Shape.centerOfMass(shape)
        return [c.x, c.y, c.z]
    except Exception:  # noqa: BLE001
        return None


def interference(state, placed=None):
    """Pairwise overlapping volume between bodies. `placed` = [(body, shape)] with component placements applied
    (Stage 5.0, service.placed_bodies); default: the bodies as modelled."""
    out = []
    bs = [b for b, _s in placed] if placed is not None else state.bodies
    shp = [s for _b, s in placed] if placed is not None else [b["shape"] for b in bs]
    for i in range(len(bs)):
        for j in range(i + 1, len(bs)):
            a, b = bs[i], bs[j]
            if not _bbox_overlap_exact(shp[i], shp[j]):
                continue
            try:
                inter = shp[i].intersect(shp[j])
                v = inter.Volume() if _solids(inter) else 0.0
            except Exception:  # noqa: BLE001
                v = -1
            if v > 1e-6 or v < 0:
                bb = inter.BoundingBox() if v > 0 else None
                out.append({"a": a["id"], "b": b["id"], "volume": v,
                            "center": [bb.center.x, bb.center.y, bb.center.z] if bb else None})
    return out


# --------------------------------------------------------------------------- pair overlap (Stage 5B)
# Overlap of two bodies in two placed components. The result only depends on the two shapes and the transform of B
# relative to A, so it is cached on (shape keys, rounded relative matrix): driving a joint through poses, or running the
# interference command again, repeats no OCCT work for pairs that did not move relative to each other.
_PAIR_CACHE: "OrderedDict[tuple, tuple]" = OrderedDict()
_PAIR_CACHE_MAX = 4000
_BB_CACHE: "OrderedDict[object, tuple]" = OrderedDict()
PAIR_STATS = {"hits": 0, "bbox_skips": 0, "intersections": 0}
OVERLAP_MIN = 1e-3   # mm^3: less is a touch / numeric sliver, not an interference


def body_key(b):
    return b.get("key") or id(b["shape"])


def _local_bbox(b):
    k = body_key(b)
    hit = _BB_CACHE.get(k)
    if hit is not None and hit[0] is b["shape"]:
        return hit[1]
    bb = shape_bbox(b["shape"])
    v = np.array([bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax], float)
    _BB_CACHE[k] = (b["shape"], v)
    while len(_BB_CACHE) > 2000:
        _BB_CACHE.popitem(last=False)
    return v


def _moved_aabb(box, M):
    """Axis-aligned box of a box (xmin ymin zmin xmax ymax zmax) transformed by the 4x4 M."""
    c = np.array([[x, y, z, 1.0] for x in (box[0], box[3]) for y in (box[1], box[4]) for z in (box[2], box[5])])
    p = (c @ np.asarray(M, float).T)[:, :3]
    return np.concatenate([p.min(axis=0), p.max(axis=0)])


def pair_overlap(a, b, rel, want_shape=False):
    """Overlap of body `a` (its own frame) with body `b` moved by `rel` (4x4, b's frame -> a's frame).
    -> {"volume", "center" (in a's frame)} (+ "shape" when want_shape and they overlap); volume 0 = no overlap, -1 = failed."""
    from . import assembly
    rel = np.asarray(rel, float)
    key = (body_key(a), body_key(b), tuple((np.round(rel, 6) + 0.0).ravel()))
    hit = _PAIR_CACHE.get(key)
    if hit is not None and not (want_shape and hit[0]["volume"] > 0):
        PAIR_STATS["hits"] += 1
        _PAIR_CACHE.move_to_end(key)
        return hit[0]
    A = _local_bbox(a)
    B = _moved_aabb(_local_bbox(b), rel)
    t = 1e-3
    if (A[3] < B[0] - t or B[3] < A[0] - t or A[4] < B[1] - t or B[4] < A[1] - t or A[5] < B[2] - t or B[5] < A[2] - t):
        PAIR_STATS["bbox_skips"] += 1
        return {"volume": 0.0, "center": None}
    PAIR_STATS["intersections"] += 1
    sb = assembly.placed_shape(b["shape"], rel)
    out = {"volume": 0.0, "center": None}
    shape = None
    try:
        inter = a["shape"].intersect(sb)
        v = inter.Volume() if _solids(inter) else 0.0
        if v > OVERLAP_MIN:
            bb = inter.BoundingBox()
            out = {"volume": v, "center": [bb.center.x, bb.center.y, bb.center.z]}
            shape = inter
    except Exception:  # noqa: BLE001
        out = {"volume": -1.0, "center": None}
    _PAIR_CACHE[key] = (out,)
    while len(_PAIR_CACHE) > _PAIR_CACHE_MAX:
        _PAIR_CACHE.popitem(last=False)
    if want_shape:
        return dict(out, shape=shape)
    return out


def component_pairs(project, state, mats, only=None, skip=None):
    """Overlapping body pairs that belong to DIFFERENT components of a placed assembly (the root counts as one).
    `mats` {cid: 4x4} (assembly.placements), `only` = set of component ids at least one of which must be in a pair (None =
    all pairs), `skip` = set of (cidA, cidB) pairs to leave out. -> [{a, b (component ids), bodyA, bodyB, volume,
    center (assembly coordinates)}], sorted by component pair."""
    from . import assembly
    comps = assembly.components_of(project)
    bmap = assembly.body_components(project, state)
    hidden = {c for c, d in comps.items() if d.get("visible", True) is False}
    meta = project.get("bodies") or {}
    items = [(b, bmap.get(b["id"], assembly.ROOT)) for b in state.bodies
             if bmap.get(b["id"], assembly.ROOT) not in hidden and (meta.get(b["id"]) or {}).get("visible", True) is not False]
    eye = np.eye(4)
    mat = lambda c: np.asarray(mats.get(c), float) if mats.get(c) is not None else eye   # noqa: E731
    out = []
    for i in range(len(items)):
        for j in range(i + 1, len(items)):
            (a, ca), (b, cb) = items[i], items[j]
            if ca == cb or (only is not None and ca not in only and cb not in only):
                continue
            if skip and ((ca, cb) in skip or (cb, ca) in skip):
                continue
            Ma, Mb = mat(ca), mat(cb)
            res = pair_overlap(a, b, assembly.invert(Ma) @ Mb)
            if res["volume"] > 0 or res["volume"] < 0:
                c = res["center"]
                if c is not None:
                    c = (Ma @ np.array([c[0], c[1], c[2], 1.0]))[:3].tolist()
                out.append({"a": ca, "b": cb, "bodyA": a["id"], "bodyB": b["id"], "volume": res["volume"], "center": c})
    return out
