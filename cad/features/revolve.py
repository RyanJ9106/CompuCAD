"""Revolve.

Feature fields
  sketch, profiles   sketch regions ("auto" | "all" | [samples]); "none" = only the body faces
  faces              planar body faces as profiles: {"items": [{p, n, ...}]}
  axis               axis spec (core/refs._axis_from_spec); null / "" -> "Select an axis".
                     A missing key keeps the legacy default "Y" (the sketch V axis).
  projectAxis        "Project axis". Unset: a tilted axis is projected onto the profile plane, an axis
                     parallel to the plane (offset from it) is kept. true: always project. false: a tilted
                     axis is an error. An axis normal to the profile plane is always an error.
  extent             "angle" (default) | "full" | "to"
  direction          "one" (default) | "two" | "symmetric"   (legacy: symmetric: true)
  angle, angle2      degrees. One side: 0 < |angle| <= 360. Two sides: angle forward, angle2 backward
                     (both >= 0, sum <= 360). Symmetric: angle is the total, centred on the profile.
  toObject           extent "to" ("To Object"): F5 object ref {kind: face|plane|body|vertex, ...}.
                     * a vertex, or a plane / flat face that contains the axis: the revolve ends where the
                       profile plane reaches it (a flat face: the half of the plane the face is on);
                     * any other face, plane or a body: the revolution is split by the target and the piece
                       that starts at the profile is kept, so the end takes the target's shape. A face that does
                       not cut the whole revolution is extended to its full surface (a plane to infinity).
                     Errors: nothing to reach, a target that stops only part of the profile, the profile
                     already inside the target body.
  toFace             legacy extent "to" target (plane spec): revolve until the profile centroid reaches it
  flip               reverse the direction. For extent "to" with toObject the direction is automatic (the
                     shorter way round to the target) and flip true takes the other (long) way.

Direction of an axis picked on a body (an edge or a cylinder / cone face) does not depend on how the edge
happens to be oriented: it is chosen so a positive angle turns the profile towards the front of its plane
(the sketch normal / the face's outward normal), the same way for every rebuild.
"""
from __future__ import annotations

import math

import cadquery as cq

from ..core import naming
from ..core.ops import _fuse_all, apply_operation, self_intersects
from ..core.profiles import _faces_from_profiles
from ..core.refs import _axis_from_spec, resolve_faces, resolve_plane
from ..core.state import FeatureError
from ..tessellate import face_info

_EPS_DIR = 1e-7


def _profiles(state, f):
    """[(face, plane point cq.Vector, unit plane normal cq.Vector)] from sketch regions and / or planar body faces."""
    out = []
    has_faces = bool(f.get("faces") and (f["faces"].get("items") or f["faces"].get("selector")))
    prof = f.get("profiles", "auto")
    if f.get("sketch") and prof != "none" and (isinstance(prof, list) or not has_faces):
        faces, plane = _faces_from_profiles(state, f["sketch"], prof)
        out += [(fc, cq.Vector(*plane.origin), cq.Vector(*plane.normal).normalized()) for fc in faces]
    if has_faces:
        for _bid, fl in resolve_faces(state, f["faces"]).items():
            for fc in fl:
                if fc.geomType() != "PLANE":
                    raise FeatureError("Only flat body faces can be revolved")
                fi = face_info(fc.wrapped)
                out.append((fc, fc.Center(), cq.Vector(*fi["n"]).normalized()))
    if not out:
        raise FeatureError("Select a profile (a sketch region or a flat body face) to revolve")
    return out


