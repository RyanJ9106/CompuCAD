"""Shell and draft."""
from __future__ import annotations

import math
import time
from collections import OrderedDict

import cadquery as cq
import numpy as np

from ..core.ops import _compound, _is_valid, _single, _volume
from ..core.refs import resolve_faces, resolve_plane
from ..core.state import FeatureError, _model_size, _solids, require_positive

_JOIN_KINDS = ("intersection", "arc")


def _has_faces(spec):
    if isinstance(spec, list):
        return bool(spec)
    return isinstance(spec, dict) and bool(spec.get("items") or spec.get("selector"))


# --------------------------------------------------------------------------- shell

def _hollow(solid, faces, t, kind, per=None):
    """One OCCT thick-solid run: `t` < 0 shells inwards, > 0 outwards. `per` = [(face, thickness > 0)] walls
    with their own thickness (same side as t). None when OCCT fails."""
    try:
        if per:
            res = _hollow_per_face(solid, faces, t, kind, per)
        else:
            res = solid.hollow(faces, t, kind=kind)
    except Exception:  # noqa: BLE001
        return None
    if res is None:
        return None
    sol = _solids(res)
    return sol[0] if len(sol) == 1 else (_single(res) if sol else None)


def _hollow_per_face(solid, faces, t, kind, per):
    """Thick solid with per-face offsets (SolidWorks multi-thickness): BRepOffset_MakeOffset + SetOffsetOnFace."""
    from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
    from OCP.GeomAbs import GeomAbs_Arc, GeomAbs_Intersection
    from OCP.TopoDS import TopoDS
    mo = BRepOffset_MakeOffset()
    mo.Initialize(solid.wrapped, t, 1e-4, BRepOffset_Skin, True, False,
                  GeomAbs_Arc if kind == "arc" else GeomAbs_Intersection, False, False)
    for fc in faces:
        mo.AddFace(TopoDS.Face_s(fc.wrapped))
    sign = -1 if t < 0 else 1
    for fc, ti in per:
        mo.SetOffsetOnFace(TopoDS.Face_s(fc.wrapped), sign * ti)
    mo.MakeThickSolid()
    if not mo.IsDone() or mo.Shape().IsNull():
        return None
    return cq.Shape.cast(mo.Shape())


def _shell_ok(solid, faces, t, kind, v0, area, per=None):
    """Shell `solid` by `t` (signed). Returns the result, or None when OCCT failed or handed back garbage:
    an invalid solid, no change at all (V5: a too-thick shell returns the input), or - inside - more wall
    material than the surface area times the thickness allows."""
    res = _hollow(solid, faces, t, kind, per)
    if res is None or not _solids(res) or not _is_valid(res):
        return None
    v1 = _volume(res)
    eps = max(1e-6 * v0, 1e-6)
    if v1 <= eps or abs(v1 - v0) <= eps:
        return None
    if not faces:
        # a closed hollow keeps the outer skin and gains an inner one
        try:
            if len(res.Shells()) < 2:
                return None
        except Exception:  # noqa: BLE001
            return None
    if t < 0:
        if v1 >= v0 - eps:
            return None
        # every point of an inside wall lies within t of the outer surface: volume <= area * t
        tmax = max([abs(t)] + [ti for _fc, ti in (per or ())])
        if v1 > area * tmax * 1.02 + eps:
            return None
    return res


# Max thickness / max angle searches are slow (a dozen OCCT runs, up to ~3 s): cache them per input shape so a
# feature that stays in an error state (preview while typing, every rebuild of the timeline) pays once.
_LIMITS = OrderedDict()


def _limit_cached(key, fn):
    try:
        if key in _LIMITS:
            _LIMITS.move_to_end(key)
            return _LIMITS[key]
    except TypeError:      # unhashable part: no caching
        return fn()
    v = fn()
    _LIMITS[key] = v
    while len(_LIMITS) > 64:
        _LIMITS.popitem(last=False)
    return v


