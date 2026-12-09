"""Press Pull / Offset Face and Delete Face.

Press Pull (`press_pull`, alias `offset_face`) is a true *offset face* ("Offset Face", SolidWorks /
Onshape "Move Face – offset"): the selected faces move along their normals and the neighbouring faces extend
or trim to meet them (OCCT `BRepOffset_MakeOffset` in Skin mode with `SetOffsetOnFace`, intersection joins).

- Curved faces (holes, bosses, spheres, tori) change radius; an offset that would collapse the face
  (|d| ≥ r) is an error that names the maximum.
- Fillets *tangent to* a selected face are removed first (`BRepAlgoAPI_Defeaturing`), the faces are offset,
  then the fillets are re-applied with their measured radius on the moved edges – so a filleted top face
  pulled up keeps its rounded edges. If that fails: "Adjacent fillet could not be re-applied".
- A selected fillet face changes the fillet radius (+d adds material: a convex fillet gets smaller,
  a concave one bigger).
- `offsetType: "extrude"` keeps the old behaviour: each face is extruded (planar) / thickened (curved) into a
  tool body that is joined / cut / made a new body with the checked F1 operations (`apply_operation`).

Every result is checked: one valid solid per body, the volume moves the right way (+d grows, −d shrinks),
a face pushed through the body is an error – never a silently deleted body.

Delete Face heals the body with `BRepAlgoAPI_Defeaturing` and fails when any selected face survives or the
body did not change.
"""
from __future__ import annotations

import math

import cadquery as cq
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing
from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape

from ..tessellate import face_info
from ..core.geom import _extrude_face
from ..core.ops import _fuse_all, _is_valid, _volume, apply_operation
from ..core.refs import resolve_faces
from ..core.state import FeatureError, _solids

TANGENT_COS = math.cos(math.radians(2.0))   # faces meeting within 2° along an edge are tangent (G1)
OFFSET_TOL = 1e-6


# --------------------------------------------------------------------------- small geometry helpers

def _vec(v):
    return cq.Vector(v.X(), v.Y(), v.Z())


def _normal_at(face, p):
    try:
        return face.normalAt(p).normalized()
    except Exception:  # noqa: BLE001
        return None


def _edge_face_map(shape):
    m = TopTools_IndexedDataMapOfShapeListOfShape()
    TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_EDGE, TopAbs_FACE, m)
    return m


def _neighbours(face, e2f):
    """[(edge, neighbour cq.Face)] across every edge of `face` (seam edges have no other face)."""
    out = []
    for e in face.Edges():
        idx = e2f.FindIndex(e.wrapped)
        if idx == 0:
            continue
        for g in e2f.FindFromIndex(idx):
            if not g.IsSame(face.wrapped):
                out.append((e, cq.Face(g)))
    return out


def _tangent_across(f1, f2, edge):
    """True when f1 and f2 meet tangentially (G1) at the middle of `edge`."""
    try:
        p = edge.positionAt(0.5)
    except Exception:  # noqa: BLE001
        return False
    n1, n2 = _normal_at(f1, p), _normal_at(f2, p)
    return n1 is not None and n2 is not None and abs(n1.dot(n2)) >= TANGENT_COS


def _surface(face):
    return BRepAdaptor_Surface(face.wrapped, True)


