"""Hole (simple / counterbore / countersink) with ISO metric sizes ("Hole").

Placement: `placement: "face"` + `face` (face plane spec, re-found on rebuild) + `points3d` (projected onto the
face), or a sketch (`sketch`; `points: "all"` = its `point` entities (+ circle centres with `useCircleCenters`),
or a list of picked sketch point ids / point or circle entity ids). Extents: distance | all (through the target
body only) | throughNext (through the first wall the hole meets) | to (`toFace` plane spec + `toOffset`).

Inputs (Stage 2E):
- `tapType`: simple (`diameter`) | clearance (`standard` {size, fit}) | tapped (`threadSize` "M5" / "M5x0.5": the
  drill is the tap drill, plus an ISO internal thread: `threadModeled` true = the helical groove is cut,
  false = a cosmetic thread (no geometry, reported in the status `cosmetic` list and drawn by the viewer);
  `fullTapDepth` (default true) or `tapDepth`; `threadClearance` radial FDM allowance, default 0.15;
  `leftHand`). Without `tapType` the legacy rule applies (standard if set, else diameter).
- `drillPoint`: flat | angle (`tipAngle`, default 118). Without it the legacy `tipAngle` (0 = flat) is used.
- `refs` (face placement): up to two straight reference edges, each an edge item plus `distance`; the first
  hole centre is placed at those distances from the edges (all centres move with it), so the hole follows the
  part when it changes size (edges are re-found among the hole face's boundary edges by direction and outward
  side, then by the F2 edge signature).
- The status reports `holePoints` (resolved centres), `holeDir` (drill direction) and `holeRefs` (edge foot
  points) for the dialog's handles / reference markers.

Honesty rules:
- the hole cuts only its target: the clicked face's body (or `targets`), never other bodies that happen to lie
  along the axis;
- every face-placed point must lie on the picked face ("Hole point 2 is not on the selected face");
- a hole that removes no material is an error ("try Flip"); a hole that would leave a closed void inside the
  body is an error;
- sizes / fits / diameters / depths are validated with plain messages.
"""
from __future__ import annotations

import math

import cadquery as cq
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepClass import BRepClass_FaceClassifier
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.BRepIntCurveSurface import BRepIntCurveSurface_Inter
from OCP.GeomAbs import GeomAbs_Line
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE, TopAbs_IN, TopAbs_ON
from OCP.TopExp import TopExp, TopExp_Explorer
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Dir, gp_Lin, gp_Pnt

from ..core import naming
from ..core.ops import (_bbox_overlap, _checked_boolean, _compound, _consume_allowed, _fuse_all,
                        _record_affected, _volume, apply_operation)
from ..core.refs import ReferenceLost, _match_edge_item, _match_face_item, _tol, _unit, face_motion, resolve_plane
from ..core.state import FeatureError, require_positive
from ..data.iso_metric import ISO_METRIC, designation_pitch, hole_diameter, normalize_size, tap_drill
from .thread_coil import _Frame, internal_thread_tool, thread_profile

# legacy view of the table (model.py re-exports it): size -> {tap, close, clearance, loose, insert, cbD, cbH, csD}
HOLE_TABLE = {k: {"tap": r["tap"], "close": r["fine_c"], "clearance": r["medium_c"], "loose": r["coarse_c"],
                  "insert": r["insert"], "cbD": r["cbD"], "cbH": r["cbH"], "csD": r["csD"]}
              for k, r in ISO_METRIC.items()}

EPS = 0.01   # the tool starts this far outside the face so its top is not coplanar with it


def _face_of_spec(state, spec):
    """(TopoDS_Face or None, body id or None) of a {"ref": "face", ...} plane spec. The face is None for a
    tangent plane on a curved face (radial hole on a cylinder); the body is then the one nearest the point."""
    face, body, _fi = _face_entry(state, spec)
    return face, body


