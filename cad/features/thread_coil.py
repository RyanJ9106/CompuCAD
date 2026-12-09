"""Modelled ISO metric thread and coil / spring.

Thread ("modelled thread"): the thread is CUT into the existing cylinder face.
- External: a groove tool = annulus (minor Ø … just outside the face) minus the helical ridge is cut from the
  shaft, so the shaft is modelled at the major diameter. A shaft modelled at (or below) the minor
  diameter – the old CompuCAD convention – is first built up to the major diameter, so both styles work.
- Internal: the helical groove (plus the core up to the minor Ø when the hole is smaller) is cut from the hole.
- At a free end of the face (no material beyond it) the tool runs 1.5 P past the end, so the boolean never meets
  coplanar caps (the cause of the old "thread silently dropped" bug, V8).
- Profile: ISO 68-1 basic profile, 60° flanks, depth 5/8 H, crest flat P/8 and root flat P/4; `clearance` shifts
  the profile radially for printing (external smaller, internal larger).
- Inputs: `face` (a cylindrical face item, re-found on rebuild; axis / radius / length / internal come from the
  face) with `fullLength` (default true) or `offset` + `length` (+ `flip` = start at the other end), and `size`
  ("M8", "M8x1") / `pitch`; or the legacy absolute `position` / `direction` / `length` / `diameter` / `pitch` /
  `internal`.
- operation: "" / auto / join / cut = modify the body; "new" = a separate threaded rod body.
- `modeled` (default true): false = a cosmetic thread: no geometry, the status carries a
  `cosmetic` entry {origin, dir, length, rMajor, rMinor, pitch, internal, designation, body} that the viewer
  draws (web/js/viewer/cosmetic.js). Every thread reports `thread` (designation) in its status and a
  `handles` frame {start, axis, faceLength, offset, length, radius} for the dialog's length / offset arrows.

Coil: helical sweep of a circle / square / triangle section. The helix is built one accurate turn at a time (a
single long helix edge lost 13 % of the volume at 40 turns). `sectionPosition` inside | center | outside puts the
section inside, on or outside the coil diameter. Coil types (`coilType`): revHeight (turns + height),
revPitch (turns + pitch), heightPitch (height + pitch), spiral (flat Archimedean spiral: turns + pitch, the pitch
being the radial growth per turn); without `coilType` the legacy rule applies (height if set, else
pitch × turns). `angle` = taper in degrees (+ widens along the axis; not for spiral). Placement: `plane` (a
plane / face spec: axis = its normal, `position` projected onto it, `flip` reverses) or `position` +
`direction`.
"""
from __future__ import annotations

import math

import cadquery as cq
from OCP.BRepAdaptor import BRepAdaptor_Surface
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeSolid, BRepBuilderAPI_MakeWire, BRepBuilderAPI_Sewing
from OCP.BRepClass3d import BRepClass3d_SolidClassifier
from OCP.BRepGProp import BRepGProp_Face
from OCP.BRepTools import BRepTools
from OCP.GeomAbs import GeomAbs_Cylinder
from OCP.TopAbs import TopAbs_IN, TopAbs_SHELL
from OCP.TopExp import TopExp_Explorer
from OCP.TopoDS import TopoDS
from OCP.gp import gp_Pnt, gp_Vec

from ..core.ops import _bbox_overlap, _eps, _record_affected, _volume, apply_operation
from ..core.refs import resolve_faces, resolve_plane
from ..core.state import FeatureError, _solids, require_positive
from ..data.iso_metric import ISO_METRIC, designation_pitch, detect_size, normalize_size

TAN30 = math.tan(math.radians(30))
MAX_TURNS = 600


# --------------------------------------------------------------------------- helical solids

def _helix_edge(P, height, r, z0=0.0, lefthand=False):
    return cq.Wire.makeHelix(P, height, r, center=cq.Vector(0, 0, z0), lefthand=lefthand).Edges()[0]


def _helix_wire(P, height, r, lefthand=False):
    """Helix as a wire of one-turn edges (each approximated accurately) plus a partial last turn."""
    n = int(math.floor(height / P + 1e-9))
    rest = height - n * P
    one = _helix_edge(P, P, r, 0.0, lefthand) if n else None
    mw = BRepBuilderAPI_MakeWire()
    for k in range(n):
        mw.Add((one.translate(cq.Vector(0, 0, k * P)) if k else one).wrapped)
    if rest > 1e-6:
        mw.Add(_helix_edge(P, rest, r, 0.0, lefthand).translate(cq.Vector(0, 0, n * P)).wrapped)
    return cq.Wire(mw.Wire())