def _radius_info(face):
    """(kind, r, s) for a cylinder / sphere / torus face: r = (minor) radius, s = +1 when the face normal points
    away from the axis / centre (a boss, convex), −1 towards it (a hole, concave). None for other faces."""
    try:
        ad = _surface(face)
        t = ad.GetType()
        if t not in (GeomAbs_Cylinder, GeomAbs_Sphere, GeomAbs_Torus):
            return None
        # a point that really lies on the face (Center() of a full cylinder is on its axis)
        u0, u1, v0, v1 = ad.FirstUParameter(), ad.LastUParameter(), ad.FirstVParameter(), ad.LastVParameter()
        p = _vec(ad.Value(0.5 * (u0 + u1), 0.5 * (v0 + v1)))
        n = _normal_at(face, p)
        if n is None:
            return None
        if t == GeomAbs_Cylinder:
            c = ad.Cylinder()
            r = c.Radius()
            o, d = _vec(c.Axis().Location()), _vec(c.Axis().Direction()).normalized()
            q = p - o
            radial = q - d * q.dot(d)
            kind = "cylinder"
        elif t == GeomAbs_Sphere:
            s = ad.Sphere()
            r = s.Radius()
            radial = p - _vec(s.Location())
            kind = "sphere"
        else:
            tr = ad.Torus()
            r = tr.MinorRadius()
            o, d = _vec(tr.Axis().Location()), _vec(tr.Axis().Direction()).normalized()
            q = p - o
            ring = q - d * q.dot(d)
            if ring.Length < 1e-12:
                return None
            radial = p - (o + ring.normalized() * tr.MajorRadius())
            kind = "torus"
        if radial.Length < 1e-9:
            return None
        return kind, float(r), (1.0 if n.dot(radial.normalized()) > 0 else -1.0)
    except Exception:  # noqa: BLE001
        return None


def _is_plane(face):
    try:
        return _surface(face).GetType() == GeomAbs_Plane
    except Exception:  # noqa: BLE001
        return False


def _hist(maker, shp):
    """What `shp` became in `maker`'s result: Modified ∪ Generated, else itself (unless deleted)."""
    if maker is None:
        return [shp]
    out = []
    for getter in ("Modified", "Generated"):
        try:
            out += [cq.Shape.cast(x) for x in getattr(maker, getter)(shp.wrapped)]
        except Exception:  # noqa: BLE001
            pass
    if out:
        return out
    try:
        if maker.IsDeleted(shp.wrapped):
            return []
    except Exception:  # noqa: BLE001
        pass
    return [shp]


def _contains(shape, sub, kind="Faces"):
    return any(x.isSame(sub) for x in getattr(shape, kind)())


def _fmt(x):
    return f"{x:.4g}"


# --------------------------------------------------------------------------- blends (fillets)

def _blend(face, e2f):
    """If `face` is a fillet (cylinder / torus / sphere face tangent to exactly two non-round, non-opposite
    neighbours: its spring faces) return {"face", "r", "s", "springs"}, else None. `s` as in _radius_info."""
    info = _radius_info(face)
    if info is None:
        return None
    kind, r, s = info
    springs = []
    for e, g in _neighbours(face, e2f):
        if _tangent_across(face, g, e) and _radius_info(g) is None and not any(g.isSame(x) for x in springs):
            springs.append(g)
    if len(springs) != 2:
        return None
    # two parallel opposite walls (slot end, full round) are not a fillet that can be re-made
    n1, n2 = _normal_at(springs[0], springs[0].Center()), _normal_at(springs[1], springs[1].Center())
    if n1 is None or n2 is None or n1.dot(n2) < -0.999:
        return None
    return {"face": face, "kind": kind, "r": r, "s": s, "springs": springs}


def _adjacent_blends(faces, e2f):
    """Fillets tangent to any of `faces` (and not selected themselves)."""
    out = []
    for fc in faces:
        for e, g in _neighbours(fc, e2f):
            if any(g.isSame(x) for x in faces) or any(g.isSame(b["face"]) for b in out):
                continue
            if not _tangent_across(fc, g, e):
                continue
            bl = _blend(g, e2f)
            if bl is not None:
                out.append(bl)
    return out


# --------------------------------------------------------------------------- pre-checks

def _depth_below(body, face):
    """How far the body reaches behind the planar `face` (along −normal), in mm."""
    p = face.Center()
    n = _normal_at(face, p)
    if n is None:
        return None
    return max((p - v.Center()).dot(n) for v in body.Vertices())


def _check_offset_limits(body, faces, d):
    """Clear errors for offsets that would collapse a round face or push a flat face through the body."""
    for fc in faces:
        info = _radius_info(fc)
        if info is not None:
            kind, r, s = info
            if r + s * d <= 1e-5:
                if s < 0:
                    raise FeatureError(f"Offset {_fmt(d)} mm closes the hole (radius {_fmt(r)} mm): the maximum is "
                                       f"{_fmt(r)} mm – use Delete Face to fill it")
                raise FeatureError(f"Offset {_fmt(d)} mm is more than the {kind} radius {_fmt(r)} mm: the maximum "
                                   f"is −{_fmt(r)} mm")
        elif d < 0 and _is_plane(fc):
            depth = _depth_below(body, fc)
            if depth is not None and -d >= depth - 1e-6:
                raise FeatureError(f"Offset {_fmt(d)} mm pushes the face through the body (it is only "
                                   f"{_fmt(depth)} mm deep there)")