def _face_entry(state, spec):
    """_face_of_spec plus the face's face_info (None for a tangent plane / no face)."""
    if not isinstance(spec, dict) or spec.get("ref") != "face":
        return None, None, None
    n = _unit(spec.get("normal"))
    item = {"p": spec.get("point"), "q": spec.get("q"), "n": n, "t": "plane", "body": spec.get("body")}
    if spec.get("tag"):
        item["tag"] = spec["tag"]
    ent, _why = _match_face_item(item, state.bodies, {})
    if ent is not None:
        return ent["f"].wrapped, ent["b"]["id"], ent["fi"]
    pt = spec.get("q") or spec.get("point")
    if pt is None:
        return None, None, None
    v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, pt))).Vertex()
    best = None
    for b in state.bodies:
        if spec.get("body") and b["id"] != spec["body"]:
            continue
        d = BRepExtrema_DistShapeShape(v, b["shape"].wrapped)
        if d.IsDone():
            diag = b["shape"].BoundingBox().DiagonalLength
            if d.Value() <= _tol(diag, spec.get("q") is None) and (best is None or d.Value() < best[0]):
                best = (d.Value(), b["id"])
    return None, (best[1] if best else None), None


def _on_face(face, p3):
    """The point is on the face, or inside one of its inner loops (a centre concentric with an existing hole:
    a concentric snap, e.g. counterboring a drilled hole)."""
    st = BRepClass_FaceClassifier(face, gp_Pnt(*map(float, p3)), 1e-4).State()
    if st in (TopAbs_IN, TopAbs_ON):
        return True
    try:
        fc = cq.Face(face)
        if len(fc.innerWires()) == 0:
            return False
        outer = cq.Face.makeFromWires(fc.outerWire())
        st = BRepClass_FaceClassifier(outer.wrapped, gp_Pnt(*map(float, p3)), 1e-4).State()
        return st in (TopAbs_IN, TopAbs_ON)
    except Exception:  # noqa: BLE001
        return False


TAP_TYPES = ("simple", "clearance", "tapped")


def _offset(ctx, f):
    return ctx.ev(f.get("diameterOffset"), 0) if f.get("diameterOffset") not in (None, "") else 0.0


def _custom_diameter(ctx, f):
    if f.get("diameter") in (None, ""):
        raise FeatureError("Set a hole size or a diameter")
    d = ctx.ev(f.get("diameter"))
    if not math.isfinite(d) or d <= 0:
        raise FeatureError(f"Hole diameter must be greater than 0 (got {d:g})")
    return d


def _diameter(ctx, f):
    """(drill diameter, ISO table row or None, thread {D, P, size, designation} or None)."""
    tap = f.get("tapType") or None
    if tap == "taper":
        raise FeatureError("Taper tapped (pipe) threads are not supported – use Tapped (ISO metric)")
    if tap is not None and tap not in TAP_TYPES:
        raise FeatureError(f"Unknown hole tap type '{tap}' (use simple | clearance | tapped)")
    std = f.get("standard") or None
    if tap == "simple":
        return _custom_diameter(ctx, f), None, None
    if tap == "tapped":
        des = f.get("threadSize") or (std.get("size") if isinstance(std, dict) else std)
        if not des:
            raise FeatureError("Choose the thread size of the tapped hole")
        size = normalize_size(des)
        if size is None:
            raise FeatureError(f"Unknown thread size '{des}' (ISO metric M1.6 … M64)")
        row = ISO_METRIC[size]
        P = designation_pitch(des) or row["P"]
        if P <= 0 or P > 0.35 * row["D"]:
            raise FeatureError(f"Pitch {P:g} does not fit a {size} thread")
        d = tap_drill(size, P) + _offset(ctx, f)
        if d <= 0:
            raise FeatureError("Hole diameter must be greater than 0 (check the diameter offset)")
        thr = {"D": row["D"], "P": P, "size": size,
               "designation": size if abs(P - row["P"]) < 1e-9 else f"{size}x{P:g}"}
        return d, row, thr
    if std:
        size = std.get("size") if isinstance(std, dict) else std
        fit = (std.get("fit") if isinstance(std, dict) else None) or "clearance"
        try:
            d = hole_diameter(size, fit)
        except ValueError as exc:
            raise FeatureError(str(exc)) from None
        row = ISO_METRIC[normalize_size(size)]
        d += _offset(ctx, f)
        if d <= 0:
            raise FeatureError("Hole diameter must be greater than 0 (check the diameter offset)")
        return d, row, None
    return _custom_diameter(ctx, f), None, None