def _axis_in_plane(o, d, p0, n, project):
    """Axis (o, d) brought into the profile plane (p0, n). Raises for an axis normal to the plane.

    project None (default): a tilted axis is projected onto the plane, an axis parallel to the plane but
    offset from it (e.g. a body edge) is kept - that is a well-defined revolution about the picked line.
    project True: always project into the plane. project False: never project; a tilted axis is an error.
    """
    d = d.normalized()
    dn = d.dot(n)
    if 1 - abs(dn) < 1e-6:
        raise FeatureError("The revolve axis is perpendicular to the profile plane – pick an axis that lies "
                           "in the sketch plane (e.g. the sketch H or V axis)")
    off = (o - p0).dot(n)
    if abs(dn) <= _EPS_DIR and (abs(off) <= 1e-6 or project is not True):
        return o, d       # in the plane, or parallel to it (a true offset revolution)
    if project is False:
        raise FeatureError("The revolve axis does not lie in the profile plane – enable Project axis "
                           "or pick an axis in the sketch plane")
    return o - n * off, (d - n * dn).normalized()


def _side_range(face, o, d, n):
    """(min, max) signed in-plane distance of the profile boundary from the axis line."""
    side = d.cross(n)          # in the plane, perpendicular to the axis
    vals = []
    for e in face.Edges():
        for k in range(33):
            vals.append((e.positionAt(k / 32) - o).dot(side))
    return min(vals), max(vals)


def _check_not_crossing(face, o, d, n, size):
    lo, hi = _side_range(face, o, d, n)
    tol = max(1e-6, 1e-7 * size)
    if lo < -tol and hi > tol:
        raise FeatureError("The profile crosses the revolve axis – keep the profile on one side of the axis "
                           "(it may touch it)")


def _num(ctx, v, default, name="Angle"):
    a = ctx.ev(v, default) if v not in (None, "") else default
    try:
        a = float(a)
    except (TypeError, ValueError):
        raise FeatureError(f"{name} must be a number") from None
    if not math.isfinite(a):
        raise FeatureError(f"{name} must be a number")
    return a


def _rot_point(p, o, d, deg):
    """p rotated about the axis (o, d) by `deg` (right-hand rule)."""
    t = math.radians(deg)
    r = p - o
    par = d * r.dot(d)
    perp = r - par
    w = d.cross(perp)
    return o + par + perp * math.cos(t) + w * math.sin(t)


def _angle_to(state, ctx, f, centroid, o, d, sign):
    """Revolve angle (degrees in (0, 360], measured along `sign`) at which the profile centroid reaches the
    `toFace` plane. A plane through the axis is reached twice: the side nearest the picked face point wins."""
    spec = f.get("toFace")
    if not spec:
        raise FeatureError("Select the face, plane, body or vertex to revolve up to")
    pl = resolve_plane(state, ctx, spec)
    pt, nt = cq.Vector(*pl.origin), cq.Vector(*pl.normal)
    r = centroid - o
    par = d * r.dot(d)
    perp = r - par
    if perp.Length < 1e-9:
        raise FeatureError("The profile centre is on the revolve axis – cannot measure an angle to the target")
    w = d.cross(perp)
    # g(t) = A cos t + B sin t + C is zero where the rotated centroid lies on the target plane
    A, B, C = perp.dot(nt), w.dot(nt), (o + par - pt).dot(nt)
    R = math.hypot(A, B)
    if R < 1e-9 or abs(C) > R * (1 + 1e-9):
        raise FeatureError("Revolving the profile about this axis never reaches the target face / plane")
    phi = math.atan2(B, A)
    base = math.acos(max(-1.0, min(1.0, -C / R)))
    sols = []
    for t in (phi + base, phi - base):
        deg = (math.degrees(t) * sign) % 360.0
        if 1e-6 < deg <= 360.0:
            sols.append(deg)
    if not sols:
        raise FeatureError("The profile already lies on the target – pick another face or plane")
    hint = spec.get("point") if isinstance(spec, dict) else None
    if hint is not None and len(sols) > 1:
        hp = cq.Vector(*hint)
        return min(sols, key=lambda a: ((_rot_point(centroid, o, d, a * sign) - hp).Length, a))
    return min(sols)