# --------------------------------------------------------------------------- the offset itself

def _as_solid(shape):
    """BRepOffset may return a closed shell (Skin mode on a solid): turn it into a solid."""
    if shape is None:
        return None
    sol = _solids(shape)
    if sol:
        return sol[0] if len(sol) == 1 else cq.Compound.makeCompound(sol)
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid
    from OCP.ShapeFix import ShapeFix_Solid
    out = []
    for sh in shape.Shells():
        try:
            ms = BRepBuilderAPI_MakeSolid(sh.wrapped)
            if not ms.IsDone():
                continue
            fx = ShapeFix_Solid(ms.Solid())
            fx.Perform()
            out += _solids(cq.Shape.cast(fx.Solid()))
        except Exception:  # noqa: BLE001
            continue
    if not out:
        return None
    return out[0] if len(out) == 1 else cq.Compound.makeCompound(out)


def _make_offset(shape, faces, d):
    """Offset `faces` of `shape` by d, all other faces fixed. Returns (maker, solid | None)."""
    from OCP.BRepOffset import BRepOffset_MakeOffset, BRepOffset_Skin
    from OCP.GeomAbs import GeomAbs_Intersection
    from OCP.TopoDS import TopoDS
    mo = BRepOffset_MakeOffset()
    try:
        mo.Initialize(shape.wrapped, 0.0, OFFSET_TOL, BRepOffset_Skin, False, False, GeomAbs_Intersection,
                      False, False)
        for fc in faces:
            mo.SetOffsetOnFace(TopoDS.Face_s(fc.wrapped), d)
        mo.MakeOffsetShape()
        if not mo.IsDone() or mo.Shape().IsNull():
            return mo, None
        return mo, _as_solid(cq.Shape.cast(mo.Shape()))
    except Exception:  # noqa: BLE001
        return mo, None


def _defeature(shape, faces):
    df = BRepAlgoAPI_Defeaturing()
    df.SetShape(shape.wrapped)
    for fc in faces:
        df.AddFaceToRemove(fc.wrapped)
    df.SetRunParallel(False)
    df.SetToFillHistory(True)
    try:
        df.Build()
        if not df.IsDone() or df.Shape().IsNull():
            return df, None
        return df, cq.Shape.cast(df.Shape())
    except Exception:  # noqa: BLE001
        return df, None


def _common_edges(fa_list, fb_list):
    out = []
    for fa in fa_list:
        for ea in fa.Edges():
            if any(ea.isSame(x) for x in out):
                continue
            if any(any(ea.isSame(eb) for eb in fb.Edges()) for fb in fb_list):
                out.append(ea)
    return out


def _refillet(shape, edge_radii):
    from OCP.BRepFilletAPI import BRepFilletAPI_MakeFillet
    from OCP.TopoDS import TopoDS
    solid = _solids(shape)
    if len(solid) != 1:
        return None
    mk = BRepFilletAPI_MakeFillet(solid[0].wrapped)
    for e, r in edge_radii:
        mk.Add(r, TopoDS.Edge_s(e.wrapped))
    try:
        mk.Build()
        if not mk.IsDone():
            return None
        res = _as_solid(cq.Shape.cast(mk.Shape()))
    except Exception:  # noqa: BLE001
        return None
    return res if res is not None and _is_valid(res) else None


_REFILLET_HINT = "suppress the fillet, use a smaller distance, or use Offset type: Extrude tool"