def _sketch_points(f, data):
    """Hole centres (u, v) of a sketch: `points` "all" or a list of picked point / entity ids."""
    wanted = f.get("points", "all") or "all"
    pts = data["points"]
    out = []
    if wanted == "all":
        for e in data["entities"]:
            if e["type"] == "point" and not e.get("projected"):  # projected points (4D) are references, not holes
                out.append(pts[e["p"]])
            if e["type"] == "circle" and f.get("useCircleCenters"):
                out.append(pts[e["c"]])
        return out
    ents = {e["id"]: e for e in data["entities"]}
    missing = []
    for k in wanted:
        if k in pts:
            out.append(pts[k])
        elif k in ents and ents[k]["type"] == "point":
            out.append(pts[ents[k]["p"]])
        elif k in ents and ents[k]["type"] in ("circle", "arc", "ellipse"):
            out.append(pts[ents[k]["c"]])
        else:
            missing.append(str(k))
    if missing:
        many = len(missing) > 1
        raise ReferenceLost(f"Hole sketch point{'s' if many else ''} {', '.join(missing)} "
                            f"no longer exist{'' if many else 's'} – pick the points again",
                            {"points": [i for i, k in enumerate(wanted) if str(k) in missing]})
    return out


def _points(state, ctx, f):
    """(plane, [(u, v)], face or None, target body id or None, face_placed, FaceMotion or None).
    Stage 3D: when the tagged face was moved / rotated since the hole was placed (same area, see
    refs.face_motion) the clicked centres (and reference edges) move with it."""
    pts2 = []
    mot = None
    face_placed = f.get("placement") == "face" or (f.get("face") and not f.get("sketch"))
    if face_placed:
        if not f.get("face"):
            raise FeatureError("Click on a flat face to place the hole")
        plane = resolve_plane(state, ctx, f["face"])
        face, body, fi = _face_entry(state, f["face"])
        mot = face_motion(f["face"], fi, face, state.body(body)) if face is not None else None
        for p in f.get("points3d") or []:
            q = [ctx.ev(c) for c in p]
            if mot is not None:
                q = mot.point(q).tolist()
            pts2.append(plane.to2d(q))
    else:
        sk = state.sketches.get(f.get("sketch"))
        if sk is None:
            raise FeatureError("Select a sketch with hole points" if not f.get("sketch") else
                               f"Hole sketch '{f.get('sketch')}' not found")
        plane = sk["plane"]
        data = sk["data"]
        face, body = _face_of_spec(state, data.get("plane"))
        pts2 = [list(p) for p in _sketch_points(f, data)]
    for p in f.get("positions") or []:
        pts2.append([ctx.ev(p[0]), ctx.ev(p[1])])
    if not pts2:
        if face_placed or f.get("points") in (None, "all"):
            raise FeatureError("Hole needs points: click positions on a face, or add Points to the sketch")
        raise FeatureError("Pick the sketch points for the holes")
    return plane, pts2, face, body, face_placed, mot


# --------------------------------------------------------------------------- reference edges

def _vec3(p):
    return cq.Vector(p.X(), p.Y(), p.Z())


def _edge_line(edge):
    """(point, unit direction) of a straight TopoDS_Edge, or None."""
    c = BRepAdaptor_Curve(edge)
    if c.GetType() != GeomAbs_Line:
        return None
    ln = c.Line()
    return _vec3(ln.Location()), _vec3(ln.Direction())


def _edge_mid3(edge):
    c = BRepAdaptor_Curve(edge)
    return _vec3(c.Value((c.FirstParameter() + c.LastParameter()) / 2))


def _outward(item, n):
    """The recorded adjacent-face normal that is not the hole face's (it points away from the face's material)."""
    for k in ("f1", "f2"):
        v = _unit(item.get(k))
        if v is not None and abs(float(v[0] * n.x + v[1] * n.y + v[2] * n.z)) < 0.9:
            return cq.Vector(*map(float, v))
    return None