def _sewn_solid(faces, what="Thread"):
    sew = BRepBuilderAPI_Sewing(1e-6)
    for f in faces:
        sew.Add(f.wrapped)
    sew.Perform()
    exp = TopExp_Explorer(sew.SewedShape(), TopAbs_SHELL)
    ms = BRepBuilderAPI_MakeSolid()
    n = 0
    while exp.More():
        ms.Add(TopoDS.Shell_s(exp.Current()))
        exp.Next()
        n += 1
    if n != 1:
        raise FeatureError(f"{what} geometry could not be built (try a different pitch or size)")
    sol = cq.Solid(ms.Solid())
    if sol.Volume() < 0:
        sol = cq.Solid(sol.wrapped.Reversed())
    return sol


def _thread_tooth(r_root, r_crest, P, n_turns, w_root, w_crest, z0=0.0, lefthand=False):
    """Helical trapezoid ridge of `n_turns` whole turns whose centre starts at height z0 (angle 0).

    One turn of four ruled faces (between helices at the root / crest radii, offset by ±w/2) is built and
    translated, then sewn with the two end caps: accurate for any number of turns."""
    a = _helix_edge(P, P, r_root, z0 - w_root / 2, lefthand)
    b = _helix_edge(P, P, r_crest, z0 - w_crest / 2, lefthand)
    c = _helix_edge(P, P, r_crest, z0 + w_crest / 2, lefthand)
    d = _helix_edge(P, P, r_root, z0 + w_root / 2, lefthand)
    base = [cq.Face.makeRuledSurface(a, b), cq.Face.makeRuledSurface(b, c),
            cq.Face.makeRuledSurface(c, d), cq.Face.makeRuledSurface(d, a)]
    faces = []
    for k in range(n_turns):
        faces += [x.translate(cq.Vector(0, 0, k * P)) if k else x for x in base]
    faces.append(cq.Face.makeFromWires(cq.Wire.makePolygon([e.startPoint() for e in (a, b, c, d)], close=True)))
    faces.append(cq.Face.makeFromWires(cq.Wire.makePolygon([e.endPoint() for e in (a, b, c, d)], close=True))
                 .translate(cq.Vector(0, 0, (n_turns - 1) * P)))
    return _sewn_solid(faces)


def _thread_teeth(r_root, r_crest, P, L, w_root, w_crest, lefthand=False):
    """Legacy helper: ridge covering z = -P/2 … L + P/2."""
    return _thread_tooth(r_root, r_crest, P, int(math.ceil((L + P) / P)), w_root, w_crest, 0.0, lefthand)


def thread_profile(D, P, internal, clearance=0.0):
    """ISO 68-1 basic profile radii / widths. External: crest at D/2 - clearance; internal: root at D/2 + clr."""
    H = math.sqrt(3) / 2 * P
    depth = 5 / 8 * H
    r_maj = D / 2 + (clearance if internal else -clearance)
    r_min = r_maj - depth
    ov = 0.12 * P                         # ridge buried below the minor Ø (keeps turns apart: width < P)
    w_crest = P / 8
    w_root = w_crest + 2 * (depth + ov) * TAN30
    return {"H": H, "depth": depth, "r_maj": r_maj, "r_min": r_min, "r_root": r_min - ov,
            "w_crest": w_crest, "w_root": w_root}


def internal_thread_tool(D, P, z0, z1, clearance=0.15, lefthand=False):
    """Groove tool of an internal ISO thread along +Z covering z0 … z1 (the helical ridge clipped to the zone):
    cut it together with a hole at the tap drill / minor diameter (Hole feature, tapped type)."""
    pr = thread_profile(D, P, True, clearance)
    n_turns = int(math.ceil((z1 - z0 + 4 * P) / P)) + 1
    ridge = _thread_tooth(pr["r_root"], pr["r_maj"], P, n_turns, pr["w_root"], pr["w_crest"], z0 - 2 * P, lefthand)
    zone = cq.Solid.makeCylinder(pr["r_maj"] + 0.5, z1 - z0, cq.Vector(0, 0, z0))
    sol = _solids(ridge.intersect(zone).clean())
    if len(sol) != 1:
        raise FeatureError(f"Thread geometry could not be built for M{D:g} × {P:g}")
    return sol[0]


