"""Rib from open sketch curves (lines, arcs, splines).

The curves are thickened about the sketch plane (`thicknessSide`: symmetric | one, `flipThickness`) and grow
inside the sketch plane, sideways from the curve, until they meet the body ("To next", the default) or by
`depth` (`extent: "depth"`). Open curve ends are extended along their end tangents until they meet the body.
A rib piece that runs out of the body (reaches the clipping box) is rejected, and the joined
body must stay one solid.

Fields: sketch, entities (curve ids; default every non-construction open curve), thickness, thicknessSide,
flipThickness, extent next|depth (a non-empty `depth` without `extent` means depth, for old files), depth,
flip (grow to the other side), targets.
"""
from __future__ import annotations

import cadquery as cq
from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
from OCP.TopTools import TopTools_ListOfShape

from ..sketchgeo import sketch_edges
from ..core import naming
from ..core.ops import _bbox_overlap, _fuse_all, _touches, _volume, apply_operation
from ..core.state import FeatureError, _model_size, _solids, require_positive

_TOL = 1e-3


def _chains(edges):
    """Group the curves into connected open wires."""
    try:
        wires = cq.Wire.combine(edges, tol=1e-4)
    except Exception:  # noqa: BLE001
        wires = [cq.Wire.assembleEdges([e]) for e in edges]
    out = []
    for w in wires:
        if w.IsClosed():
            raise FeatureError("Rib curves must be open – a closed loop cannot be a rib (use Extrude)")
        out.append(w)
    return out


def _extended(w, L):
    """Wire `w` with straight tangent extensions of length L at both ends."""
    p0, p1 = w.startPoint(), w.endPoint()
    t0, t1 = w.tangentAt(0).normalized(), w.tangentAt(1).normalized()
    return cq.Wire.assembleEdges([cq.Edge.makeLine(p0 - t0 * L, p0), *w.Edges(), cq.Edge.makeLine(p1, p1 + t1 * L)])


def _split_face(face, wire):
    sp = BRepAlgoAPI_Splitter()
    a = TopTools_ListOfShape(); a.Append(face.wrapped)
    t = TopTools_ListOfShape(); t.Append(wire.wrapped)
    sp.SetArguments(a)
    sp.SetTools(t)
    sp.Build()
    if not sp.IsDone():
        return []
    return cq.Shape.cast(sp.Shape()).Faces()


def _dist(a, b):
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    d = BRepExtrema_DistShapeShape(a.wrapped, b.wrapped)
    return d.Value() if d.IsDone() else float("inf")


def _side_region(w, n, L, sign):
    """Planar face on side `sign` of the extended chain (bounded by a 2L square around the chain)."""
    ext = _extended(w, 3 * L + w.Length())   # the extensions must cross the whole square
    mid = w.positionAt(0.5)
    tan = w.tangentAt(0.5).normalized()
    side = n.cross(tan).normalized()
    x = tan
    y = n.cross(x)
    big = cq.Face.makeFromWires(cq.Wire.makePolygon(
        [mid + x * (sx * L) + y * (sy * L) for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))], close=True))
    probe = cq.Vertex.makeVertex(*(mid + side * (sign * 1e-2)).toTuple())
    faces = [fc for fc in _split_face(big, ext) if _dist(fc, probe) < 1e-6]
    return faces[0] if faces else None


def _slab(face, n, t, one_side, flip_t):
    if one_side:
        off, h = (-t, t) if flip_t else (0.0, t)
    else:
        off, h = -t / 2, t
    f2 = face.translate(n * off)
    return cq.Solid.extrudeLinear(f2, n * h)


def _box(bb, m):
    return cq.Solid.makeBox(bb.xlen + 2 * m, bb.ylen + 2 * m, bb.zlen + 2 * m,
                            cq.Vector(bb.xmin - m, bb.ymin - m, bb.zmin - m))