def _ref_edge(state, face, body_id, item, n):
    """(point on the edge line, unit direction, outward in-plane normal or None) of reference edge `item`.

    First among the hole face's straight boundary edges: parallel to the recorded direction and with the same
    outward side (the other adjacent face's normal), nearest to the recorded midpoint – this follows a face
    that grew or shrank. Else the F2 edge signature match on the face's body.
    Stage 3D: an item with face names `ft` (the hole face's and the neighbour's) takes the boundary edge shared
    with the face of that name first (still nearest the midpoint among several pieces), so a resize that makes
    another parallel edge the nearer one does not re-bind the reference."""
    m = cq.Vector(*map(float, item["m"])) if item.get("m") is not None else None
    d0 = _unit(item.get("dir"))
    out0 = _outward(item, n)
    body = state.body(body_id) if body_id else None
    best = None
    named = _named_ref_edge(face, body, item, n, m, d0) if face is not None and body is not None else None
    if named is not None:
        return named
    if face is not None and body is not None and m is not None:
        e2f = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(body["shape"].wrapped, TopAbs_EDGE, TopAbs_FACE, e2f)
        exp = TopExp_Explorer(face, TopAbs_EDGE)
        seen = []
        while exp.More():
            e = TopoDS.Edge_s(exp.Current())
            exp.Next()
            if any(e.IsSame(x) for x in seen):
                continue
            seen.append(e)
            ln = _edge_line(e)
            if ln is None:
                continue
            a, d = ln
            if d0 is not None and abs(d.dot(cq.Vector(*map(float, d0)))) < 0.996:
                continue
            w = n.cross(d).normalized()       # in-plane, perpendicular to the edge
            other = None
            idx = e2f.FindIndex(e)
            if idx:
                for fc in e2f.FindFromIndex(idx):
                    if fc.IsSame(face):
                        continue
                    try:
                        other = cq.Face(TopoDS.Face_s(fc)).normalAt(_edge_mid3(e))
                    except Exception:  # noqa: BLE001
                        other = None
                    break
            if out0 is not None and other is not None and other.dot(out0) < 0.9:
                continue
            off = abs((m - a).dot(w))
            if best is None or off < best[0]:
                o = None
                if other is not None and abs(other.dot(w)) > 1e-6:
                    o = w if other.dot(w) > 0 else -w
                best = (off, a, d, o)
    if best is not None:
        return best[1], best[2], best[3]
    if body is None:
        return None
    ent, _why = _match_edge_item(item, [body], {})
    if ent is None:
        return None
    ln = _edge_line(ent["e"].wrapped)
    if ln is None:
        raise FeatureError("Hole reference edges must be straight edges")
    o = None
    if out0 is not None:
        w = n.cross(ln[1]).normalized()
        o = w if out0.dot(w) > 0 else -w
    return ln[0], ln[1], o


def _moved_item(item, mot):
    """An edge item carried along with a moved face (positions and directions)."""
    if mot is None:
        return item
    out = dict(item)
    if item.get("m") is not None:
        out["m"] = mot.point(item["m"]).tolist()
    for k in ("dir", "f1", "f2"):
        if item.get(k) is not None:
            out[k] = mot.vec(item[k]).tolist()
    return out


def _named_ref_edge(face, body, item, n, m, d0):
    """(point, direction, outward in-plane normal) of the hole face's straight boundary edge whose other face
    carries the family of the item's neighbour name (`ft`), or None (no names / no such edge)."""
    ft = [t for t in (item.get("ft") or []) if isinstance(t, str) and t]
    tags = naming.body_tags(body)
    if len(ft) != 2 or tags is None:
        return None
    faces = naming.faces_of(body["shape"])
    own = set()
    for i, fc in enumerate(faces):
        if fc.IsSame(face):
            own = {naming.family(t) for t in (tags[i] if i < len(tags) else ())}
            break
    want = {naming.family(t) for t in ft} - own
    if not want or len(want) == 2 and own:
        return None    # the hole face is not one of the two named faces
    efi = naming.edge_face_index(body["shape"])
    best = None
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    seen = []
    while exp.More():
        e = TopoDS.Edge_s(exp.Current())
        exp.Next()
        if any(e.IsSame(x) for x in seen):
            continue
        seen.append(e)
        ids = efi.get(hash(e), ())
        others = [k for k in ids if k < len(faces) and not faces[k].IsSame(face)]
        if not others:
            continue
        k = others[0]
        fams = {naming.family(t) for t in (tags[k] if k < len(tags) else ())}
        if not (fams & want):
            continue
        ln = _edge_line(e)
        if ln is None:
            continue
        a, d = ln
        off = 0.0
        if m is not None:
            off = (m - a).cross(d).Length
        if d0 is not None and abs(d.dot(cq.Vector(*map(float, d0)))) < 0.996:
            off += 1e6     # a named edge that turned: only if nothing better
        if best is None or off < best[0]:
            o = None
            try:
                other = cq.Face(faces[k]).normalAt(_edge_mid3(e))
                w = n.cross(d).normalized()
                if abs(other.dot(w)) > 1e-6:
                    o = w if other.dot(w) > 0 else -w
            except Exception:  # noqa: BLE001
                o = None
            best = (off, a, d, o)
    return None if best is None else (best[1], best[2], best[3])