def _offset_body(body, faces, d):
    """True offset of `faces` (all on `body`) by d. Returns the new shape or raises FeatureError."""
    e2f = _edge_face_map(body)
    sel_blends, plain = [], []
    for fc in faces:
        bl = _blend(fc, e2f)
        if bl is not None:
            sel_blends.append(bl)
        else:
            plain.append(fc)
    _check_offset_limits(body, plain, d)
    adj = _adjacent_blends(plain, e2f) if plain else []
    # a selected fillet changes its radius (+d adds material: convex fillets get smaller, concave ones bigger)
    for bl in sel_blends:
        r_new = bl["r"] - bl["s"] * d
        if r_new <= 1e-4:
            raise FeatureError(f"Offset {_fmt(d)} mm removes the fillet (radius {_fmt(bl['r'])} mm): the maximum is "
                               f"{'+' if bl['s'] > 0 else '−'}{_fmt(bl['r'])} mm – use Delete Face to remove it")
        bl["r_new"] = r_new
    blends = sel_blends + adj
    if not blends:
        mo, res = _make_offset(body, plain, d)
        if res is not None and _is_valid(res):
            try:
                _check_moved(mo, plain, res)
                return res
            except FeatureError:
                pass
        # BRepOffset gave up (many loops in the face, e.g. text): exact prism when the walls are perpendicular
        fb = _prism_offset(body, plain, d)
        if fb is not None:
            return fb
        if res is None:
            raise FeatureError(_offset_fail_msg(plain, d))
        _check_moved(mo, plain, res)
        return res
    # 1) remove the fillets, 2) offset the plain faces, 3) re-apply the fillets on the moved edges
    df, base = _defeature(body, [bl["face"] for bl in blends])
    if base is None or any(_contains(base, bl["face"]) for bl in blends):
        raise FeatureError(f"Adjacent fillet could not be re-applied: it could not be removed before the offset – "
                           f"{_REFILLET_HINT}")
    mapped_plain = []
    for fc in plain:
        h = [x for x in _hist(df, fc) if _contains(base, x)]
        if not h:
            raise FeatureError(f"Adjacent fillet could not be re-applied: the selected face was lost while removing "
                               f"the fillet – {_REFILLET_HINT}")
        mapped_plain += h
    for bl in blends:
        bl["springs_def"] = [[x for x in _hist(df, s) if _contains(base, x)] for s in bl["springs"]]
    mo, res = None, base
    if mapped_plain:
        mo, res = _make_offset(base, mapped_plain, d)
        if res is None:
            raise FeatureError(_offset_fail_msg(plain, d))
        _check_moved(mo, mapped_plain, res)
    edge_radii = []
    for bl in blends:
        sides = []
        for lst in bl["springs_def"]:
            cur = []
            for s in lst:
                cur += _hist(mo, s)
            sides.append([x for x in cur if _contains(res, x)])
        edges = _common_edges(sides[0], sides[1])
        if not edges:
            raise FeatureError(f"Adjacent fillet could not be re-applied: its edge disappeared after the offset – "
                               f"{_REFILLET_HINT}")
        edge_radii += [(e, bl.get("r_new", bl["r"])) for e in edges]
    out = _refillet(res, edge_radii)
    if out is None:
        radii = ", ".join(sorted({_fmt(r) for _e, r in edge_radii}))
        raise FeatureError(f"Adjacent fillet could not be re-applied after the offset (radius {radii} mm) – "
                           f"{_REFILLET_HINT}")
    return out


def _wall_extent(face, wire, e2f, p0, n):
    """(up, down): how far the faces along `wire` (other than `face`) reach above / below the plane (p0, n)."""
    up = dn = 0.0
    for e in wire.Edges():
        idx = e2f.FindIndex(e.wrapped)
        if idx == 0:
            continue
        for g in e2f.FindFromIndex(idx):
            if g.IsSame(face.wrapped):
                continue
            for v in cq.Face(g).Vertices():
                h = (v.Center() - p0).dot(n)
                up, dn = max(up, h), max(dn, -h)
    return up, dn


def _walls_perpendicular(face, e2f, n):
    """True when every neighbour of the planar `face` meets it at a right angle (its walls run along n), so a
    prism of the face moves it exactly like an offset (the walls simply get longer / shorter)."""
    for e, g in _neighbours(face, e2f):
        try:
            p = e.positionAt(0.5)
        except Exception:  # noqa: BLE001
            return False
        ng = _normal_at(g, p)
        if ng is None or abs(ng.dot(n)) > 1e-6:
            return False
    return True