def _touches_box(piece, box_bb):
    bb = piece.BoundingBox()
    return (bb.xmin <= box_bb.xmin + _TOL or bb.ymin <= box_bb.ymin + _TOL or bb.zmin <= box_bb.zmin + _TOL or
            bb.xmax >= box_bb.xmax - _TOL or bb.ymax >= box_bb.ymax - _TOL or bb.zmax >= box_bb.zmax - _TOL)


def _pieces(tool, body, chain, margin):
    """Pieces of `tool` outside `body`, closed off by the body and touching the chain."""
    clip = _box(body.BoundingBox(), margin)
    cbb = clip.BoundingBox()
    try:
        inside = tool.intersect(clip)
        if not _solids(inside):
            return [], False
        rest = inside.cut(body)
    except Exception:  # noqa: BLE001
        return [], False
    keep, ran_out = [], False
    for s in _solids(rest):
        if _volume(s) <= 1e-6:
            continue
        if _dist(s, chain) > 1e-4 or not _touches(s, body):
            continue
        if _touches_box(s, cbb):
            ran_out = True
            continue
        keep.append(s)
    return keep, ran_out


def f_rib(state, ctx, f):
    sk = state.sketches.get(f.get("sketch"))
    if sk is None:
        raise FeatureError("Select the rib curves (open lines / arcs of a sketch)" if not f.get("sketch")
                           else f"Rib sketch '{f.get('sketch')}' not found or failed")
    ids = f.get("entities") or None
    edges = [e for eid, e in sketch_edges(sk["data"], sk["plane"]) if ids is None or eid in ids]
    if ids is None:
        edges = [e for e in edges if not e.IsClosed()]   # circles etc. of the same sketch are not rib curves
    if not edges:
        raise FeatureError("Rib needs open sketch curves (lines, arcs or splines)")
    t = require_positive("Thickness", ctx.ev(f.get("thickness"), 2))
    extent = f.get("extent") or ("depth" if f.get("depth") not in (None, "", 0, "0") else "next")
    depth = require_positive("Depth", ctx.ev(f.get("depth"))) if extent == "depth" else 0.0
    one_side = f.get("thicknessSide") == "one"
    flip_t = bool(f.get("flipThickness"))
    n = cq.Vector(*sk["plane"].normal)
    L = _model_size(state)
    margin = t + 1.0
    chains = _chains(edges)
    signs = (-1, 1) if f.get("flip") else (1, -1)

    if f.get("targets"):
        bodies = [state.body(b) for b in f["targets"]]
    else:
        bodies = list(state.bodies)
    if not bodies:
        raise FeatureError("Rib needs a body to attach to")

    results = []   # (body, [pieces])
    ran_out_any = False
    for w in chains:
        found = None
        for sg in signs:
            region = _side_region(w, n, L, sg)
            if region is None:
                continue
            tool = _slab(region, n, t, one_side, flip_t)
            for b in bodies:
                if not _bbox_overlap(b["shape"], tool):
                    continue
                keep, ran_out = _pieces(tool, b["shape"], w, margin)
                ran_out_any = ran_out_any or ran_out
                if keep:
                    found = (b, keep, region, sg)
                    break
            if found:
                break
        if found and extent == "depth":
            b, keep, region, sg = found
            band = _depth_band(w, n, L, sg, depth, region)
            if band is None:
                raise FeatureError("Rib: could not build the depth band – try a smaller depth")
            tool = _slab(band, n, t, one_side, flip_t)
            keep2 = []
            for s in keep:
                try:
                    keep2 += [x for x in _solids(s.intersect(tool)) if _volume(x) > 1e-6]
                except Exception:  # noqa: BLE001
                    pass
            keep2 = [s for s in keep2 if _dist(s, w) <= 1e-4 and _touches(s, b["shape"])]
            if not keep2:
                raise FeatureError("Rib: the depth band does not reach the body")
            found = (b, keep2, region, sg)
        if found is None and extent == "depth":
            found = _free_depth(w, n, t, depth, one_side, flip_t, signs, bodies, L)
        if found is None:
            if ran_out_any:
                raise FeatureError("Rib does not close against the body: on both sides it runs out of the part "
                                   "– draw the curve across a corner or between walls, or set a depth")
            raise FeatureError("Rib does not reach a body (check the curve or set a depth)")
        results.append(found[:2])

    by_body = {}
    for b, pieces in results:
        by_body.setdefault(b["id"], (b, []))[1].extend(pieces)
    parts = []
    for bid, (b, pieces) in by_body.items():
        piece = _fuse_all(pieces)
        n0 = len(_solids(b["shape"]))
        try:
            fused = b["shape"].fuse(piece).clean()
        except Exception as exc:  # noqa: BLE001
            raise FeatureError("Rib could not be joined to the body") from exc
        if len(_solids(fused)) != n0:
            raise FeatureError("Rib does not connect to the body (it would leave a separate solid)")
        parts.append({"shape": piece, "op": "join", "targets": [bid]})
    # one tool entry for the whole feature: every body's piece (`parts`, re-applied per body by Pattern/Mirror),
    # their union as `shape` and every attached body as `targets` (a rib on two bodies used to keep only the last)
    state.tools[f["id"]] = {"shape": _fuse_all([p["shape"] for p in parts]), "op": "join",
                            "targets": [p["targets"][0] for p in parts], "parts": parts, "affected": []}
    for p in parts:
        try:   # Stage 3 face names (a naming failure leaves the rib unnamed)
            if naming.ENABLED:
                curves = [c for c in naming.sketch_curves(state, [f.get("sketch")]) if ids is None or c[0] in ids]
                naming.register(p["shape"], naming.swept_tags(p["shape"], f["id"], curves, extra_tol=t))
        except Exception:  # noqa: BLE001
            pass
        apply_operation(state, p["shape"], "join", p["targets"], f["id"])