def _apply_refs(state, ctx, f, plane, pts2, face, body_id, mot=None):
    """Move the hole centres so the first one sits at the reference distances. Returns (pts2, foot points)."""
    refs = [r for r in (f.get("refs") or []) if r]
    if not refs:
        return pts2, []
    if len(refs) > 2:
        raise FeatureError("A hole takes at most two reference edges")
    n = cq.Vector(*plane.normal)
    p0 = plane.to3d(*pts2[0])
    cons = []
    for i, r in enumerate(refs):
        if r.get("distance") in (None, ""):
            raise FeatureError(f"Set the distance to reference edge {i + 1}")
        dist = ctx.ev(r.get("distance"))
        if not math.isfinite(dist):
            raise FeatureError(f"Reference distance {i + 1} is not a number")
        item = _moved_item({k: v for k, v in r.items() if k != "distance"}, mot)
        found = _ref_edge(state, face, body_id, item, n)
        if found is None:
            raise ReferenceLost(f"Hole reference edge {i + 1} was lost – pick it again", {"refs": [i]})
        a, d, out = found
        w = n.cross(d).normalized()
        inward = -out if out is not None else (w if (p0 - a).dot(w) >= 0 else -w)
        cons.append((a, inward, dist))
    if len(cons) == 2 and abs(cons[0][1].cross(cons[1][1]).dot(n)) < 1e-6:
        raise FeatureError("The two reference edges are parallel – pick edges that cross (e.g. two sides of a corner)")
    # p = p0 + s w1 (+ t w2) with (p - a_i)·w_i = dist_i
    if len(cons) == 1:
        a, w, dist = cons[0]
        p = p0 + w * (dist - (p0 - a).dot(w))
    else:
        (a1, w1, d1), (a2, w2, d2) = cons
        r1, r2 = d1 - (p0 - a1).dot(w1), d2 - (p0 - a2).dot(w2)
        g = w1.dot(w2)
        det = 1 - g * g
        p = p0 + w1 * ((r1 - g * r2) / det) + w2 * ((r2 - g * r1) / det)
    u1, v1 = plane.to2d(p.toTuple())
    u0, v0 = plane.to2d(p0.toTuple())
    feet = [list((p - w * (p - a).dot(w)).toTuple()) for a, w, _d in cons]
    return [[u + u1 - u0, v + v1 - v0] for (u, v) in pts2], feet


# --------------------------------------------------------------------------- extents

def _through_depth(bodies, top, down):
    """Distance from `top` along `down` to beyond the far side of the bodies' bounding boxes."""
    far = 0.0
    for b in bodies:
        bb = b["shape"].BoundingBox()
        for x in (bb.xmin, bb.xmax):
            for y in (bb.ymin, bb.ymax):
                for z in (bb.zmin, bb.zmax):
                    far = max(far, (cq.Vector(x, y, z) - top).dot(down))
    return far + 1.0


def _inside_any(shapes, p):
    for s in shapes:
        c = BRepClass3d_SolidClassifier(s.wrapped, gp_Pnt(p.x, p.y, p.z), 1e-6)
        if c.State() == TopAbs_IN:
            return True
    return False


def _through_next_depth(shapes, top, down, r):
    """Depth that takes the hole through the first wall of material along its axis from `top` (Onshape
    "Up to next"), or None when the axis meets no material."""
    hits = []
    start = top - down * EPS
    for s in shapes:
        it = BRepIntCurveSurface_Inter()
        it.Init(s.wrapped, gp_Lin(gp_Pnt(*start.toTuple()), gp_Dir(*down.toTuple())), 1e-7)
        while it.More():
            t = it.W() - EPS
            if t > 1e-4:
                nrm = None
                try:
                    nrm = cq.Face(it.Face()).normalAt(_vec3(it.Pnt()))
                except Exception:  # noqa: BLE001
                    pass
                hits.append((t, nrm))
            it.Next()
    hits.sort(key=lambda h: h[0])
    entered = _inside_any(shapes, top + down * 1e-3)
    for i, (t, nrm) in enumerate(hits):
        inside_after = _inside_any(shapes, top + down * (t + 1e-3))
        if not entered:
            entered = inside_after
            continue
        if inside_after:
            continue
        # exit: run past the exit face far enough that a slanted exit face is cut over the whole radius
        c = abs(nrm.dot(down)) if nrm is not None else 1.0
        extra = r * math.sqrt(max(0.0, 1 - c * c)) / max(c, 0.2) + 0.5
        nxt = next((h[0] for h in hits[i + 1:] if h[0] > t + 1e-4), None)
        if nxt is not None:
            extra = min(extra, (nxt - t) / 2)
        return t + extra
    return None