def _orient_z(shape, pos, d):
    """Rotate a shape built along +Z so +Z points along d, then move it to pos."""
    z = cq.Vector(0, 0, 1)
    d = d.normalized()
    if (d - z).Length > 1e-9:
        axis = z.cross(d)
        if axis.Length < 1e-9:
            shape = shape.rotate(cq.Vector(0, 0, 0), cq.Vector(1, 0, 0), 180)
        else:
            ang = math.degrees(math.acos(max(-1, min(1, z.dot(d)))))
            shape = shape.rotate(cq.Vector(0, 0, 0), axis, ang)
    return shape.translate(pos)


class _Frame:
    """Local thread frame: origin and axis; local shapes are built along +Z and placed with `place`."""

    def __init__(self, origin, d):
        self.o = cq.Vector(origin)
        self.z = cq.Vector(d).normalized()
        t = cq.Vector(0, 0, 1) if abs(self.z.z) < 0.9 else cq.Vector(1, 0, 0)
        self.x = t.cross(self.z).normalized()
        self.y = self.z.cross(self.x)

    def world(self, r, ang, z):
        return self.o + self.x * (r * math.cos(ang)) + self.y * (r * math.sin(ang)) + self.z * z

    def place(self, shape):
        return _orient_z(shape, self.o, self.z)


def _inside(shape, p):
    c = BRepClass3d_SolidClassifier(shape.wrapped, gp_Pnt(p.x, p.y, p.z), 1e-6)
    return c.State() == TopAbs_IN


def _material_at(shapes, fr, z, radii, n_ang=8):
    return any(_inside(s, fr.world(r, 2 * math.pi * k / n_ang + 0.3, z)) for s in shapes for r in radii
               for k in range(n_ang))


def _outer_radius(shape, fr, z, r_max, steps=80):
    """Largest radius (sampled from r_max down) at which `shape` has material at height z, or None."""
    for i in range(steps + 1):
        r = r_max * (1 - i / steps)
        if _material_at([shape], fr, z, [max(r, 1e-4)]):
            return r
    return None


def _inner_radius(shape, fr, z, r_max, steps=80):
    """Smallest radius (sampled from the axis outward) at which `shape` has material at height z, or None."""
    for i in range(steps + 1):
        r = r_max * i / steps
        if _material_at([shape], fr, z, [max(r, 1e-4)]):
            return r
    return None


# --------------------------------------------------------------------------- thread inputs

def face_thread_axis(state, item):
    """(body id, axis origin, axis dir, radius, vmin, vmax, internal) of a cylindrical face item."""
    spec = item if isinstance(item, dict) and "items" in item else {"items": [item]}
    found = resolve_faces(state, spec, "face")
    bid, faces = next(iter(found.items()))
    face = faces[0].wrapped
    s = BRepAdaptor_Surface(face)
    if s.GetType() != GeomAbs_Cylinder:
        raise FeatureError("Pick a cylindrical face for the thread")
    cyl = s.Cylinder()
    ax = cyl.Axis()
    lo, dr = ax.Location(), ax.Direction()
    o = cq.Vector(lo.X(), lo.Y(), lo.Z())
    d = cq.Vector(dr.X(), dr.Y(), dr.Z())
    umin, umax, vmin, vmax = BRepTools.UVBounds_s(face)
    p3, nv = gp_Pnt(), gp_Vec()
    BRepGProp_Face(face).Normal((umin + umax) / 2, (vmin + vmax) / 2, p3, nv)
    p = cq.Vector(p3.X(), p3.Y(), p3.Z())
    radial = (p - o) - d * (p - o).dot(d)
    internal = radial.dot(cq.Vector(nv.X(), nv.Y(), nv.Z())) < 0
    return bid, o, d, cyl.Radius(), vmin, vmax, internal


