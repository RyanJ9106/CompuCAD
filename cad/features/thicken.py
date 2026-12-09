"""Thicken (Solid > Create > Thicken).

Faces of bodies are offset into a solid of the given thickness - a skin. CompuCAD has no surface bodies, so the
faces come from solids (a cylinder side becomes a tube, a curved top becomes a shell plate).

Feature keys:
- faces          F2 face items (several bodies allowed; each body's faces are thickened together)
- thickness      signed: + grows along the face normal (out of the body), - into it; flip reverses
- direction      'one' (default) | 'symmetric' (|thickness| / 2 on each side; the sign does not matter)
- kind           'sharp' (default: intersection joins) | 'rounded' (arc joins)
- tangentChain   (default true) faces tangent to a picked face are thickened with it
- operation      new (default) | join | cut | intersect; targets, allowConsume as for other features

A thickness that makes a face vanish (inward past the radius of a curved face) errors with the limit.
"""
from __future__ import annotations

import math

import cadquery as cq

from ..core.ops import _fuse_all, _is_valid, _volume, apply_operation
from ..core.refs import resolve_faces
from ..core.state import FeatureError, _solids

_TOL = 1e-4


def tangent_chain(shape, faces, tol_deg=1.0):
    """`faces` plus every face of `shape` reachable through smooth (G1) edges."""
    from .shell_draft import _edge_faces, _neighbours
    m = _edge_faces(shape)
    cos_tol = math.cos(math.radians(tol_deg))
    out = list(faces)
    todo = list(faces)
    while todo:
        fc = todo.pop()
        for e, g in _neighbours(shape, fc, m):
            if any(g.isSame(x) for x in out):
                continue
            try:
                p = e.positionAt(0.5)
                if fc.normalAt(p).dot(g.normalAt(p)) <= cos_tol:
                    continue
            except Exception:  # noqa: BLE001
                continue
            out.append(g)
            todo.append(g)
    return out


def _sheet(faces):
    """One shell (or face) of the picked faces, sewn along their shared edges (a private copy)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy, BRepBuilderAPI_Sewing
    if len(faces) == 1:
        return cq.Shape.cast(BRepBuilderAPI_Copy(faces[0].wrapped, True, False).Shape())
    sw = BRepBuilderAPI_Sewing(_TOL)
    for fc in faces:
        sw.Add(BRepBuilderAPI_Copy(fc.wrapped, True, False).Shape())
    sw.Perform()
    return cq.Shape.cast(sw.SewedShape())


def _thicken(sheet, t, join):
    """OCCT thickening of an open sheet by signed t (along the face normals). None when it fails."""
    from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
    from OCP.GeomAbs import GeomAbs_Arc, GeomAbs_Intersection
    mo = BRepOffset_MakeOffset()
    try:
        mo.Initialize(sheet.wrapped, t, _TOL, BRepOffset_Skin, False, False,
                      GeomAbs_Arc if join == "rounded" else GeomAbs_Intersection, True, False)
        mo.MakeOffsetShape()
        if not mo.IsDone() or mo.Shape().IsNull():
            return None
        res = cq.Shape.cast(mo.Shape())
    except Exception:  # noqa: BLE001
        return None
    sol = _solids(res)
    if len(sol) != 1:
        if res.ShapeType() != "Shell":
            return None
        try:
            sol = [cq.Solid.makeSolid(res)]
        except Exception:  # noqa: BLE001
            return None
    s = sol[0]
    try:
        if _volume(s) < 0:
            from OCP.BRepLib import BRepLib
            BRepLib.OrientClosedSolid_s(s.wrapped)
    except Exception:  # noqa: BLE001
        pass
    if not _is_valid(s) or _volume(s) <= 0:
        return None
    return s


def _offset_sheet(sheet, d):
    """The sheet offset by d along its normals (start of a symmetric thicken)."""
    from OCP.BRepOffset import BRepOffset_Skin
    from OCP.BRepOffsetAPI import BRepOffsetAPI_MakeOffsetShape
    from OCP.GeomAbs import GeomAbs_Intersection
    try:
        mk = BRepOffsetAPI_MakeOffsetShape()
        mk.PerformByJoin(sheet.wrapped, d, _TOL, BRepOffset_Skin, False, False, GeomAbs_Intersection)
        if not mk.IsDone():
            return None
        return cq.Shape.cast(mk.Shape())
    except Exception:  # noqa: BLE001
        return None


def _collapse_radius(faces, sign):
    """Smallest radius of curvature of `faces` on the side the thickness grows into (where an offset face
    collapses: sign +1 = along the face normal), sampled on a 5x5 grid; None when that side is flat / convex."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.BRepLProp import BRepLProp_SLProps
    from OCP.TopAbs import TopAbs_REVERSED
    best = None
    for fc in faces:
        ad = BRepAdaptor_Surface(fc.wrapped)
        u0, u1, v0, v1 = ad.FirstUParameter(), ad.LastUParameter(), ad.FirstVParameter(), ad.LastVParameter()
        rev = fc.wrapped.Orientation() == TopAbs_REVERSED
        for i in range(5):
            for j in range(5):
                pr = BRepLProp_SLProps(ad, u0 + (u1 - u0) * (i + 0.5) / 5, v0 + (v1 - v0) * (j + 0.5) / 5, 2, 1e-6)
                if not pr.IsCurvatureDefined():
                    continue
                for k in (pr.MaxCurvature(), pr.MinCurvature()):
                    # curvature > 0: the surface bends towards its (surface) normal, so an offset along that
                    # normal collapses at 1/k. The face normal is the surface normal flipped on reversed faces.
                    kf = -k if rev else k
                    if kf * sign > 1e-9:
                        r = 1 / abs(kf)
                        best = r if best is None else min(best, r)
    return best