def _shape_key(shape, faces=()):
    """Hashable identity of a solid + its picked faces: geometric fingerprints (core.geom), so a rebuild that
    re-creates the same geometry (any parameter edit replays the whole timeline) reuses the cached limit."""
    from ..core.geom import face_fingerprint, shape_fingerprint
    try:
        return (shape_fingerprint(shape), tuple(sorted(face_fingerprint(fc) for fc in faces)))
    except Exception:  # noqa: BLE001
        return (shape, tuple(sorted((fc.hashCode() for fc in faces))))


def _max_thickness(solid, faces, kind, v0, area, sign, budget=3.0):
    """Bisect for the largest thickness OCCT can still shell (None when even a thin one fails). Independent of
    the requested thickness, so any too-thick value reuses the cached answer."""
    bb = solid.BoundingBox()
    hi = max(min(bb.xlen, bb.ylen, bb.zlen), 1e-3) if sign < 0 else max(bb.xlen, bb.ylen, bb.zlen)

    def run():
        h = hi
        probe = 0.01 * h
        if _shell_ok(solid, faces, sign * probe, kind, v0, area) is None:
            return None
        lo = probe
        t_end = time.monotonic() + budget
        for _ in range(14):
            if time.monotonic() > t_end or h - lo < max(0.02, 0.002 * h):
                break
            mid = (lo + h) / 2
            if _shell_ok(solid, faces, sign * mid, kind, v0, area) is not None:
                lo = mid
            else:
                h = mid
        return lo
    return _limit_cached(("shell",) + _shape_key(solid, faces) + (kind, sign), run)


def sharp_edge_kinds(solid, skip=(), tol_deg=1.0):
    """(has convex, has concave) sharp edges between faces of `solid` not in `skip`."""
    from OCP.TopoDS import TopoDS
    m = _edge_faces(solid)
    cos_tol = math.cos(math.radians(tol_deg))
    eps = max(1e-3, 1e-4 * solid.BoundingBox().DiagonalLength)
    convex = concave = False
    for i in range(1, m.Extent() + 1):
        fl = list(m.FindFromIndex(i))
        if len(fl) != 2:
            continue
        f1, f2 = cq.Face(TopoDS.Face_s(fl[0])), cq.Face(TopoDS.Face_s(fl[1]))
        if any(f1.isSame(x) or f2.isSame(x) for x in skip):
            continue
        try:
            e = cq.Edge(TopoDS.Edge_s(m.FindKey(i)))
            p = e.positionAt(0.5)
            n1, n2 = f1.normalAt(p), f2.normalAt(p)
            if n1.dot(n2) > cos_tol:
                continue
            if solid.isInside(p + (n1 + n2).normalized() * eps, 1e-7):
                concave = True
            else:
                convex = True
        except Exception:  # noqa: BLE001
            continue
        if convex and concave:
            break
    return convex, concave


def _shell_side(solid, faces, t, kind, side, warnings=None, per=None):
    """Shell one solid on one side ('inside' | 'outside') or raise a FeatureError with a max thickness.
    OCCT cannot build sharp (intersection) joins when the body has tangent faces (fillets): then the shell is
    made with rounded joins, and a warning says so when that really rounds a corner (offset faces part at
    convex edges outside, concave edges inside)."""
    sign = -1 if side == "inside" else 1
    v0 = _volume(solid)
    area = float(solid.Area())
    res = _shell_ok(solid, faces, sign * t, kind, v0, area, per)
    if res is not None:
        return res
    if kind == "intersection":
        res = _shell_ok(solid, faces, sign * t, "arc", v0, area, per)
        if res is not None:
            convex, concave = sharp_edge_kinds(solid, faces)
            if warnings is not None and (convex if side == "outside" else concave):
                warnings.append("Shell: sharp wall corners could not be built next to tangent faces (fillets) – "
                                f"the {side} corners are rounded")
            return res
        kind = "arc"
    if per:
        raise FeatureError(f"Shell {side} failed: the walls with their own thickness cannot be built – check the "
                           "per-face thicknesses (each must be smaller than the space behind its face)")
    if faces and any(_has_tangent_neighbour(solid, fc, skip=faces) for fc in faces):
        # OCCT cannot open a shell along a smooth edge (the kept fillet would need a wall end on a tangent seam)
        raise FeatureError("Shell failed: a removed face is tangent to a face that stays (e.g. a fillet) – turn on "
                           "Tangent chain to remove the whole smooth chain, or add the fillet after the shell")
    est = _max_thickness(solid, faces, kind, v0, area, sign)
    est = min(est, t) if est else est
    what = "an inner wall would vanish" if side == "inside" else "the offset surface cannot be built"
    hint = f" (max ≈ {math.floor(est * 10) / 10:g} mm)" if est else ""
    raise FeatureError(f"Shell {side} thickness {t:g} mm is too large for this body: {what}{hint}")