def _size_and_pitch(ctx, f, face_diameter=None, internal=False):
    """(D, P, size name or None)."""
    size = normalize_size(f.get("size")) if f.get("size") else None
    if f.get("size") and size is None:
        raise FeatureError(f"Unknown thread size '{f.get('size')}' (ISO metric M1.6 … M64)")
    if size is None and f.get("diameter") in (None, "") and face_diameter is not None:
        size = detect_size(face_diameter, internal)
        if size is None:
            raise FeatureError(f"No ISO metric size fits this Ø{face_diameter:.4g} face – choose a size")
    if size is not None:
        row = ISO_METRIC[size]
        D = row["D"]
        P = designation_pitch(f.get("size"))
        if f.get("pitch") not in (None, ""):
            P = ctx.ev(f.get("pitch"))
        if P is None:
            P = row["P"]
    else:
        D = ctx.ev(f.get("diameter"), 8)
        P = ctx.ev(f.get("pitch"), 1.25)
    require_positive("Thread diameter", D)
    require_positive("Pitch", P)
    if P > 0.35 * D:
        raise FeatureError(f"Pitch {P:g} is too large for a Ø{D:g} thread (at most {0.35 * D:.3g})")
    return D, P, size


def _thread_input(state, ctx, f):
    """Everything the thread needs: frame (axis), length L, D, P, internal, targets, face radius."""
    if f.get("face"):
        bid, o, d, r, vmin, vmax, internal = face_thread_axis(state, f["face"])
        flen = vmax - vmin
        start = o + d * vmin
        if f.get("flip"):
            start, d = o + d * vmax, -d
        if f.get("fullLength", True) in (True, "true", 1):
            off, L = 0.0, flen
        else:
            off = ctx.ev(f.get("offset"), 0) if f.get("offset") not in (None, "") else 0.0
            L = ctx.ev(f.get("length"), flen)
            if off < 0:
                raise FeatureError("Thread offset must be >= 0")
            if off + L > flen + 1e-6:
                raise FeatureError(f"Thread offset + length ({off + L:g}) exceed the face length ({flen:.4g})")
        D, P, size = _size_and_pitch(ctx, f, 2 * r, internal)
        return {"frame": _Frame(start + d * off, d), "L": L, "D": D, "P": P, "size": size, "internal": internal,
                "targets": [bid], "r_face": r, "start": start, "dir": d, "flen": flen, "off": off}
    if "face" in f and f.get("position") is None:
        # a dialog-made thread whose face was never picked (or was cleared)
        raise FeatureError("Select a cylindrical face (a shaft or a hole) for the thread")
    internal = bool(f.get("internal"))
    D, P, size = _size_and_pitch(ctx, f)
    L = ctx.ev(f.get("length"), 10)
    d = ctx.vec(f.get("direction"), (0, 0, 1))
    if d.Length < 1e-9:
        raise FeatureError("Thread direction must not be zero")
    return {"frame": _Frame(ctx.vec(f.get("position"), (0, 0, 0)), d), "L": L, "D": D, "P": P, "size": size,
            "internal": internal, "targets": list(f.get("targets") or []), "r_face": None,
            "start": ctx.vec(f.get("position"), (0, 0, 0)), "dir": d.normalized(), "flen": None, "off": 0.0}


# --------------------------------------------------------------------------- thread feature

def _overlaps(shape, probe):
    if not _bbox_overlap(shape, probe):
        return False
    try:
        return _volume(shape.intersect(probe)) > 1e-6
    except Exception:  # noqa: BLE001
        return False


def _rod(pr, P, L, lh):
    """Threaded rod of length L (local frame): core at the minor Ø plus the ridge, trimmed to [0, L]."""
    n_turns = int(math.ceil((L + 4 * P) / P)) + 1
    ridge = _thread_tooth(pr["r_root"], pr["r_maj"], P, n_turns, pr["w_root"], pr["w_crest"], -2 * P, lh)
    rod = ridge.intersect(cq.Solid.makeCylinder(pr["r_maj"] + 1, L)).fuse(
        cq.Solid.makeCylinder(pr["r_min"], L)).clean()
    sol = _solids(rod)
    if len(sol) != 1:
        raise FeatureError("Thread generation failed (try a different pitch/length)")
    return sol[0]