def _skin_by_offset(shape, faces, lo, hi):
    """Fallback for sharp thickening (OCCT's open-sheet thickening fails on sharp corners between picked faces,
    e.g. the sides of a box): offset the picked faces of the solid itself to `hi` and to `lo` (neighbours
    extend / trim as in Press Pull) and keep what lies between. The skin's open ends then sit flush with the
    neighbouring faces instead of square to the picked ones."""
    from .press_pull_delete import _make_offset

    def at(d):
        return shape if abs(d) < 1e-12 else _make_offset(shape, faces, d)[1]
    try:
        outer, inner = at(hi), at(lo)
        if outer is None or inner is None:
            return None
        res = _solids(outer.cut(inner).clean())
    except Exception:  # noqa: BLE001
        return None
    if len(res) != 1 or not _is_valid(res[0]) or _volume(res[0]) <= 0:
        return None
    return res[0]


def f_thicken(state, ctx, f):
    spec = f.get("faces") or {}
    if not (isinstance(spec, dict) and (spec.get("items") or spec.get("selector") or spec.get("faces"))):
        raise FeatureError("Select the faces to thicken")
    t = ctx.ev(f.get("thickness"), 2)
    if not math.isfinite(t) or abs(t) < 1e-6:
        raise FeatureError("Thickness must not be 0")
    if f.get("flip"):
        t = -t
    direction = (f.get("direction") or "one").lower()
    if direction not in ("one", "symmetric"):
        raise FeatureError(f"Unknown thicken direction '{direction}' (use one or symmetric)")
    kind = (f.get("kind") or "sharp").lower()
    if kind not in ("sharp", "rounded"):
        raise FeatureError(f"Unknown thicken type '{kind}' (use sharp or rounded)")
    op = (f.get("operation") or "new").lower()
    tangent = f.get("tangentChain", True) is not False
    sel = resolve_faces(state, spec)
    pieces = []
    for bid, faces in sel.items():
        b = state.body(bid)
        if tangent:
            faces = tangent_chain(b["shape"], faces)
        grow = abs(t) / 2 if direction == "symmetric" else abs(t)
        signs = (1, -1) if direction == "symmetric" else ((1,) if t > 0 else (-1,))
        radii = [r for r in (_collapse_radius(faces, s) for s in signs) if r]
        r = min(radii) if radii else None
        if r and grow >= r * 0.999:
            # OCCT would happily offset a cylinder through its axis (a new, smaller cylinder): refuse it
            mx = (2 * r if direction == "symmetric" else r) * 0.99
            raise FeatureError(f"Thickness {abs(t):g} mm is too large: a face would vanish (radius of curvature "
                               f"≈ {math.floor(r * 100) / 100:g} mm, max ≈ {math.floor(mx * 100) / 100:g} mm)"
                               + ("" if direction == "symmetric" else " – use a smaller thickness or Flip"))
        sheet = _sheet(faces)
        if direction == "symmetric":
            half = abs(t) / 2
            base = _offset_sheet(sheet, -half)
            res = _thicken(base, 2 * half, kind) if base is not None else None
        else:
            base = None
            res = _thicken(sheet, t, kind)
        if res is None and kind == "sharp":
            lo, hi = ((-abs(t) / 2, abs(t) / 2) if direction == "symmetric" else (min(t, 0.0), max(t, 0.0)))
            res = _skin_by_offset(b["shape"], faces, lo, hi)
        if res is None and kind == "sharp":
            # OCCT has no sharp joins next to tangent faces: rounded joins, and say so if a corner gets rounded
            res = _thicken(base, 2 * half, "rounded") if direction == "symmetric" and base is not None else                 _thicken(sheet, t, "rounded") if direction != "symmetric" else None
            if res is not None:
                from .shell_draft import sharp_edge_kinds
                others = [g for g in b["shape"].Faces() if not any(g.isSame(x) for x in faces)]
                convex, concave = sharp_edge_kinds(b["shape"], others)
                if (direction == "symmetric" and (convex or concave)) or (convex if t > 0 else concave):
                    state.warnings.append("Thicken: sharp corners could not be built next to tangent faces – "
                                          "the corners between the picked faces are rounded")
        if res is None:
            raise FeatureError(f"Thicken failed on {b['name']}: the offset faces cannot be built – try a smaller "
                               "thickness, the other side (Flip) or Rounded corners")
        pieces.append(res)
    tool = pieces[0] if len(pieces) == 1 else _fuse_all(pieces)
    targets = list(f.get("targets") or [])
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": targets}
    apply_operation(state, tool, op, targets, f["id"])


HANDLERS = {"thicken": f_thicken}