def _prism_offset(body, faces, d):
    """Exact offset for planar faces whose neighbours are all perpendicular walls (pockets, holes, text, bosses
    inside the face): fuse / cut a prism of the face. BRepOffset gives up on faces with many such loops.
    Inner loops are kept open only where the wall must simply extend (pockets when pulling out, bosses when
    pushing in); the others are filled so a shallow pocket / short boss is swallowed like in a real offset.
    Returns the new shape, or None when the faces are not of that kind."""
    e2f = _edge_face_map(body)
    tools = []
    tol = 1e-6
    for fc in faces:
        if not _is_plane(fc):
            return None
        p0 = fc.Center()
        n = _normal_at(fc, p0)
        if n is None or not _walls_perpendicular(fc, e2f, n):
            return None
        up, dn = _wall_extent(fc, fc.outerWire(), e2f, p0, n)
        if d > 0 and up > tol and d >= up - tol:
            raise FeatureError(f"Offset {_fmt(d)} mm lifts the face above the walls around it (they are only "
                               f"{_fmt(up)} mm high) – use Offset type: Extrude tool")
        if d < 0 and dn > tol and -d >= dn - tol:
            raise FeatureError(f"Offset {_fmt(d)} mm pushes the face through the body (it is only "
                               f"{_fmt(dn)} mm deep there)")
        holes = []
        for w in fc.innerWires():
            wu, wd = _wall_extent(fc, w, e2f, p0, n)
            # keep the loop open while its walls are longer than the move (they just extend / shorten);
            # a shallower pocket (pushing in) or lower boss (pulling out) is swallowed by the moved face
            if (d > 0 and (wd > wu or wu > d + tol)) or (d < 0 and (wu >= wd or wd > -d + tol)):
                holes.append(w)
        try:
            tf = cq.Face.makeFromWires(fc.outerWire(), holes)
            tools.append(_extrude_face(tf.translate(n * min(d, 0.0)), n * abs(d)))
        except Exception:  # noqa: BLE001
            return None
    try:
        res = body.fuse(*tools, tol=1e-5) if d > 0 else body.cut(*tools, tol=1e-5)
        res = res.clean()
    except Exception:  # noqa: BLE001
        return None
    sol = _solids(res)
    if not sol:
        raise FeatureError(f"Offset {_fmt(d)} mm would remove the whole body")
    return sol[0] if len(sol) == 1 else cq.Compound.makeCompound(sol)


def _offset_fail_msg(faces, d):
    kinds = "/".join(sorted({fc.geomType().lower() for fc in faces})) or "selected"
    return (f"Offset face failed: the neighbouring faces cannot be extended to meet the {kinds} "
            f"face{'s' if len(faces) > 1 else ''} moved by {_fmt(d)} mm – try a smaller distance, or Offset type: "
            f"Extrude tool")


def _check_moved(mo, faces, res):
    """Every offset face must still exist in the result."""
    for fc in faces:
        if not any(_contains(res, x) for x in _hist(mo, fc)):
            raise FeatureError("Offset face failed: a selected face vanished from the result – the distance is too "
                               "large for the surrounding geometry")


# --------------------------------------------------------------------------- the extrude-tool type

def _face_tool(fc, d, overlap=True):
    try:
        if fc.geomType() == "PLANE":
            nv = cq.Vector(*face_info(fc.wrapped)["n"])
            # join / cut: overlap the body by 1 µm – a tool face lying exactly on the body face (with holes / text
            # in it) makes OCCT's boolean fail. A new body gets the exact prism.
            eps = 1e-3 if overlap else 0.0
            if d > 0:
                return _extrude_face(fc.translate(nv * -eps), nv * (d + eps))
            return _extrude_face(fc.translate(nv * d), nv * (-d + eps))
        return fc.thicken(d)
    except Exception as exc:  # noqa: BLE001
        raise FeatureError(f"Could not extrude a {fc.geomType().lower()} face: {exc}") from exc