def f_thread(state, ctx, f):
    """Modelled ISO metric thread (see the module docstring)."""
    t = _thread_input(state, ctx, f)
    fr, L, D, P, internal = t["frame"], t["L"], t["D"], t["P"], t["internal"]
    require_positive("Thread length", L)
    if L / P > MAX_TURNS:
        raise FeatureError(f"Thread too long for this pitch ({L / P:.0f} turns, at most {MAX_TURNS})")
    clr = ctx.ev(f.get("clearance"), 0.15) if f.get("clearance") not in (None, "") else 0.15
    if clr < 0 or clr > P / 4:
        raise FeatureError(f"Print clearance must be between 0 and {P / 4:.3g} (P/4)")
    pr = thread_profile(D, P, internal, clr)
    r_maj, r_min = pr["r_maj"], pr["r_min"]
    if pr["r_root"] <= 0.05:
        raise FeatureError(f"Pitch {P:g} is too large for a Ø{D:g} thread")
    op = (f.get("operation") or "auto").lower()
    if op not in ("auto", "join", "cut", "new", "newbody", "new body"):
        raise FeatureError(f"Thread operation '{op}' is not supported (use Auto or New body)")
    lh = bool(f.get("leftHand"))
    if t["size"]:
        designation = t["size"] if abs(P - ISO_METRIC[t["size"]]["P"]) < 1e-9 else f"{t['size']}x{P:g}"
    else:
        designation = f"M{D:g}x{P:g}"
    o, z = fr.o, fr.z
    handles = {"kind": "thread", "start": list(t["start"].toTuple()), "axis": list(t["dir"].toTuple()),
               "faceLength": t["flen"], "offset": t["off"], "length": L, "radius": t["r_face"] or D / 2,
               "internal": internal}
    cosmetic = {"kind": "thread", "origin": list(o.toTuple()), "dir": list(z.toTuple()), "length": L,
                "rMajor": r_maj, "rMinor": r_min, "pitch": P, "internal": internal,
                "designation": designation, "body": t["targets"][0] if t["targets"] else None}
    state.status_info = {"thread": designation}
    if f.get("modeled", True) in (False, "false", 0):
        # cosmetic thread ("Modeled" off): no geometry, drawn by the viewer from the status
        state.tools[f["id"]] = {"shape": None, "op": None, "targets": t["targets"] or None, "handles": handles}
        state.status_info["cosmetic"] = [{**cosmetic, "modeled": False}]
        return

    # bodies the thread works on
    if t["targets"]:
        bodies = [state.body(b) for b in t["targets"]]
    else:
        probe = fr.place(cq.Solid.makeCylinder(r_maj + P, L))
        bodies = [b for b in state.bodies if _overlaps(b["shape"], probe)]
    if op.startswith("new") or not bodies:
        tool = fr.place(_rod(pr, P, L, lh))
        state.tools[f["id"]] = {"shape": tool, "op": "new", "targets": None, "handles": handles}
        if not op.startswith("new"):
            state.warnings.append("Thread: no body at the thread position – made as a separate threaded body")
        apply_operation(state, tool, "new", None, f["id"])
        return

    shapes = [b["shape"] for b in bodies]
    dz = min(0.3 * P, 0.25)
    R_out = max(r_maj, t["r_face"] or 0.0, D / 2) + max(0.5, 0.5 * P)
    if internal:
        probe_r = [0.5 * r_min, r_min, 0.5 * (r_min + r_maj), r_maj]
    else:
        probe_r = [r_min + 0.25 * pr["depth"], 0.5 * (r_min + r_maj), r_maj, 0.5 * (r_maj + R_out)]
    # free ends (nothing beyond the end of the thread zone): run the tool 1.5 P past them
    ext0 = 1.5 * P if not _material_at(shapes, fr, -dz, probe_r) else 0.0
    ext1 = 1.5 * P if not _material_at(shapes, fr, L + dz, probe_r) else 0.0
    z0, z1 = -ext0, L + ext1
    n_turns = int(math.ceil((z1 - z0 + 4 * P) / P)) + 1
    try:
        ridge = _thread_tooth(pr["r_root"], r_maj, P, n_turns, pr["w_root"], pr["w_crest"], z0 - 2 * P, lh)
    except FeatureError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise FeatureError(f"Thread geometry could not be built for Ø{D:g} × {P:g} – try another pitch") from exc

    affected = []
    tool_w = None
    for b in bodies:
        shape0 = b["shape"]
        v0 = _volume(shape0)
        shape = shape0
        if internal:
            r_h = _inner_radius(shape0, fr, L / 2, r_maj + P) if t["r_face"] is None else t["r_face"]
            zone = cq.Solid.makeCylinder(r_maj + 0.5, z1 - z0, cq.Vector(0, 0, z0))
            tool = ridge.intersect(zone)
            if r_h is None or r_h < r_min - 0.005:
                tool = tool.fuse(cq.Solid.makeCylinder(r_min, z1 - z0, cq.Vector(0, 0, z0)))
            tool = fr.place(tool.clean())
        else:
            r_s = t["r_face"] if t["r_face"] is not None else _outer_radius(shape0, fr, L / 2, R_out)
            if r_s is None:
                continue
            if r_s <= (D - 1.082532 * P) / 2 + 0.1 * pr["depth"]:
                # shaft modelled at the minor diameter (old convention): build it up to the major Ø first
                fill = cq.Solid.makeCylinder(r_maj + 0.01, L)
                if r_s > 0.35:
                    fill = fill.cut(cq.Solid.makeCylinder(r_s - 0.3, L + 2, cq.Vector(0, 0, -1)))
                shape = shape.fuse(fr.place(fill)).clean()
            ring = cq.Solid.makeCylinder(R_out, z1 - z0, cq.Vector(0, 0, z0)).cut(
                cq.Solid.makeCylinder(r_min, z1 - z0 + 2, cq.Vector(0, 0, z0 - 1)))
            tool = fr.place(ring.cut(ridge).clean())
        tool_w = tool if tool_w is None else tool_w
        res = shape.cut(tool).clean()
        sol = _solids(res)
        v1 = _volume(res)
        if not sol or abs(v1 - v0) <= _eps(v0) or v1 >= _volume(shape) - _eps(v0):
            raise FeatureError(f"Thread could not be cut into {b['name']} (the geometry kernel returned no change) – "
                               f"check that the face is at the thread diameter, or change the length slightly")
        affected.append(b["id"])
        for nb in state.set_shape_split(b, res)[1:]:
            affected.append(nb["id"])
    if not affected:
        raise FeatureError("Thread: no body material at the thread position")
    state.tools[f["id"]] = {"shape": tool_w, "op": "cut", "targets": [b["id"] for b in bodies], "handles": handles}
    _record_affected(state, f["id"], affected)