def _tapped_tool(cache, thr, clr, lh, z1, ext_end):
    """Internal thread groove of a tapped hole in the local frame (+Z = drill direction, z=0 at the face)."""
    key = (round(z1, 6), ext_end)
    if key not in cache:
        P = thr["P"]
        cache[key] = internal_thread_tool(thr["D"], P, -1.5 * P, z1 + (1.5 * P if ext_end else 0.0), clr, lh)
    return cache[key]


def _tip_angle(ctx, f):
    dp = f.get("drillPoint")
    if dp not in (None, "", "flat", "angle"):
        raise FeatureError(f"Unknown drill point '{dp}' (use flat | angle)")
    if dp == "flat":
        return 0.0
    if dp == "angle":
        tip = ctx.ev(f.get("tipAngle"), 118) if f.get("tipAngle") not in (None, "") else 118.0
        if not 0 < tip < 180:
            raise FeatureError("Drill tip angle must be between 0 and 180°")
        return tip
    tip = ctx.ev(f.get("tipAngle"), 0) if f.get("tipAngle") not in (None, "") else 0.0
    if tip < 0 or tip >= 180:
        raise FeatureError("Drill tip angle must be between 0 (flat) and 180°")
    return tip


def f_hole(state, ctx, f):
    plane, pts2, face, face_body, face_placed, mot = _points(state, ctx, f)
    d, row, thr = _diameter(ctx, f)
    htype = f.get("holeType") or "simple"
    if htype not in ("simple", "counterbore", "countersink"):
        raise FeatureError(f"Unknown hole type '{htype}' (use simple | counterbore | countersink)")
    extent = f.get("extent") or "distance"
    extent = {"through": "all", "next": "throughNext"}.get(extent, extent)
    if extent not in ("distance", "all", "to", "throughNext"):
        raise FeatureError(f"Unknown hole extent '{extent}' (use distance | all | throughNext | to)")
    n = cq.Vector(*plane.normal)
    down = n if f.get("flip") else -n

    # targets: explicit, else the body of the picked face (auto)
    targets = list(f.get("targets") or []) or ([face_body] if face_body else [])
    for t in targets:
        state.body(t)   # clean error for a missing target

    feet = []
    if face_placed and f.get("refs"):
        pts2, feet = _apply_refs(state, ctx, f, plane, pts2, face, face_body, mot)

    # each face-placed point must be on the face (else the tool can cut a void inside solid material)
    if face is not None:
        bad = [i + 1 for i, (u, v) in enumerate(pts2) if not _on_face(face, plane.to3d(u, v))]
        if bad:
            what = f"point {bad[0]} is" if len(bad) == 1 else f"points {', '.join(map(str, bad))} are"
            msg = f"Hole {what} not on the selected face"
            if face_placed:
                raise FeatureError(msg + (" – check the reference distances" if feet else ""))
            state.warnings.append(msg)

    tip = _tip_angle(ctx, f)
    to_plane, to_off, depth0 = None, 0.0, None
    if extent == "distance":
        depth0 = require_positive("Hole depth", ctx.ev(f.get("depth"), 10))
    elif extent == "to":
        if not f.get("toFace"):
            raise FeatureError("Select the face the hole goes to")
        to_plane = resolve_plane(state, ctx, f["toFace"])
        to_off = ctx.ev(f.get("toOffset"), 0) if f.get("toOffset") not in (None, "") else 0.0
    through_bodies = [state.body(t) for t in targets] if targets else list(state.bodies)

    # tapped thread inputs
    modeled, clr, lh, tap_depth = True, 0.15, False, None
    if thr is not None:
        modeled = f.get("threadModeled", True) not in (False, "false", 0)
        clr = ctx.ev(f.get("threadClearance"), 0.15) if f.get("threadClearance") not in (None, "") else 0.15
        if clr < 0 or clr > thr["P"] / 4:
            raise FeatureError(f"Thread clearance must be between 0 and {thr['P'] / 4:.3g} (P/4)")
        lh = bool(f.get("leftHand"))
        if f.get("fullTapDepth", True) in (False, "false", 0):
            tap_depth = require_positive("Tap depth", ctx.ev(f.get("tapDepth"), 8))

    cbd = cbh = csd = csa = None
    if htype == "counterbore":
        cbd = ctx.ev(f.get("cbDiameter"), row["cbD"] if row else d * 1.8)
        cbh = ctx.ev(f.get("cbDepth"), row["cbH"] if row else d)
        if cbd <= d:
            raise FeatureError(f"Counterbore diameter ({cbd:g}) must be larger than the hole diameter ({d:g})")
        require_positive("Counterbore depth", cbh)
    elif htype == "countersink":
        csd = ctx.ev(f.get("csDiameter"), row["csD"] if row else d * 2)
        csa = ctx.ev(f.get("csAngle"), 90)
        if csd <= d:
            raise FeatureError(f"Countersink diameter ({csd:g}) must be larger than the hole diameter ({d:g})")
        if not 0 < csa < 180:
            raise FeatureError("Countersink angle must be between 0 and 180°")

    tools = []
    warned = set()
    threads = []
    tcache = {}
    centres = []
    r_top = max(d, cbd or 0, csd or 0) / 2
    lead_in = len(pts2) * math.pi * r_top ** 2 * EPS * 1.05   # what the lead-in above the face may remove
    if thr is not None and modeled:   # the thread groove's run-out above the face (normally in the air)
        lead_in += len(pts2) * math.pi * (thr["D"] / 2 + clr) ** 2 * 1.5 * thr["P"] * 1.05
    shapes_t = [b["shape"] for b in through_bodies]
    through = extent in ("all", "throughNext")
    tool_tags = []
    for (u, v) in pts2:
        top = plane.to3d(u, v)
        centres.append(list(top.toTuple()))
        if extent == "distance":
            depth = depth0
        elif extent == "all":
            depth = _through_depth(through_bodies, top, down) if through_bodies else 1000.0
        elif extent == "throughNext":
            depth = _through_next_depth(shapes_t, top, down, r_top)
            if depth is None:
                raise FeatureError("Hole meets no material along its axis – try Flip direction")
        else:
            nt = cq.Vector(*to_plane.normal)
            den = down.dot(nt)
            if abs(den) < 1e-6:
                raise FeatureError("The 'To' face is parallel to the hole axis – pick a face across the hole")
            depth = (cq.Vector(*to_plane.origin) - top).dot(nt) / den + to_off
            if depth <= 1e-6:
                raise FeatureError("The 'To' face is not in the hole direction – try Flip")
        parts = [cq.Solid.makeCylinder(d / 2, depth + EPS, top - down * EPS, down)]
        if tip and not through:
            h = (d / 2) / math.tan(math.radians(tip / 2))
            parts.append(cq.Solid.makeCone(d / 2, 0, h, top + down * depth, down))
        if htype == "counterbore":
            if cbh >= depth and not through and "cb" not in warned:
                warned.add("cb")
                state.warnings.append(f"Counterbore depth ({cbh:g}) is not less than the hole depth ({depth:g}) – "
                                      f"the counterbore swallows the hole")
            parts.append(cq.Solid.makeCylinder(cbd / 2, cbh + EPS, top - down * EPS, down))
        elif htype == "countersink":
            h = (csd - d) / 2 / math.tan(math.radians(csa / 2))
            if h >= depth and not through and "cs" not in warned:
                warned.add("cs")
                state.warnings.append(f"Countersink ({h:.3g} deep) is deeper than the hole ({depth:g})")
            parts.append(cq.Solid.makeCone(csd / 2, d / 2, h, top, down))
            parts.append(cq.Solid.makeCylinder(csd / 2, EPS, top - down * EPS, down))
        if thr is not None:
            L = depth
            if through and extent == "all":
                L = depth - 1.0        # through all overshoots the far side by 1 mm
            ext_end = through
            if tap_depth is not None:
                if tap_depth > L + 1e-6:
                    if not through and "tap" not in warned:
                        warned.add("tap")
                        state.warnings.append(f"Tap depth ({tap_depth:g}) is deeper than the hole ({depth:g}) – "
                                              f"the thread stops at the hole bottom")
                else:
                    L, ext_end = tap_depth, False
            if modeled:
                parts.append(_Frame(top, down).place(_tapped_tool(tcache, thr, clr, lh, L, ext_end)))
            threads.append({"kind": "thread", "origin": centres[-1], "dir": list(down.toTuple()),
                            "length": L, "rMajor": thr["D"] / 2 + clr, "rMinor": d / 2, "pitch": thr["P"],
                            "internal": True, "modeled": modeled, "designation": thr["designation"],
                            "body": targets[0] if targets else None})
        tools.append(_fuse_all(parts))
        tool_tags.append(_hole_tags(tools[-1], f["id"], len(tools), top, down, d))
    tool = _fuse_all(tools)
    if tool_tags and all(t is not None for t in tool_tags):
        naming.inherit(tool, list(zip(tools, tool_tags)), f["id"], "hole")
    info = {"holePoints": centres, "holeDir": list(down.toTuple()), "holeDiameter": d}
    if feet:
        info["holeRefs"] = feet
    if threads and not modeled:
        info["cosmetic"] = threads
    if thr is not None:
        info["thread"] = thr["designation"]
    state.status_info = info
    op = f.get("operation") or "cut"
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": targets or None}
    if op != "cut":
        apply_operation(state, tool, op, targets or None, f["id"])
        return
    _cut(state, tool, targets, f["id"], lead_in)