def _press_pull_extrude(state, f, sel, d, op):
    """offsetType 'extrude': every face becomes a prism (planar) / thickened face (curved) tool body that is
    joined / cut through the checked F1 operations, or kept as a new body."""
    per_body = {}
    for bid, faces in sel.items():
        if op != "new":
            _check_offset_limits(state.body(bid)["shape"], [fc for fc in faces if _radius_info(fc)], d)
        tools = []
        for fc in faces:
            t = _face_tool(fc, d, overlap=op != "new")
            if not _solids(t):
                raise FeatureError("Face extrusion produced no solid")
            tools.append(t)
        per_body[bid] = _fuse_all(tools)
    tool = _fuse_all(list(per_body.values()))
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": list(sel.keys())}
    if op == "new":
        apply_operation(state, tool, "new", None, f["id"])
        return
    for bid, t in per_body.items():
        apply_operation(state, t, op, [bid], f["id"])


# --------------------------------------------------------------------------- handlers

def f_press_pull(state, ctx, f):
    """Press Pull / Offset Face: move body faces along their normals. distance > 0 adds material
    (the face moves outward), < 0 removes it."""
    d = ctx.ev(f.get("distance"), 1)
    if not math.isfinite(d):
        raise FeatureError("Distance must be a number")
    if abs(d) < 1e-9:
        raise FeatureError("Distance is zero")
    otype = (f.get("offsetType") or "auto").lower()
    if otype not in ("auto", "offset", "extrude", "modify", "automatic"):
        raise FeatureError(f"Unknown offset type '{otype}' (use automatic / modify / offset / extrude)")
    op = (f.get("operation") or "").lower()
    if op not in ("", "auto", "join", "cut", "new"):
        raise FeatureError("Press Pull operation must be auto, join, cut or new")
    sel = resolve_faces(state, f.get("faces") or {})
    if otype in ("modify", "automatic") and op in ("", "auto"):
        if _modify_existing(state, ctx, f, sel, d, otype == "modify"):
            return
    elif otype == "modify":
        raise FeatureError("Modify existing feature works with operation Auto only")
    if otype == "extrude" or op == "new":
        if op in ("", "auto"):
            op = "join" if d > 0 else "cut"
        _press_pull_extrude(state, f, sel, d, op)
        return
    if (op == "join" and d < 0) or (op == "cut" and d > 0):
        raise FeatureError(f"Operation {op.title()} needs a {'positive' if op == 'join' else 'negative'} distance "
                           f"(+ moves the face outward and adds material)")
    affected, deltas = [], []
    for bid, faces in sel.items():
        b = state.body(bid)
        v0 = _volume(b["shape"])
        res = _offset_body(b["shape"], faces, d)
        if res is None or not _solids(res):
            raise FeatureError(f"This would remove the whole body {b['name']}")
        if not _is_valid(res):
            raise FeatureError("Offset face produced an invalid solid – try a smaller distance, or Offset type: "
                               "Extrude tool")
        v1 = _volume(res)
        eps = max(1e-7, 1e-9 * max(v0, v1))
        if (d > 0 and v1 <= v0 + eps) or (d < 0 and v1 >= v0 - eps):
            raise FeatureError(f"Offset face failed: the body {'did not grow' if d > 0 else 'did not shrink'} "
                               f"({_fmt(v0)} → {_fmt(v1)} mm³) – the geometry kernel could not move the face")
        deltas.append(_delta_tool(b["shape"], res, d, v1 - v0))
        parts = state.set_shape_split(b, res)
        affected += [x["id"] for x in parts]
        if len(parts) > 1:
            state.warnings.append(f"Press Pull split {b['name']} into {len(parts)} bodies")
    # the material added / removed, when the offset only added (+d) or only removed (−d): it is drawn as the
    # preview tool and lets Pattern / Mirror re-apply the offset. Otherwise (re-made fillets) no tool body.
    tool, op = None, None
    if deltas and all(x is not None for x in deltas):
        tool, op = _fuse_all(deltas), ("join" if d > 0 else "cut")
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": list(sel.keys()), "affected": affected}