# --------------------------------------------------------------------------- coil

COIL_SHAPES = ("circle", "square", "triangle", "triangleInt")
COIL_TYPES = ("revHeight", "revPitch", "heightPitch", "spiral")


def _coil_dims(ctx, f):
    """(coil type, pitch, height, revolutions) from the coil type (or the legacy rule without one)."""
    ctype = f.get("coilType") or None
    if ctype is not None and ctype not in COIL_TYPES:
        raise FeatureError(f"Unknown coil type '{ctype}' (use revHeight | revPitch | heightPitch | spiral)")
    if ctype == "revHeight":
        turns = require_positive("Revolutions", ctx.ev(f.get("turns"), 5))
        H = require_positive("Coil height", ctx.ev(f.get("height"), 25))
        return ctype, H / turns, H, turns
    if ctype in ("revPitch", "spiral"):
        turns = require_positive("Revolutions", ctx.ev(f.get("turns"), 5))
        P = require_positive("Pitch", ctx.ev(f.get("pitch"), 5))
        return ctype, P, (0.0 if ctype == "spiral" else P * turns), turns
    if ctype == "heightPitch":
        P = require_positive("Pitch", ctx.ev(f.get("pitch"), 5))
        H = require_positive("Coil height", ctx.ev(f.get("height"), 25))
        return ctype, P, H, H / P
    # legacy: height wins over revolutions
    P = require_positive("Pitch", ctx.ev(f.get("pitch"), 5))
    if f.get("height") not in (None, ""):
        H = require_positive("Coil height", ctx.ev(f.get("height")))
    else:
        H = P * require_positive("Revolutions", ctx.ev(f.get("turns"), 5))
    return None, P, H, H / P