def f_shell(state, ctx, f):
    """Hollow bodies. `faces` = faces to remove (open shell); no faces but `body` = closed hollow.
    direction inside | outside | both (insideThickness / outsideThickness; `thickness` is the fallback for
    either). kind 'intersection' (sharp outer corners, default) | 'arc' (rounded)."""
    direction = (f.get("direction") or "inside").lower()
    if direction not in ("inside", "outside", "both"):
        raise FeatureError(f"Unknown shell direction '{direction}' (use inside, outside or both)")
    kind = (f.get("kind") or "intersection").lower()
    if kind not in _JOIN_KINDS:
        raise FeatureError(f"Unknown shell corner type '{kind}' (use intersection or arc)")

    def thick(key, label):
        v = f.get(key)
        if v is None or v == "":
            v = f.get("thickness")
        return require_positive(f"{label} thickness", ctx.ev(v, 2))

    sides = []
    if direction in ("inside", "both"):
        sides.append(("inside", thick("insideThickness", "Inside" if direction == "both" else "Shell")))
    if direction in ("outside", "both"):
        sides.append(("outside", thick("outsideThickness", "Outside" if direction == "both" else "Shell")))

    mode = (f.get("mode") or "").lower()          # dialog: 'open' (remove faces) | 'closed' (hollow a body)
    if mode == "closed":
        if not f.get("body"):
            raise FeatureError("Select the body to hollow")
        sel = {state.body(f["body"])["id"]: []}
    elif _has_faces(f.get("faces")):
        sel = resolve_faces(state, f["faces"])
    elif f.get("body") and mode != "open":
        sel = {state.body(f["body"])["id"]: []}
    else:
        raise FeatureError("Select the faces to remove" if mode == "open"
                           else "Select the faces to remove, or a body to hollow (closed shell)")

    # tangent chain (default on in the dialog; files without the key keep the old picked-faces-only rule)
    if f.get("tangentChain"):
        from .thicken import tangent_chain
        sel = {bid: (tangent_chain(state.body(bid)["shape"], fcs) if fcs else fcs) for bid, fcs in sel.items()}
    # per-face thickness: [{face item..., "thickness": t}] (walls that are not removed, own thickness)
    per_all = []
    for i, row in enumerate(f.get("faceThickness") or []):
        if not isinstance(row, dict):
            continue
        item = row.get("face") if isinstance(row.get("face"), dict) else row
        ti = require_positive(f"Per-face thickness {i + 1}", ctx.ev(row.get("thickness"), 2))
        got = resolve_faces(state, {"items": [item]}, key="faceThickness")
        for bid, fcs in got.items():
            per_all += [(bid, fc, ti) for fc in fcs]

    for bid, faces in sel.items():
        b = state.body(bid)
        out = []
        for solid in _solids(b["shape"]):
            own = [fc for fc in faces if any(fc.isSame(x) for x in solid.Faces())]
            if faces and not own:
                out.append(solid)          # a lump without picked faces stays as it is
                continue
            per = [(fc, ti) for pb, fc, ti in per_all if pb == bid and any(fc.isSame(x) for x in solid.Faces())
                   and not any(fc.isSame(x) for x in own)]
            if per and not own:
                raise FeatureError("Per-face thickness needs at least one removed face (an open shell)")
            parts = [_shell_side(solid, own, t, kind, side, state.warnings, per) for side, t in sides]
            if len(parts) == 1:
                out.append(parts[0])
                continue
            try:
                both = _single(parts[0].fuse(parts[1]).clean())
            except Exception:  # noqa: BLE001
                both = None
            if both is None or not _is_valid(both) or len(_solids(both)) != 1:
                raise FeatureError("Shell (both sides) failed: the inside and outside walls could not be joined")
            out.append(both)
        state.set_shape(b, _compound(out))