def _modify_existing(state, ctx, f, sel, d, strict):
    """Offset type Modify Existing Feature (`strict`) / Automatic: change the parameter of the feature that made
    each face (press_pull_modify.py). Returns True when done; False (Automatic) = the faces do not map to a
    feature parameter, make a new offset instead (the reason goes into the status)."""
    from . import press_pull_modify as pm
    try:
        edits, idx = pm.plan_edits(state, ctx, f, sel, d)
    except pm.NotMappable as exc:
        if strict:
            raise FeatureError(f"Modify existing feature: {exc} – use Offset type New offset") from None
        state.status_info = {"offsetResolved": "offset", "modifyReason": str(exc)}
        _add_info(state, f"New offset: {exc}")
        return False
    affected = pm.apply_modify(state, ctx, f, edits, idx)
    if not affected:
        raise FeatureError(f"Modify existing feature ({pm.describe(edits)}) changed nothing")
    state.tools[f["id"]] = {"shape": None, "op": None, "targets": list(sel.keys()), "affected": affected}
    state.status_info = {"offsetResolved": "modify", "modify": pm.public(edits)}
    _add_info(state, f"Modifies {pm.describe(edits)}")
    return True


def _add_info(state, text):
    """Blue status note (dialog): kept next to the 'followed by name' note of a re-found reference."""
    info = state.status_info if isinstance(getattr(state, "status_info", None), dict) else {}
    if getattr(state, "refound", None):
        n = sum(len(v) for v in state.refound.values())
        text = f"{n} reference{'s' if n > 1 else ''} followed by name after the geometry moved; {text}"
    info["info"] = text
    state.status_info = info


def _delta_tool(before, after, d, dv):
    """after − before (+d) or before − after (−d) when that one boolean explains the whole volume change."""
    try:
        delta = after.cut(before) if d > 0 else before.cut(after)
        sol = _solids(delta)
        if not sol:
            return None
        if abs(_volume(delta) - abs(dv)) > max(1e-6, 1e-6 * abs(dv)):
            return None
        return sol[0] if len(sol) == 1 else cq.Compound.makeCompound(sol)
    except Exception:  # noqa: BLE001
        return None


def _deleted(df, fc):
    """Defeaturing history says `fc` is gone (True when the history is unavailable: the result check decides)."""
    try:
        return bool(df.IsDeleted(fc.wrapped)) or not df.HasDeleted()
    except Exception:  # noqa: BLE001
        return True


def _flipped_faces(df, before, after, removed):
    """Faces of `before` (not removed) whose healed version faces the other way: the defeaturing turned material
    into a void (or the reverse), e.g. deleting only the top of a boss turns the boss into a through hole. A real
    heal only extends / trims the neighbours, so every kept surface keeps its outward side."""
    out = []
    res_faces = after.Faces()      # oriented as they sit in the result solid (history faces may not be)
    for fc in before.Faces():
        if any(fc.isSame(r) for r in removed):
            continue
        try:
            hist = list(df.Modified(fc.wrapped))
        except Exception:  # noqa: BLE001
            continue
        mods = [g for g in res_faces if any(g.wrapped.IsSame(x) for x in hist)]
        for m in mods:
            try:
                p = m.Center() if m.geomType() == "PLANE" else m.positionAt(0.5, 0.5)
                n_new = m.normalAt(p)
                n_old = fc.normalAt(p)
            except Exception:  # noqa: BLE001
                continue
            if n_new.dot(n_old) < -0.5:
                out.append(fc)
                break
    return out


_BOSS_TYPES = {"extrude", "revolve", "sweep", "loft", "rib", "box", "cylinder", "sphere", "cone", "torus", "thicken"}