def _coil_frame(state, ctx, f):
    """(origin, axis) of the coil: a picked base plane (axis = its normal, the centre projected onto it, `flip`
    reverses the axis), else the position / direction vectors."""
    if f.get("plane"):
        pl = resolve_plane(state, ctx, f["plane"])
        n = cq.Vector(*pl.normal)
        o = cq.Vector(*pl.origin)
        p = ctx.vec(f.get("position"), tuple(pl.origin)) if f.get("position") is not None else o
        p = p - n * (p - o).dot(n)
        return p, (-n if f.get("flip") else n)
    origin = ctx.vec(f.get("position"), (0, 0, 0))
    axis = ctx.vec(f.get("direction"), (0, 0, 1))
    if axis.Length < 1e-9:
        raise FeatureError("Coil axis must not be zero")
    return origin, (-axis if f.get("flip") else axis)


def f_coil(state, ctx, f):
    """Helical coil / spring ("Coil"). diameter = coil diameter (see sectionPosition), section = section
    size. coilType revHeight | revPitch | heightPitch | spiral (flat, in the base plane); `angle` tapers the
    coil (degrees, + = widening along the axis; not for spiral)."""
    D = require_positive("Coil diameter", ctx.ev(f.get("diameter"), 20))
    sec = require_positive("Section size", ctx.ev(f.get("section"), 2))
    ctype, pitch, H, turns = _coil_dims(ctx, f)
    spiral = ctype == "spiral"
    ang = ctx.ev(f.get("angle"), 0) if f.get("angle") not in (None, "") and not spiral else 0.0
    if not -80 <= ang <= 80:
        raise FeatureError("Coil taper angle must be between -80° and 80°")
    shp = f.get("shape") or "circle"
    if shp == "triangleExt":
        shp = "triangle"
    if shp not in COIL_SHAPES:
        raise FeatureError(f"Unknown coil section '{shp}' (use circle | square | triangle | triangleInt)")
    pos = f.get("sectionPosition") or "center"
    if pos not in ("center", "inside", "outside"):
        raise FeatureError(f"Unknown section position '{pos}' (use inside | center | outside)")
    if turns > 2000:
        raise FeatureError("Too many revolutions (at most 2000)")
    # radial extent of the section towards / away from the axis
    h = sec * math.sqrt(3) / 2
    inner, outer = {"circle": (sec / 2, sec / 2), "square": (sec / 2, sec / 2),
                    "triangle": (h / 3, 2 * h / 3), "triangleInt": (2 * h / 3, h / 3)}[shp]
    r = D / 2
    rc = r - outer if pos == "inside" else r + inner if pos == "outside" else r
    if rc - inner <= 1e-6:
        raise FeatureError(f"Section ({sec:g}) is too large for a Ø{D:g} coil – it would cross the axis")
    if ang and rc + H * math.tan(math.radians(ang)) - inner <= 1e-6:
        raise FeatureError(f"Taper angle {ang:g}° makes the coil cross its axis before the end – reduce the "
                           f"angle or the height")
    if pitch <= sec * 1.001:
        raise FeatureError("Pitch must be larger than the section size (coils would overlap)")
    lh = bool(f.get("leftHand"))
    origin, axis = _coil_frame(state, ctx, f)
    build = (lambda rr: _spiral_solid(rr, sec, shp, pitch, turns, lh)) if spiral else \
        (lambda rr: _coil_solid(rr, sec, shp, pitch, H, lh, ang))
    tool = _orient_z(build(rc), origin, axis)
    op = (f.get("operation") or "new").lower()
    hd = {"kind": "coil", "origin": list(origin.toTuple()), "axis": list(axis.normalized().toTuple())}
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": f.get("targets"), "handles": hd}
    if op not in ("join", "cut", "intersect"):
        apply_operation(state, tool, op, f.get("targets"), f["id"])
        return
    snap = [dict(b) for b in state.bodies]
    try:
        apply_operation(state, tool, op, f.get("targets"), f["id"])
        return
    except FeatureError as exc:
        if "geometry kernel" not in str(exc):
            raise
        first = exc
    # tangent / coincident contact with the body: retry once with the coil nudged 0.002 mm outward
    state.bodies = snap
    tool = _orient_z(build(rc + 0.002), origin, axis)
    try:
        apply_operation(state, tool, op, f.get("targets"), f["id"])
    except FeatureError:
        state.bodies = snap
        raise FeatureError("Coil touches the body tangentially – change the diameter or the section "
                           "position slightly") from first
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": f.get("targets"), "handles": hd}
    state.warnings.append("Coil touched the body exactly; it was moved 0.002 mm outward so the boolean could succeed")