def _hole_tags(shape, fid, k, top, down, d):
    """Stage 3 face names of the hole at point k: <fid>/<k>/wall | floor | tip | cbore | cbfloor | csink | lead
    | thread (registered; None when naming fails)."""
    if not naming.ENABLED:
        return None
    try:
        import numpy as np
        o = np.array(top.toTuple())
        a = np.array(down.toTuple())
        faces = naming.faces_of(shape)
        roles = []
        for fc in faces:
            t, _p = naming.descriptor(fc)
            p = naming.sample_point(fc)
            h = float((p - o) @ a)
            r = float(np.linalg.norm((p - o) - h * a))
            if t == "plane":
                role = "lead" if h <= 1e-6 else ("cbfloor" if r > d / 2 + 1e-6 else "floor")
            elif t == "cylinder":
                role = "wall" if abs(r - d / 2) <= 1e-6 * max(1.0, d) else ("lead" if h <= 1e-6 else "cbore")
            elif t == "cone":
                role = "tip" if r < d / 2 - 1e-9 else "csink"
            else:
                role = "thread"
            roles.append(f"{fid}/{k}/{role}")
        tags = naming._dedupe(roles, faces)
        naming.register(shape, tags)
        return tags
    except Exception:  # noqa: BLE001
        return None


def _shells(shape):
    try:
        return max(len(s.Shells()) for s in shape.Solids())
    except Exception:  # noqa: BLE001
        return 1