def _partial_boss(state, b, faces):
    """Stage 3 provenance check: a selected face made by a feature that *added* material (a join extrude /
    primitive / ... : a boss) while a neighbouring face of that same feature stays unselected – e.g. only the
    top of a boss. Defeaturing cannot heal that (the boss would turn into a hole or the walls run off);
    asks for every face of the boss. Returns (feature dict, [unselected neighbour faces]) or None."""
    from ..core import naming
    feats = getattr(state, "feature_list", None) or []
    by_id = {g.get("id"): g for g in feats if g.get("id")}
    e2f = _edge_face_map(b["shape"])
    for fc in faces:
        roots = {naming.root(t) for t in naming.face_tags(b, fc) if "@" not in t}
        if len(roots) != 1:
            continue          # unnamed, a copy, or merged with faces of other features
        fid = next(iter(roots))
        F = by_id.get(fid)
        if F is None or F.get("type") not in _BOSS_TYPES:
            continue
        # the resolved operation (extrude 'auto' -> join / cut / new) when the feature registered a tool entry
        op = ((getattr(state, "tools", None) or {}).get(fid) or {}).get("op")
        op = str(op or F.get("operation") or ("join" if F.get("type") == "rib" else "new")).lower()
        if op != "join":
            continue
        rest = []
        for _e, g in _neighbours(fc, e2f):
            if any(g.isSame(x) for x in faces) or any(g.isSame(x) for x in rest):
                continue
            if any(naming.root(t) == fid and "@" not in t for t in naming.face_tags(b, g)):
                rest.append(g)
        if rest:
            return F, rest
    return None


def f_delete_face(state, ctx, f):
    """Remove faces and heal the body (defeaturing): delete holes, fillets, bosses..."""
    sel = resolve_faces(state, f.get("faces") or {})
    for bid, faces in sel.items():
        b = state.body(bid)
        part = _partial_boss(state, b, faces)
        if part is not None:
            F, rest = part
            name = F.get("name") or F.get("id")
            k = len(rest)
            raise FeatureError(f"Only part of the boss made by {name} is selected: deleting it alone cannot be "
                               f"healed (the boss would turn into a hole). Select all faces of the boss – every "
                               f"face, including its {k} unselected neighbouring face{'s' if k > 1 else ''} "
                               f"(sides / top) – or suppress {name} instead")
        v0, n0 = _volume(b["shape"]), len(b["shape"].Faces())
        df, res = _defeature(b["shape"], faces)
        if res is None:
            raise FeatureError("Delete face failed – the surrounding faces cannot be extended to close the gap")
        res_solids = _solids(res)
        if not res_solids:
            raise FeatureError("Delete face produced no solid")
        survivors = [fc for fc in faces if not _deleted(df, fc) or _contains(res, fc)]
        unchanged = len(res.Faces()) == n0 and abs(_volume(res) - v0) <= max(1e-7, 1e-9 * v0)
        if survivors or unchanged:
            k = len(survivors) or len(faces)
            raise FeatureError(f"Could not delete {k} face{'s' if k > 1 else ''}: the neighbouring faces cannot be "
                               f"extended to close the gap. Select all faces of the feature (e.g. a boss side and its "
                               f"top), or use Split Body / an Extrude cut instead")
        flipped = _flipped_faces(df, b["shape"], res, faces)
        if flipped:
            raise FeatureError("Delete face would turn the feature inside out (e.g. a boss into a hole): the faces "
                               "around the gap cannot close it on their own. Select every face of the feature "
                               "(a boss: its side and its top), or use an Extrude cut / Split Body instead")
        res = res_solids[0] if len(res_solids) == 1 else cq.Compound.makeCompound(res_solids)
        if not _is_valid(res):
            raise FeatureError("Delete face produced an invalid solid – the gap could not be healed cleanly")
        # healing only fills / trims inside the old envelope: a neighbour extended out past it is a wrong heal
        b0, b1 = b["shape"].BoundingBox(), res.BoundingBox()
        tol = max(1e-3, 1e-4 * b0.DiagonalLength)
        if (b1.xmin < b0.xmin - tol or b1.ymin < b0.ymin - tol or b1.zmin < b0.zmin - tol
                or b1.xmax > b0.xmax + tol or b1.ymax > b0.ymax + tol or b1.zmax > b0.zmax + tol):
            raise FeatureError("Delete face would extend the neighbouring faces beyond the body: select every face "
                               "of the feature (e.g. a boss side and its top), or use an Extrude cut / Split Body")
        state.set_shape_split(b, res)


HANDLERS = {"press_pull": f_press_pull, "offset_face": f_press_pull, "delete_face": f_delete_face}