def _tapered_helix(P, H, r, ang, lh):
    """Conical helix of axial pitch P and height H starting at radius r (one edge per turn)."""
    c = math.cos(math.radians(ang))
    k_r = math.tan(math.radians(ang))
    n = int(math.floor(H / P + 1e-9))
    rest = H - n * P
    mw = BRepBuilderAPI_MakeWire()
    for k in range(n):
        mw.Add(cq.Wire.makeHelix(P / c, P / c, r + k * P * k_r, center=cq.Vector(0, 0, k * P), angle=ang,
                                 lefthand=lh).Edges()[0].wrapped)
    if rest > 1e-6:
        mw.Add(cq.Wire.makeHelix(P / c, rest / c, r + n * P * k_r, center=cq.Vector(0, 0, n * P), angle=ang,
                                 lefthand=lh).Edges()[0].wrapped)
    return cq.Wire(mw.Wire())


def _section(shp, sec, c, radial, up, tangent):
    """Section wire centred at c: `radial` points away from the axis, `up` across it, `tangent` = sweep start."""
    hh = sec * math.sqrt(3) / 2
    if shp == "square":
        return cq.Wire.makePolygon([c + radial * (sx * sec / 2) + up * (sy * sec / 2)
                                    for sx, sy in ((-1, -1), (1, -1), (1, 1), (-1, 1))], close=True)
    if shp in ("triangle", "triangleInt"):   # apex away from (triangle) or towards (triangleInt) the axis
        s = 1 if shp == "triangle" else -1
        return cq.Wire.makePolygon([c + radial * (-s * hh / 3) - up * (sec / 2), c + radial * (s * 2 * hh / 3),
                                    c + radial * (-s * hh / 3) + up * (sec / 2)], close=True)
    return cq.Wire.makeCircle(sec / 2, c, tangent)


def _finish_sweep(coil, what="Coil"):
    if not coil.isValid():
        coil = coil.fix()
    sol = _solids(coil)
    if len(sol) != 1 or _volume(coil) <= 0:
        raise FeatureError(f"{what} geometry could not be built (check pitch and section size)")
    return sol[0]


def _coil_solid(rc, sec, shp, pitch, H, lh, ang=0.0):
    helix = _tapered_helix(pitch, H, rc, ang, lh) if ang else _helix_wire(pitch, H, rc, lh)
    c = cq.Vector(rc, 0, 0)
    prof = _section(shp, sec, c, cq.Vector(1, 0, 0), cq.Vector(0, 0, 1), cq.Vector(0, 1, 0))
    return _finish_sweep(cq.Solid.sweep(prof, [], helix, True, True))


def _spiral_solid(rc, sec, shp, pitch, turns, lh):
    """Flat Archimedean spiral in the XY plane: radius rc + pitch * revolutions (coil type Spiral).

    The path is 8 three-point arcs per turn (on the spiral; volume within 0.1 % of the true spiral). One long
    spline path swept in Frenet mode tessellated 2-4x slower, which made the dialog preview time out."""
    per = 8
    sgn = -1 if lh else 1

    def pt(t):
        th, rr = 2 * math.pi * t, rc + pitch * t
        return cq.Vector(rr * math.cos(th), sgn * rr * math.sin(th), 0)

    n = max(int(math.ceil(turns * per)), 4)
    ts = [turns * i / n for i in range(n + 1)]
    path = cq.Wire.assembleEdges([cq.Edge.makeThreePointArc(pt(a), pt((a + b) / 2), pt(b)) for a, b in zip(ts, ts[1:])])
    k = pitch / (2 * math.pi)
    tan0 = cq.Vector(k, sgn * rc, 0).normalized()
    radial = cq.Vector(0, 0, 1).cross(tan0).normalized() * -sgn
    if radial.x < 0:
        radial = -radial
    prof = _section(shp, sec, cq.Vector(rc, 0, 0), radial, cq.Vector(0, 0, 1), tan0)
    return _finish_sweep(cq.Solid.sweep(prof, [], path, True, False, transitionMode="transformed"), "Spiral")


HANDLERS = {"thread": f_thread, "coil": f_coil}