# --------------------------------------------------------------------------- draft

_DRAFT_STATUS = {
    "Draft_FaceRecomputation": "a drafted face could not be rebuilt",
    "Draft_EdgeRecomputation": "an edge between a drafted face and its neighbour could not be rebuilt",
    "Draft_VertexRecomputation": "a corner of a drafted face could not be rebuilt",
}


def _same_surface(f1, f2, tol=1e-6):
    """True when two faces lie on the same plane / cylinder / cone (e.g. the pieces of a split face)."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Plane
    a, b = BRepAdaptor_Surface(f1.wrapped), BRepAdaptor_Surface(f2.wrapped)
    if a.GetType() != b.GetType():
        return False
    t = a.GetType()
    if t == GeomAbs_Plane:
        p, q = a.Plane(), b.Plane()
        return p.Axis().IsParallel(q.Axis(), 1e-6) and p.Distance(q.Location()) < tol
    if t in (GeomAbs_Cylinder, GeomAbs_Cone):
        p, q = (a.Cylinder(), b.Cylinder()) if t == GeomAbs_Cylinder else (a.Cone(), b.Cone())
        if not p.Axis().IsParallel(q.Axis(), 1e-6) or p.Axis().Lin().Distance(q.Location()) > tol:
            return False
        if t == GeomAbs_Cylinder:
            return abs(p.Radius() - q.Radius()) < tol
        return abs(p.SemiAngle() - q.SemiAngle()) < 1e-9 and p.Apex().Distance(q.Apex()) < tol
    return False


def _edge_faces(shape):
    from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_EDGE, TopAbs_FACE, m)
    return m


def _neighbours(shape, face, m=None):
    """[(edge, neighbour face)] of `face` in `shape`."""
    from OCP.TopoDS import TopoDS
    m = m if m is not None else _edge_faces(shape)
    out = []
    for e in face.Edges():
        if not m.Contains(e.wrapped):
            continue
        for x in m.FindFromKey(e.wrapped):
            if not x.IsSame(face.wrapped):
                out.append((e, cq.Face(TopoDS.Face_s(x))))
    return out


def _has_tangent_neighbour(shape, face, tol_deg=1.0, skip=()):
    """True when `face` meets another face of `shape` tangentially (G1) along one of its edges. Faces on the
    same surface (pieces of a split face) and faces in `skip` do not count."""
    cos_tol = math.cos(math.radians(tol_deg))
    for e, g in _neighbours(shape, face):
        if any(g.isSame(x) for x in skip) or _same_surface(face, g):
            continue
        try:
            pnt = e.positionAt(0.5)
            n1 = face.normalAt(pnt)
            n2 = g.normalAt(pnt)
        except Exception:  # noqa: BLE001
            continue
        if n1.dot(n2) > cos_tol:
            return True
    return False


def _break_same_surface(shape, faces):
    """OCCT drafts every face on the same surface as a picked face along with it (it sees the shared edge as
    smooth). Mark the edges between a picked face and a same-surface neighbour as sharp (C0) - on `shape`, which
    must be a private copy - so only the picked piece of a split face is drafted."""
    from OCP.BRep import BRep_Builder
    from OCP.GeomAbs import GeomAbs_C0
    bld = BRep_Builder()
    m = _edge_faces(shape)
    for fc in faces:
        for e, g in _neighbours(shape, fc, m):
            if _same_surface(fc, g):
                bld.Continuity(e.wrapped, fc.wrapped, g.wrapped, GeomAbs_C0)


def _draft_once(shape, jobs, tangent, scale=1.0):
    """Run BRepOffsetAPI_DraftAngle. jobs = [(face, gp_Dir pull, angle rad, gp_Pln neutral)], angles * scale.
    Returns (result | None, reason | None, face_problem: bool)."""
    from OCP.BRepOffsetAPI import BRepOffsetAPI_DraftAngle
    dr = BRepOffsetAPI_DraftAngle(shape.wrapped)
    for fc, gdir, ang, gpln in jobs:
        t = fc.geomType()
        if t not in ("PLANE", "CYLINDER", "CONE"):
            return None, (f"a picked face is a {t.lower()} face – only planar, cylindrical and conical faces can be "
                          "drafted"), True
        try:
            dr.Add(fc.wrapped, gdir, ang * scale, gpln, tangent)
            ok = dr.AddDone()
        except Exception:  # noqa: BLE001
            ok = False
        if not ok:
            return None, ("a picked face cannot be drafted from this pull direction (faces perpendicular to the pull "
                          "direction cannot be drafted)"), True
    try:
        dr.Build()
        done = dr.IsDone()
    except Exception:  # noqa: BLE001
        done = False
    if not done:
        try:
            st = str(dr.Status()).split(".")[-1]
        except Exception:  # noqa: BLE001
            st = ""
        return None, _DRAFT_STATUS.get(st, "the geometry kernel failed"), False
    # no ShapeFix retry here: on a steep draft next to fillets it can run for minutes (and hold GEOM_LOCK), and
    # what it "fixes" is a wrong shape anyway - an invalid draft is reported with the max angle instead
    res = _single(cq.Shape.cast(dr.Shape()))
    if res is None or not _is_valid(res) or len(_solids(res)) != 1:
        return None, "the result is not a valid solid", False
    return res, None, False


def _has_split_piece_neighbour(shape, faces):
    """True when a picked face shares an edge with an unpicked face on the same surface (a split face piece)."""
    m = _edge_faces(shape)
    for fc in faces:
        for _e, g in _neighbours(shape, fc, m):
            if not any(g.isSame(x) for x in faces) and _same_surface(fc, g):
                return True
    return False


def _outward_normal(shape, fc):
    """Normal of planar face `fc` pointing out of `shape` (faces taken from split / copy history do not always
    carry the orientation they have in the solid)."""
    c = fc.Center()
    n = fc.normalAt(c)
    bb = shape.BoundingBox()
    eps = max(1e-3, 1e-4 * bb.DiagonalLength)
    try:
        if shape.isInside(c + n * eps, 1e-7):
            n = -n
    except Exception:  # noqa: BLE001
        pass
    return np.array(n.toTuple(), float)


def _tilted_plane(fc, gdir, ang, gpln, n=None):
    """(point on the hinge, outward normal) of planar face `fc` drafted by `ang` about the hinge line where its
    plane meets the neutral plane; +ang leans the face inward along the pull direction (as OCCT's DraftAngle)."""
    c = np.array(fc.Center().toTuple(), float)
    n = np.array(fc.normalAt(fc.Center()).toTuple(), float) if n is None else n
    ax = gpln.Axis()
    m = np.array([ax.Direction().X(), ax.Direction().Y(), ax.Direction().Z()])
    o = np.array([ax.Location().X(), ax.Location().Y(), ax.Location().Z()])
    d = np.array([gdir.X(), gdir.Y(), gdir.Z()])
    v = m - (m @ n) * n
    if np.linalg.norm(v) < 1e-9 or abs(m @ v) < 1e-12:
        return None
    p0 = c + v * ((m @ (o - c)) / (m @ v))
    h = np.cross(n, m)
    h /= np.linalg.norm(h)
    rot = np.cross(h, n)
    if rot @ d < 0:
        rot = -rot
    n2 = n * math.cos(ang) + rot * math.sin(ang)
    return p0, n2 / np.linalg.norm(n2)


def _draft_boolean(shape, jobs, L):
    """Draft planar faces by booleans: for each face, cut the wedge between the face and its tilted plane where
    the plane leans inward and fuse it where it leans outward; the wedge side walls run along the face normal.
    Used when OCCT's DraftAngle cannot rebuild the neighbours - one piece of a split face, whose split edge needs
    a small step face."""
    from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
    tools = []
    try:
        for fc, gdir, ang, gpln in jobs:
            if fc.geomType() != "PLANE":
                return None
            nv = _outward_normal(shape, fc)
            tp = _tilted_plane(fc, gdir, ang, gpln, nv)
            if tp is None:
                return None
            p0, n2 = tp
            n = cq.Vector(*nv)
            sheet = cq.Face.makePlane(8 * L, 8 * L, cq.Vector(*p0), cq.Vector(*n2))
            outside = cq.Shape.cast(BRepPrimAPI_MakePrism(sheet.wrapped, cq.Vector(*(n2 * 4 * L)).wrapped).Shape())
            inside = cq.Shape.cast(BRepPrimAPI_MakePrism(sheet.wrapped, cq.Vector(*(-n2 * 4 * L)).wrapped).Shape())
            pin = cq.Shape.cast(BRepPrimAPI_MakePrism(fc.wrapped, (n * (-4 * L)).wrapped).Shape())
            pout = cq.Shape.cast(BRepPrimAPI_MakePrism(fc.wrapped, (n * (4 * L)).wrapped).Shape())
            tools.append((pin.intersect(outside), pout.intersect(inside)))
        res = shape
        for rem, add in tools:
            if _volume(rem) > 1e-9:
                res = res.cut(rem)
            if _volume(add) > 1e-9:
                res = res.fuse(add)
        res = _single(res.clean())
    except Exception:  # noqa: BLE001
        return None
    if res is None or not _is_valid(res):
        return None
    return res


def _max_draft(shape, jobs, tangent, budget=3.0, key=None):
    """Bisect for the steepest angle (up to 89°, applied to every job with its own sign) that still drafts
    (degrees, None when none does); cached under `key` (the body's input shape + the draft inputs - `shape`
    itself is a private copy made each rebuild, so it cannot be the key)."""
    unit = [(fc, d, math.copysign(1.0, a), p) for fc, d, a, p in jobs]

    def run():
        lo, hi = 0.0, math.radians(89)
        t_end = time.monotonic() + budget
        for _ in range(12):
            if time.monotonic() > t_end or hi - lo < math.radians(0.1):
                break
            mid = (lo + hi) / 2
            if _draft_once(shape, unit, tangent, mid)[0] is not None:
                lo = mid
            else:
                hi = mid
        return math.degrees(lo) if lo > 0 else None
    if key is None:
        return run()
    k = ["draft", key, tangent]
    for fc, d, a, p in unit:
        o = p.Location()
        k += [round(d.X(), 9), round(d.Y(), 9), round(d.Z(), 9), a, round(o.X(), 6), round(o.Y(), 6), round(o.Z(), 6)]
    return _limit_cached(tuple(k), run)


def _angle(ctx, v, label):
    deg = ctx.ev(v, 3)
    if not math.isfinite(deg) or abs(deg) < 1e-6:
        raise FeatureError(f"{label} must not be 0")
    if abs(deg) >= 89:
        raise FeatureError(f"{label} must be between -89° and 89° (got {deg:g}°)")
    return deg


def _neutral_plane(state, ctx, f, pull):
    """Fixed plane draft: the pull-direction plane itself. Parting line: the parting tool (plane or planar face)."""
    if (f.get("draftType") or "fixed").lower() != "parting":
        return pull
    tool = f.get("partingTool")
    if tool in (None, "", {}):
        raise FeatureError("Select the parting tool (a plane or a planar face)")
    from .split_face import resolve_object
    from ..sketchgeo import Plane
    obj = resolve_object(state, ctx, tool)
    if obj[0] == "plane":
        return obj[1]
    if obj[0] == "face" and obj[1].geomType() == "PLANE":
        fc = obj[1]
        c = fc.Center()
        n = fc.normalAt(c)
        return Plane(c.toTuple(), [1, 0, 0] if abs(n.x) < 0.9 else [0, 1, 0], n.toTuple())
    raise FeatureError("The parting tool must be a plane or a planar face")


def f_draft(state, ctx, f):
    """Draft (Solid > Modify > Draft): tilt faces by an angle relative to a pull direction.

    plane = pull direction (its normal; flip reverses it) and, for draftType 'fixed' (default), the fixed
    (neutral) plane. draftType 'parting': partingTool (plane / planar face / F5 object) is the neutral plane
    instead. sides 'one' (default) | 'two' (angle above, angle2 below the neutral plane) | 'symmetric' (angle on
    both sides): picked faces crossing the neutral plane are split along it and each side tilts away from it.
    angle in (-89°, 89°), not 0. tangentChain (default true): faces tangent to a picked face are drafted too.
    Pieces of a split face (Split Face) are drafted on their own.
    """
    from OCP.BRepBuilderAPI import BRepBuilderAPI_Copy
    from OCP.TopoDS import TopoDS
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    from .split_face import plane_sheet, section_pairs, split_shape_faces
    sides = (f.get("sides") or "one").lower()
    if sides not in ("one", "two", "symmetric"):
        raise FeatureError(f"Unknown draft sides '{sides}' (use one, two or symmetric)")
    dtype = (f.get("draftType") or "fixed").lower()
    if dtype not in ("fixed", "parting"):
        raise FeatureError(f"Unknown draft type '{dtype}' (use fixed or parting)")
    a1 = _angle(ctx, f.get("angle"), "Draft angle" if sides == "one" else "Angle 1")
    a2 = None
    if sides == "symmetric":
        a2 = a1
    elif sides == "two":
        a2 = _angle(ctx, f.get("angle2") if f.get("angle2") not in (None, "") else f.get("angle"), "Angle 2")
    if not _has_faces(f.get("faces")):
        raise FeatureError("Select the faces to draft")
    pull = resolve_plane(state, ctx, f.get("plane", "XY"))
    n = pull.normal * (-1 if f.get("flip") else 1)
    neutral = _neutral_plane(state, ctx, f, pull)
    gdir, gdir_neg = gp_Dir(*n), gp_Dir(*(-n))
    gpln = gp_Pln(gp_Pnt(*neutral.origin), gp_Dir(*neutral.normal))
    origin = np.array(neutral.origin, float)
    nn = np.array(n, float)
    tangent = f.get("tangentChain", True) is not False
    L = _model_size(state)
    for bid, faces in resolve_faces(state, f["faces"]).items():
        b = state.body(bid)
        if not tangent and any(_has_tangent_neighbour(b["shape"], fc, skip=faces) for fc in faces):
            # OCCT drafts the tangent neighbours anyway (and bends them into odd surfaces): say so instead
            raise FeatureError(f"Draft on {b['name']}: a picked face is tangent to a neighbouring face (e.g. a fillet) –"
                               " the whole tangent chain must be drafted: turn on Tangent chain, or draft before"
                               " filleting")
        # private copy: the draft edits edge flags and the split adds p-curves in place
        cp = BRepBuilderAPI_Copy(b["shape"].wrapped, True, False)
        shape = cq.Shape.cast(cp.Shape())
        own = []
        for fc in faces:
            mod = cp.Modified(fc.wrapped)
            own.append(cq.Face(TopoDS.Face_s(mod.First())) if mod.Size() else fc)
        if sides != "one":
            sheet = plane_sheet(neutral, L)
            split, pieces = split_shape_faces(shape, section_pairs(shape, own, sheet))
            if any(len(p) > 1 for p in pieces):
                shape = _single(split)
                if shape is None:
                    raise FeatureError(f"Draft on {b['name']}: the faces could not be split at the neutral plane")
                own = [g for grp in pieces for g in grp]
        jobs = []
        for fc in own:
            if sides == "one":
                jobs.append((fc, gdir, math.radians(a1), gpln))
                continue
            above = float((np.array(fc.Center().toTuple()) - origin) @ nn) >= 0
            jobs.append((fc, gdir, math.radians(a1), gpln) if above else (fc, gdir_neg, math.radians(a2), gpln))
        piece = _has_split_piece_neighbour(shape, own)
        _break_same_surface(shape, own)
        res, why, face_problem = _draft_once(shape, jobs, tangent)
        if res is None and piece and not face_problem:
            res = _draft_boolean(shape, jobs, L)
        if res is None:
            msg = f"Draft failed on {b['name']}: {why}"
            if not face_problem:
                mx = _max_draft(shape, jobs, tangent, key=_shape_key(b["shape"], faces) + (sides, dtype))
                biggest = max(abs(a1), abs(a2 or 0))
                msg += (f" – the angle is too steep for this geometry (max ≈ {math.floor(mx * 10) / 10:g}°)"
                        if mx and mx < biggest else " (faces next to fillets usually need the draft before the fillet)")
            raise FeatureError(msg)
        state.set_shape(b, res)


HANDLERS = {"shell": f_shell, "draft": f_draft}