def revolve_span(state, ctx, f, centroid=None, o=None, d=None):
    """(start angle, sweep angle) in degrees, validated. Positive = right-hand rule about the axis."""
    extent = f.get("extent") or "angle"
    direction = f.get("direction") or ("symmetric" if f.get("symmetric") else "one")
    sign = -1.0 if f.get("flip") else 1.0
    if extent == "full":
        return 0.0, 360.0
    if extent == "to":
        return 0.0, sign * _angle_to(state, ctx, f, centroid, o, d, sign)
    if extent != "angle":
        raise FeatureError(f"Unknown revolve extent '{extent}' (use angle, full or to)")
    a1 = _num(ctx, f.get("angle"), 360.0)
    if direction == "two":
        a2 = _num(ctx, f.get("angle2"), a1, "Angle 2")
        if a1 < 0 or a2 < 0:
            raise FeatureError("Two-sided revolve: both angles must be ≥ 0 (use Flip to swap the sides)")
        total = a1 + a2
        if total <= 1e-9:
            raise FeatureError("Two-sided revolve: both angles are zero")
        if total > 360 + 1e-9:
            raise FeatureError(f"Two-sided revolve: the angles add up to {total:g}° – at most 360° in total")
        return -sign * a2, sign * total
    if direction not in ("one", "symmetric"):
        raise FeatureError(f"Unknown revolve direction '{direction}' (use one, two or symmetric)")
    if abs(a1) <= 1e-9:
        raise FeatureError("Angle must be between 0 and 360° (got 0)")
    if abs(a1) > 360 + 1e-9:
        raise FeatureError(f"Angle must be between 0 and 360° (got {a1:g}) – use 360 or Full for a full revolve")
    if direction == "symmetric":
        return -sign * a1 / 2, sign * a1
    return 0.0, sign * a1


def _handle_frame(cen, o, d):
    """Frame of the dialog's angle handle (JSON): ring centre on the axis level with the profile centroid,
    unit axis (positive angle = right-hand rule), unit reference direction towards the centroid, radius."""
    foot = o + d * (cen - o).dot(d)
    ref = cen - foot
    r = ref.Length
    ref = ref * (1.0 / r) if r > 1e-9 else cq.Vector(0, 0, 0)
    rnd = lambda v: [round(v.x, 6), round(v.y, 6), round(v.z, 6)]
    return {"kind": "revolve", "origin": rnd(foot), "axis": rnd(d), "ref": rnd(ref), "radius": round(r, 6)}


# --------------------------------------------------------------------------- To Object

def _resolve_object(state, ctx, obj):
    """F5 object ref -> (kind, data): ("vertex", point) | ("plane", (point, unit normal, face|None))
    | ("face", face) | ("body", shape)."""
    if not isinstance(obj, dict) or not obj.get("kind"):
        raise FeatureError("Select the face, plane, body or vertex to revolve up to")
    kind = obj["kind"]
    if kind == "vertex":
        p = obj.get("p")
        if not isinstance(p, (list, tuple)) or len(p) != 3:
            raise FeatureError("Bad vertex reference for the revolve target")
        return "vertex", cq.Vector(*[float(ctx.ev(v, 0)) for v in p])
    if kind == "plane":
        spec = obj.get("name") or {"ref": "plane", "id": obj.get("id")}
        pl = resolve_plane(state, ctx, spec)
        return "plane", (cq.Vector(*pl.origin), cq.Vector(*pl.normal).normalized(), None)
    if kind == "body":
        return "body", state.body(obj.get("body")).get("shape")
    if kind == "face":
        item = {k: v for k, v in obj.items() if k != "kind"}
        for _bid, fl in resolve_faces(state, {"items": [item]}, "toObject").items():
            fc = fl[0]
            if fc.geomType() == "PLANE":
                return "plane", (fc.Center(), cq.Vector(*face_info(fc.wrapped)["n"]).normalized(), fc)
            return "face", fc
        raise FeatureError("Face reference lost: the revolve target face was not found")
    raise FeatureError(f"Unknown revolve target kind '{kind}'")


def _perp(v, d):
    return v - d * v.dot(d)


def _signed_angle(a, b, d):
    """Angle (degrees, [0, 360)) turning a onto b about d (right-hand rule); a, b perpendicular to d."""
    return math.degrees(math.atan2(d.dot(a.cross(b)), a.dot(b))) % 360.0