def _cut(state, tool, targets, fid, lead_in=0.0):
    """Cut the hole tool from its targets (or every body it overlaps) with the hole-specific checks.
    A cut that removes no more than the tool's lead-in above the face (`lead_in` mm³) counts as no cut."""
    cands = [state.body(t) for t in targets] if targets else \
        [b for b in state.bodies if _bbox_overlap(b["shape"], tool)]
    affected, quiet = [], []
    for b in cands:
        shells0 = _shells(b["shape"])
        v0 = _volume(b["shape"])
        solids, changed = _checked_boolean("cut", b["shape"], tool, name=b["name"],
                                           allow_consume=_consume_allowed(state), warnings=quiet)
        if not changed:
            continue
        res = _compound(solids)
        if solids and v0 - _volume(res) <= lead_in + 1e-6:
            continue   # only the lead-in grazed the body (hole points away from it)
        if res is not None and _shells(res) > shells0:
            raise FeatureError(f"The hole would leave a closed void inside {b['name']} – "
                               f"place the hole on a face it can drill into")
        affected.append(b["id"])
        if not solids:
            state.bodies.remove(b)
            continue
        for nb in state.set_shape_split(b, res)[1:]:
            affected.append(nb["id"])
    if not affected:
        raise FeatureError("Hole did not cut any material – try Flip direction, or check the extent and position")
    _record_affected(state, fid, affected)


HANDLERS = {"hole": f_hole}