def _band_face(w, n, d):
    """Planar face covering everything within `d` of the open wire `w` (in its plane, normal `n`)."""
    pts = [v.toTuple() for v in w.Vertices()]
    p0, p1 = w.startPoint(), w.endPoint()
    ax = p1 - p0
    if ax.Length > 1e-9 and all(((cq.Vector(*q) - p0).cross(ax)).Length / ax.Length < 1e-6 for q in pts):
        # a straight chain: OCCT cannot offset it (no plane), the band is a rectangle
        side = n.cross(ax.normalized()).normalized() * d
        return cq.Face.makeFromWires(cq.Wire.makePolygon([p0 - side, p1 - side, p1 + side, p0 + side], close=True))
    return cq.Face.makeFromWires(w.offset2D(d, "intersection")[0])


def _depth_band(w, n, L, sg, depth, region):
    """Band of width `depth` on side `sg` of the extended chain (inside `region`)."""
    ext = _extended(w, L)
    try:
        band = region.intersect(_band_face(ext, n, depth))
        faces = band.Faces()
    except Exception:  # noqa: BLE001
        return None
    return _fuse_all(faces) if faces else None


def _free_depth(w, n, t, depth, one_side, flip_t, signs, bodies, L):
    """Depth rib whose curve does not close a region with the body: a band of `depth` from the curve itself
    (ends not extended) that must touch the body."""
    for sg in signs:
        region = _side_region(w, n, L, sg)
        if region is None:
            continue
        try:
            faces = region.intersect(_band_face(w, n, depth)).Faces()
        except Exception:  # noqa: BLE001
            continue
        if not faces:
            continue
        tool = _slab(_fuse_all(faces), n, t, one_side, flip_t)
        for b in bodies:
            if not _bbox_overlap(b["shape"], tool):
                continue
            try:
                rest = tool.cut(b["shape"])
            except Exception:  # noqa: BLE001
                continue
            keep = [s for s in _solids(rest) if _volume(s) > 1e-6 and _dist(s, w) <= 1e-4 and _touches(s, b["shape"])]
            if keep:
                return (b, keep, region, sg)
    return None


HANDLERS = {"rib": f_rib}