def _half_plane_angles(cen, o, d, target_dirs, sign):
    """Angles (degrees in (0, 360), along `sign`) at which the profile half-plane (axis -> centroid) reaches
    one of the half-planes axis -> target_dirs."""
    r = _perp(cen - o, d)
    if r.Length < 1e-9:
        raise FeatureError("The profile centre is on the revolve axis – cannot measure an angle to the target")
    out = []
    for t in target_dirs:
        a = _signed_angle(r, t, d)
        a = a if sign > 0 else (360.0 - a) % 360.0
        if a > 1e-6:
            out.append(a)
    return out


def _axial_target(kind, data, o, d, size):
    """Half-plane directions for an angle-type target (a vertex, or a plane containing the axis), else None."""
    tol = max(1e-4, 1e-7 * size)
    if kind == "vertex":
        t = _perp(data - o, d)
        if t.Length <= tol:
            raise FeatureError("The target vertex lies on the revolve axis – pick another vertex")
        return [t.normalized()]
    if kind == "plane":
        pt, n, face = data
        if abs(n.dot(d)) > 1e-6 or abs((o - pt).dot(n)) > tol:
            return None                       # not through the axis: split by it
        w = d.cross(n).normalized()           # in the plane, perpendicular to the axis
        if face is not None:                  # a flat face: the side of the axis the face is on
            side = _perp(face.Center() - o, d)
            if side.Length > tol:
                return [w if side.dot(w) > 0 else -w]
        return [w, -w]
    return None


def _interior_point(face, o, d):
    """A point inside the profile face, away from the axis (largest triangle area x radius)."""
    vs, tris = face.tessellate(1e-3 * max(1.0, face.BoundingBox().DiagonalLength), 0.5)
    best = None
    for a, b, c in tris:
        pa, pb, pc = vs[a], vs[b], vs[c]
        area = (pb - pa).cross(pc - pa).Length
        m = (pa + pb + pc) * (1.0 / 3)
        score = area * _perp(m - o, d).Length
        if best is None or score > best[0]:
            best = (score, m)
    return face.Center() if best is None else best[1]


def _extended(face, L):
    """The face's whole underlying surface (infinite directions clamped to +-L), or None."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    try:
        surf = BRep_Tool.Surface_s(face.wrapped)
        u0, u1, v0, v1 = surf.Bounds()
        mk = BRepBuilderAPI_MakeFace(surf, *(max(-L, min(L, x)) for x in (u0, u1, v0, v1)), 1e-6)
        return cq.Face(mk.Face()) if mk.IsDone() else None
    except Exception:  # noqa: BLE001
        return None


def _big_plane(pt, n, L):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeFace
    from OCP.gp import gp_Dir, gp_Pln, gp_Pnt
    pln = gp_Pln(gp_Pnt(pt.x, pt.y, pt.z), gp_Dir(n.x, n.y, n.z))
    return cq.Face(BRepBuilderAPI_MakeFace(pln, -L, L, -L, L).Face())


def _classify(solid, p):
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.gp import gp_Pnt
    return BRepClass3d_SolidClassifier(solid.wrapped, gp_Pnt(p.x, p.y, p.z), 1e-7).State()


def _split_keep(rev, tool, probe):
    """Split `rev` by `tool`; the solid piece containing `probe`, or None."""
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.TopAbs import TopAbs_IN
    from OCP.TopTools import TopTools_ListOfShape
    sp = BRepAlgoAPI_Splitter()
    a, t = TopTools_ListOfShape(), TopTools_ListOfShape()
    a.Append(rev.wrapped)
    t.Append(tool.wrapped)
    sp.SetArguments(a)
    sp.SetTools(t)
    sp.Build()
    if not sp.IsDone():
        return None
    for s in cq.Shape.cast(sp.Shape()).Solids():
        if _classify(s, probe) == TopAbs_IN:
            return s
    return None


def _revolve_face(face, o, d, sweep):
    try:
        s = cq.Solid.revolve(face.outerWire(), face.innerWires(), sweep, o, o + d)
    except Exception:  # noqa: BLE001
        raise FeatureError("Revolve failed – the geometry kernel could not revolve this profile "
                           "(check that it does not cross the axis)") from None
    if s is None or abs(s.Volume()) <= 1e-9:
        raise FeatureError("Revolve produced no volume – the axis must lie in the profile plane")
    return s


_SPLIT_SWEEP = 359.5     # degrees revolved before splitting by the target (a full turn has no start face)


def _profile_samples(face, cap=48):
    """Points spread over the profile face (tessellation triangle centroids, at most `cap`)."""
    vs, tris = face.tessellate(1e-3 * max(1.0, face.BoundingBox().DiagonalLength), 0.5)
    pts = [(vs[a] + vs[b] + vs[c]) * (1.0 / 3) for a, b, c in tris]
    step = max(1, len(pts) // cap)
    return pts[::step] or [face.Center()]


def _terminates(piece, face, o, d, sign):
    """True when the kept piece stops before the end of the trial revolution for the whole profile: no sample of
    the profile, turned to just before the trial end, lies inside it (the To object must bound the
    whole profile)."""
    from OCP.TopAbs import TopAbs_IN
    end = sign * (_SPLIT_SWEEP - 0.25)
    return all(_classify(piece, _rot_point(q, o, d, end)) != TopAbs_IN for q in _profile_samples(face))


def _revolve_split(prepared, kind, data, sign, size):
    """[(solid, kept fraction of the revolution)] for a face / plane / body target along `sign`; None when
    the target is never reached, "inside" when the profile starts inside the target body, "partial" when it
    stops only part of the profile (the rest would turn on past it)."""
    from OCP.TopAbs import TopAbs_OUT
    out = []
    for face, o, d in prepared:
        rev = _revolve_face(face, o, d, sign * _SPLIT_SWEEP)
        whole = abs(rev.Volume())
        L = 4.0 * (rev.BoundingBox().DiagonalLength + size)
        p = _interior_point(face, o, d)
        rp = _perp(p - o, d).Length
        nudge = math.degrees(max(1e-3, 1e-4 * size) / max(rp, 1e-9))
        probe = _rot_point(p, o, d, sign * min(nudge, 0.2))
        if kind == "body":
            if data is None:
                raise FeatureError("The target body has no shape")
            if _classify(data, probe) != TopAbs_OUT:
                return "inside"
            tools = [data]
        elif kind == "plane":
            pt, n, fc = data
            tools = ([fc] if fc is not None else []) + [_big_plane(pt, n, L)]
        else:
            ext = _extended(data, L)
            tools = [data] + ([ext] if ext is not None else [])
        kept, partial = None, False
        for tool in tools:
            piece = _split_keep(rev, tool, probe)
            if piece is not None and abs(piece.Volume()) < whole * (1 - 1e-4):
                if _terminates(piece, face, o, d, sign):
                    kept = piece
                    break
                partial = True
        if kept is None:
            return "partial" if partial else None
        out.append((kept, abs(kept.Volume()) / whole))
    return out


def _revolve_to_object(state, ctx, f, prepared, cen, size):
    """(solids, signed swept angle in degrees, approximate for split targets, resolved sign).

    Direction: the shorter way round to the target (chosen automatically for To Object); `flip` true
    takes the other way (the long way round). A target that is only reached one way is taken that way
    unflipped; flipped it errors."""
    kind, data = _resolve_object(state, ctx, f.get("toObject"))
    o, d = prepared[0][1], prepared[0][2]
    flip = bool(f.get("flip"))
    dirs = _axial_target(kind, data, o, d, size)
    if dirs is not None:
        best = {}
        for sg in (1.0, -1.0):
            angs = _half_plane_angles(cen, o, d, dirs, sg)
            if angs:
                best[sg] = min(angs)
        if not best:
            raise FeatureError("The profile already lies on the target – pick another face, plane or vertex")
        auto = min(best, key=lambda sg: (best[sg], -sg))
        sg = -auto if flip else auto
        if sg not in best:
            raise FeatureError("The target is only reached the other way round – untick Flip")
        a = best[sg]
        return [_revolve_face(face, oo, dd, sg * a) for face, oo, dd in prepared], sg * a, sg
    found, inside, partial = {}, False, False
    for sg in (1.0, -1.0):
        res = _revolve_split(prepared, kind, data, sg, size)
        if res == "inside":
            inside = True
            continue
        if res == "partial":
            partial = True
            continue
        if res is None:
            continue
        found[sg] = (max(x[1] for x in res), [x[0] for x in res])
    if not found and inside:
        raise FeatureError("The profile already lies inside the target body – pick a body the profile turns into")
    what = {"body": "target body", "face": "target face", "plane": "target plane"}[kind]
    if not found and partial:
        raise FeatureError(f"The {what} stops only part of the profile – the rest would revolve on past it. "
                           "Pick a face, plane or body that the whole profile runs into")
    if not found:
        raise FeatureError(f"Revolving the profile about this axis never reaches the {what}")
    auto = min(found, key=lambda sg: (found[sg][0], -sg))
    sg = -auto if flip else auto
    if sg not in found:
        raise FeatureError("The target is only reached the other way round – untick Flip")
    frac, solids = found[sg]
    return solids, sg * frac * _SPLIT_SWEEP, sg


def _orient_body_axis(spec, prepared, cen):
    """Body edge / face axes: reverse the direction when needed so a positive angle turns the profile
    towards the front of its plane, whatever the orientation of the picked edge."""
    if not (isinstance(spec, dict) and ("edge" in spec or "face" in spec)):
        return prepared
    _face, o, d, n = prepared[0]
    r = _perp(cen - o, d)
    if r.Length < 1e-9 or d.cross(r).dot(n) >= 0:
        return prepared
    return [(fc, oo, -dd, nn) for fc, oo, dd, nn in prepared]


def f_revolve(state, ctx, f):
    profs = _profiles(state, f)
    spec = f.get("axis", "Y")
    o0, d0 = _axis_from_spec(state, ctx, spec, f.get("sketch"))
    if d0.Length < 1e-12:
        raise FeatureError("The revolve axis has no direction")
    size = max(fc.BoundingBox().DiagonalLength for fc, _, _ in profs)
    prepared = []
    for face, p0, n in profs:
        o, d = _axis_in_plane(o0, d0, p0, n, f.get("projectAxis"))
        _check_not_crossing(face, o, d, n, size)
        prepared.append((face, o, d, n))
    cen = cq.Shape.centerOfMass(cq.Compound.makeCompound([p[0] for p in prepared]))
    prepared = [p[:3] for p in _orient_body_axis(spec, prepared, cen)]
    if (f.get("extent") or "angle") == "to" and f.get("toObject"):
        solids, _swept, _sign = _revolve_to_object(state, ctx, f, prepared, cen, size)
    else:
        start, sweep = revolve_span(state, ctx, f, cen, prepared[0][1], prepared[0][2])
        full = abs(abs(sweep) - 360.0) < 1e-9
        solids = []
        for face, o, d in prepared:
            if start and not full:
                face = face.rotate(o, o + d, start)
            solids.append(_revolve_face(face, o, d, sweep))
    tool = _fuse_all(solids)
    if self_intersects(tool):
        state.warnings.append("Revolve: the result intersects itself – check the profile and the axis")
    op = f.get("operation") or "new"
    p0, n0 = profs[0][1], profs[0][2]
    naming.tag_profile_tool(state, f["id"], tool, [f.get("sketch")] if f.get("sketch") else [],
                            [fc for fc, _p, _n in profs], start=((p0.x, p0.y, p0.z), (n0.x, n0.y, n0.z)))
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": f.get("targets"),
                            "handles": _handle_frame(cen, prepared[0][1], prepared[0][2])}
    apply_operation(state, tool, op, f.get("targets"), f["id"])


HANDLERS = {"revolve": f_revolve}
