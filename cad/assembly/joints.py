"""Joints (Stage 5A): place components relative to each other with joints, after the timeline.

Project format (top level, next to `components`):

    "joints": [{"id": "j1", "name": "Hinge",
                "type": "rigid" | "revolute" | "slider" | "cylindrical" | "pin_slot" | "planar" | "ball",
                "a": {"component": "c2", "origin": <joint origin>},      # A moves onto B
                "b": {"component": "c1", "origin": <joint origin>},
                "flip": false, "angle": "0", "offset": [0, 0, "0"],    # alignment of the two frames (in B's frame)
                "axis": "z" | "x" | "y",                               # revolute / slider / cylindrical motion axis
                "value": {"rot": "30", "slide": "0"},                  # current position of the free DOF (expressions)
                "limits": {"rot": {"min": "0", "max": "110", "rest": "0"}},   # 5B: values are clamped, a warning names the joint
                "asBuilt": false, "suppressed": false}],
    "rigidGroups": [["c1", "c3"], ...]           # (or {"id", "name", "components": [...], "suppressed"})

Joint origin (in the frame of its component, resolved on the bodies of that component after the timeline, so it
follows parameter changes through Stage 3 face / edge names):
    {"kind": "face_center",   "face": face item}          planar face: centre + outward normal; cylinder / cone:
                                                           point on the axis + axis; sphere: centre
    {"kind": "circle_center", "edge": edge item, "face"?}  circle centre; Z = the face's normal (else the axis)
    {"kind": "edge_mid",      "edge": edge item, "face"?}  edge midpoint; Z = the face's normal, X along the edge
    {"kind": "vertex", "p": [x,y,z], "face"?}             nearest vertex (of the face when given)
    {"kind": "point", "p": [x,y,z], "z"?: [..], "x"?: [..]} a fixed frame (expressions allowed)
    {"kind": "joint_origin", "id": fid}                    a `joint_origin` timeline feature
  + "zFlip": true (reverse Z), "xRef": edge item | [x,y,z] (X along that direction).
  Without "face" / "edge" keys the origin dict itself is the face (face_center) / edge item.
  Default X: the component's X projected onto the plane normal to Z (its Y when Z is along X); edge directions
  and axes have a canonical sign (largest component positive), so similar parts get similar frames.

Alignment: by default the two frames mate (A's Z opposes B's Z, X axes agree: face to face); `flip` makes the Z
axes agree instead. `angle` turns A about Z, `offset` shifts it (B's joint frame).
    world_A = world_B . frameB . T(offset) . Rz(angle) . motion(value) . Mate . frameA^-1
As-built (`asBuilt: true`): only B's origin is used; A keeps its captured position relative to B at value 0:
    world_A = world_B . frameB . motion(value) . frameB^-1 . P_B^-1 . P_A     (P = captured `position` matrices)

Degrees of freedom (value keys, motion axes in the joint frame):
    rigid -, revolute rot (axis), slider slide (axis), cylindrical rot + slide (axis), pin_slot rot (Z) + slide (X),
    planar slide (X) + slide2 (Y) + rot (Z), ball pitch (X) + yaw (Y) + rot (Z) (R = Rz(rot) Ry(yaw) Rx(pitch)).

Solver: a tree from the grounded components (and the root component); every joint / rigid group is an edge
(A = B . K). A breadth-first walk places each component once; an edge whose two components are already placed
closes a loop (or ties two grounded components) and is an error naming the joint (closed loops are not supported).
Components not reached from a grounded one form islands: the first component of an island (file order) stays where
it was captured and the rest follow it. A joint that fails (lost origin, bad expression) is an error and drives
nothing. Moving / driving joints never rebuilds geometry: only placements change.
"""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cone, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane, GeomAbs_Sphere, GeomAbs_Torus

from ..core import assembly, naming, refs
from ..core.state import FeatureError

TYPES = ("rigid", "revolute", "slider", "cylindrical", "pin_slot", "planar", "ball")
ORIGIN_KINDS = ("face_center", "circle_center", "edge_mid", "vertex", "point", "joint_origin")
AXES = {"x": np.array([1.0, 0, 0]), "y": np.array([0, 1.0, 0]), "z": np.array([0, 0, 1.0])}


class JointError(Exception):
    pass


# --------------------------------------------------------------------------- small matrix helpers

def _unit(v):
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else None


def canonical(d):
    """Direction with a fixed sign: its largest component is positive."""
    d = np.asarray(d, float)
    k = int(np.argmax(np.abs(d) + np.array([2e-9, 1e-9, 0])))   # ties: X before Y before Z
    return -d if d[k] < 0 else d


def default_x(z):
    """X for a frame with normal z: world X projected onto the plane, else world Y."""
    for ax in (AXES["x"], AXES["y"]):
        x = ax - float(ax @ z) * z
        if np.linalg.norm(x) > 0.1:
            return x / np.linalg.norm(x)
    return AXES["x"]


def frame(o, z, x=None):
    """4x4 (columns X, Y, Z, origin) from an origin, a Z direction and an approximate X."""
    z = _unit(z)
    if z is None:
        z = AXES["z"]
    xx = None
    if x is not None:
        x = np.asarray(x, float)
        xx = _unit(x - float(x @ z) * z)
    if xx is None:
        xx = default_x(z)
    y = np.cross(z, xx)
    M = np.eye(4)
    M[:3, 0], M[:3, 1], M[:3, 2], M[:3, 3] = xx, y, z, np.asarray(o, float)
    return M


def rot(axis, deg):
    a = _unit(axis)
    th = math.radians(deg)
    K = np.array([[0, -a[2], a[1]], [a[2], 0, -a[0]], [-a[1], a[0], 0]])
    M = np.eye(4)
    M[:3, :3] = np.eye(3) + math.sin(th) * K + (1 - math.cos(th)) * (K @ K)
    return M


def trans(v):
    M = np.eye(4)
    M[:3, 3] = np.asarray(v, float)
    return M


MATE = rot([1, 0, 0], 180.0)


# --------------------------------------------------------------------------- DOF per type

def dof_of(j) -> list:
    """[(value key, 'rot' | 'slide', axis in the joint frame)] of a joint."""
    t = j.get("type")
    ax = AXES.get(str(j.get("axis") or "z").lower(), AXES["z"])
    if t == "revolute":
        return [("rot", "rot", ax)]
    if t == "slider":
        return [("slide", "slide", ax)]
    if t == "cylindrical":
        return [("rot", "rot", ax), ("slide", "slide", ax)]
    if t == "pin_slot":
        return [("rot", "rot", AXES["z"]), ("slide", "slide", AXES["x"])]
    if t == "planar":
        return [("slide", "slide", AXES["x"]), ("slide2", "slide", AXES["y"]), ("rot", "rot", AXES["z"])]
    if t == "ball":
        return [("pitch", "rot", AXES["x"]), ("yaw", "rot", AXES["y"]), ("rot", "rot", AXES["z"])]
    return []


def motion(j, q: dict) -> np.ndarray:
    """Motion of the free DOF at values q {key: number} (4x4 in the joint frame)."""
    t = j.get("type")
    d = {k: (kind, ax) for k, kind, ax in dof_of(j)}
    g = lambda k: float(q.get(k, 0.0) or 0.0)   # noqa: E731
    if t in ("revolute",):
        return rot(d["rot"][1], g("rot"))
    if t == "slider":
        return trans(d["slide"][1] * g("slide"))
    if t == "cylindrical":
        return trans(d["slide"][1] * g("slide")) @ rot(d["rot"][1], g("rot"))
    if t == "pin_slot":
        return trans(AXES["x"] * g("slide")) @ rot(AXES["z"], g("rot"))
    if t == "planar":
        return trans(AXES["x"] * g("slide") + AXES["y"] * g("slide2")) @ rot(AXES["z"], g("rot"))
    if t == "ball":
        return rot(AXES["z"], g("rot")) @ rot(AXES["y"], g("yaw")) @ rot(AXES["x"], g("pitch"))
    return np.eye(4)


# --------------------------------------------------------------------------- joint origins

def _num(v, values):
    try:
        return assembly._num(v, values)
    except Exception as exc:  # noqa: BLE001
        raise JointError(f"bad value {v!r} ({exc})") from None


def _vec3(v, values, what):
    if not isinstance(v, (list, tuple)) or len(v) != 3:
        raise JointError(f"{what} must be [x, y, z]")
    return np.array([_num(x, values) for x in v], float)


def _xyz(p):
    return np.array([p.X(), p.Y(), p.Z()], float)


def _face_of(it, bodies, cache):
    if not isinstance(it, dict):
        raise JointError("no face given")
    ent, why = refs._match_face_item(it, bodies, cache)
    if ent is None:
        raise JointError("face reference lost – reselect" + (f" ({why})" if why and why != "lost" else ""))
    return ent["f"]


def _edge_of(it, bodies, cache):
    if not isinstance(it, dict):
        raise JointError("no edge given")
    ent, why = refs._match_edge_item(it, bodies, cache)
    if ent is None:
        raise JointError("edge reference lost – reselect" + (f" ({why})" if why and why != "lost" else ""))
    return ent["e"]


def _centroid(face):
    return np.asarray(naming._centroid(face.wrapped), float)


def _face_normal(face, p=None):
    n = naming.outward_normal(face.wrapped, p)
    n = _unit(n)
    if n is None:
        raise JointError("the face has no normal there")
    return n


def _face_center_frame(face):
    """(origin, z) of a face: planar centre + outward normal; axis point + canonical axis for revolved faces."""
    s = BRepAdaptor_Surface(face.wrapped)
    t = s.GetType()
    c = _centroid(face)
    if t == GeomAbs_Plane:
        return c, _face_normal(face, c)
    if t in (GeomAbs_Cylinder, GeomAbs_Cone, GeomAbs_Torus):
        ax = (s.Cylinder() if t == GeomAbs_Cylinder else s.Cone() if t == GeomAbs_Cone else s.Torus()).Axis()
        loc, d = _xyz(ax.Location()), canonical(_xyz(ax.Direction()))
        if t == GeomAbs_Torus:
            return loc, d
        return loc + float((c - loc) @ d) * d, d
    if t == GeomAbs_Sphere:
        return _xyz(s.Sphere().Location()), AXES["z"].copy()
    return c, _face_normal(face, c)


def _curve(edge):
    return BRepAdaptor_Curve(edge.wrapped)


def resolve_origin(spec, bodies, values=None, jorigins=None, cache=None) -> np.ndarray:
    """Joint origin spec -> 4x4 frame in the component's frame (bodies = that component's bodies)."""
    if not isinstance(spec, dict):
        raise JointError("no joint origin selected")
    kind = spec.get("kind")
    cache = {} if cache is None else cache
    x = None
    if kind == "point":
        o = _vec3(spec.get("p", [0, 0, 0]), values, "point")
        z = _vec3(spec["z"], values, "z") if spec.get("z") is not None else AXES["z"]
        x = _vec3(spec["x"], values, "x") if spec.get("x") is not None else None
    elif kind == "joint_origin":
        jo = (jorigins or {}).get(spec.get("id"))
        if jo is None:
            raise JointError(f"joint origin '{spec.get('id')}' not found")
        M = np.asarray(jo["frame"], float).reshape(4, 4)
        o, z, x = M[:3, 3], M[:3, 2], M[:3, 0]
    else:
        if not bodies:
            raise JointError("the component has no bodies")
        if kind == "face_center":
            face = _face_of(spec.get("face") if isinstance(spec.get("face"), dict) else spec, bodies, cache)
            o, z = _face_center_frame(face)
        elif kind in ("circle_center", "edge_mid"):
            edge = _edge_of(spec.get("edge") if isinstance(spec.get("edge"), dict) else spec, bodies, cache)
            face = _face_of(spec["face"], bodies, cache) if isinstance(spec.get("face"), dict) else None
            c = _curve(edge)
            ct = c.GetType()
            if kind == "circle_center":
                if ct != GeomAbs_Circle:
                    raise JointError("the edge is not a circle or arc")
                circ = c.Circle()
                o = _xyz(circ.Location())
                axis = canonical(_xyz(circ.Axis().Direction()))
                z = axis
                if face is not None and BRepAdaptor_Surface(face.wrapped).GetType() == GeomAbs_Plane:
                    z = _face_normal(face)
            else:
                o = _xyz(c.Value((c.FirstParameter() + c.LastParameter()) / 2))
                ed = canonical(_xyz(c.Line().Direction())) if ct == GeomAbs_Line else None
                if face is not None:
                    z = _face_normal(face, o)
                    x = ed
                elif ed is not None:
                    z = ed
                elif ct == GeomAbs_Circle:
                    z = canonical(_xyz(c.Circle().Axis().Direction()))
                else:
                    z = AXES["z"]
        elif kind == "vertex":
            p = _vec3(spec.get("p"), values, "vertex")
            face = _face_of(spec["face"], bodies, cache) if isinstance(spec.get("face"), dict) else None
            verts = face.Vertices() if face is not None else [v for b in bodies for v in b["shape"].Vertices()]
            if not verts:
                raise JointError("no vertex found")
            pts = [np.array(v.toTuple(), float) for v in verts]
            k = int(np.argmin([np.linalg.norm(q - p) for q in pts]))
            if face is None:
                diag = max(b["shape"].BoundingBox().DiagonalLength for b in bodies)
                if np.linalg.norm(pts[k] - p) > max(refs.REF_TOL_ABS, refs.REF_TOL_REL * diag):
                    raise JointError("vertex reference lost – reselect")
            o = pts[k]
            z = _face_normal(face, o) if face is not None else AXES["z"]
        else:
            raise JointError(f"unknown joint origin kind {kind!r}")
    z = _unit(z)
    if z is None:
        raise JointError("the joint origin has no direction")
    xr = spec.get("xRef")
    if isinstance(xr, dict) and bodies:
        e = _edge_of(xr, bodies, cache)
        c = _curve(e)
        if c.GetType() != GeomAbs_Line:
            raise JointError("the X reference edge is not straight")
        x = canonical(_xyz(c.Line().Direction()))
    elif isinstance(xr, (list, tuple)):
        x = _vec3(xr, values, "xRef")
    if spec.get("zFlip"):
        z = -z
    if x is not None and abs(float(_unit(x) @ z)) > 0.999:
        x = None
    return frame(o, z, x)


# --------------------------------------------------------------------------- solver

def _comp_label(comps, cid):
    if cid == assembly.ROOT:
        return "Root"
    return (comps.get(cid) or {}).get("name") or cid


def _jlabel(j):
    return j.get("name") or j.get("id") or "joint"


def _groups(project):
    out = []
    for k, g in enumerate(project.get("rigidGroups") or []):
        if isinstance(g, list):
            g = {"id": f"rg{k + 1}", "components": g}
        if not isinstance(g, dict):
            continue
        out.append({"id": str(g.get("id") or f"rg{k + 1}"), "name": g.get("name"), "components": [str(c) for c in g.get("components") or []],
                    "suppressed": bool(g.get("suppressed"))})
    return out


def has_joints(project) -> bool:
    return isinstance(project, dict) and bool(project.get("joints") or project.get("rigidGroups"))


def driven_components(project) -> set:
    """Components a joint / rigid group may move (file only: used for the rebuild cache salt and the
    cross-component rule, so joint values never change it)."""
    comps = assembly.components_of(project)
    out = set()
    for j in project.get("joints") or []:
        if isinstance(j, dict) and not j.get("suppressed"):
            for side in ("a", "b"):
                c = (j.get(side) or {}).get("component") if isinstance(j.get(side), dict) else None
                if c in comps and not comps[c].get("grounded"):
                    out.add(c)
    for g in _groups(project):
        if not g["suppressed"]:
            out |= {c for c in g["components"] if c in comps and not comps[c].get("grounded")}
    return out


def _values_of(j, values):
    v = j.get("value") if isinstance(j.get("value"), dict) else {}
    out = {}
    for k, _kind, _ax in dof_of(j):
        out[k] = _num(v.get(k, 0), values)
    return out


def _limits_of(j, values):
    """{key: {min, max, rest}} numbers (None = unbounded / unset) of the DOF keys a joint has."""
    lim = j.get("limits") if isinstance(j.get("limits"), dict) else {}
    out = {}
    for k, _kind, _ax in dof_of(j):
        L = lim.get(k)
        if not isinstance(L, dict):
            continue
        d = {n: (None if L.get(n) in (None, "") else _num(L.get(n), values)) for n in ("min", "max", "rest")}
        if d["min"] is not None and d["max"] is not None and d["min"] > d["max"]:
            raise JointError(f"limit of {k}: min {d['min']:g} is above max {d['max']:g}")
        if any(v is not None for v in d.values()):
            out[k] = d
    return out


def _clamp(v, L):
    if not L:
        return v
    if L.get("min") is not None and v < L["min"]:
        v = L["min"]
    if L.get("max") is not None and v > L["max"]:
        v = L["max"]
    return v


def _fmt(v):
    return f"{v:.6g}"


def solve(project, values, state, overrides=None):
    """(mats {cid: 4x4} for the components the joints place, report {"joints", "rigidGroups", "motionLinks"}).
    `overrides` {joint id: {key: number}} replace the stored values (collision stop / drive paths).
    Cached on the state per (joints, groups, links, components, values, overrides)."""
    key = hashlib.sha1(json.dumps([project.get("joints"), project.get("rigidGroups"), project.get("motionLinks"),
                                   project.get("components"), values, overrides],
                                  sort_keys=True, default=str).encode()).hexdigest()
    cached = getattr(state, "_joint_solve", None) if state is not None else None
    if cached and cached[0] == key:
        return cached[1]
    res = _solve(project, values or {}, state, overrides)
    if state is not None:
        try:
            state._joint_solve = (key, res)
        except Exception:  # noqa: BLE001
            pass
    return res


def solver(project, values, state):
    """assembly.placements(solver=...) hook."""
    return solve(project, values, state)[0]


def report(project, values, state):
    return solve(project, values, state)[1]


def _prep(project, values, state):
    """Everything that does not depend on the joint VALUES: the origins resolved on the bodies (the slow part: face /
    edge matching), so driving a joint along a path resolves them once. Cached on the state."""
    key = hashlib.sha1(json.dumps([[{k: v for k, v in j.items() if k not in ("value", "limits")} if isinstance(j, dict) else j
                                    for j in project.get("joints") or []],
                                   project.get("rigidGroups"), project.get("components"), values],
                                  sort_keys=True, default=str).encode()).hexdigest()
    cached = getattr(state, "_joint_prep", None) if state is not None else None
    if cached and cached[0] == key:
        return cached[1]
    comps = assembly.components_of(project)
    known = set(comps) | {assembly.ROOT}
    captured = {cid: assembly.position_matrix(c.get("position"), values) for cid, c in comps.items()}
    captured[assembly.ROOT] = np.eye(4)
    bmap = assembly.body_components(project, state) if state is not None else {}
    bodies_of = {}
    for b in (state.bodies if state is not None else []):
        bodies_of.setdefault(bmap.get(b["id"], assembly.ROOT), []).append(b)
    jorigins = getattr(state, "joint_origins", {}) if state is not None else {}
    cache = {}
    items = []   # joints: {j, r (base report), ca, cb, L, R, ok}
    for j in project.get("joints") or []:
        if not isinstance(j, dict):
            continue
        r = {"id": j.get("id"), "name": _jlabel(j), "type": j.get("type"), "status": "ok"}
        a = j.get("a") if isinstance(j.get("a"), dict) else {}
        b = j.get("b") if isinstance(j.get("b"), dict) else {}
        r["a"], r["b"] = a.get("component"), b.get("component")
        r["dof"] = [{"key": k, "kind": kind, "axis": [float(x) for x in ax]} for k, kind, ax in dof_of(j)]
        it = {"j": j, "r": r, "ca": a.get("component"), "cb": b.get("component"), "ok": False}
        items.append(it)
        if j.get("suppressed"):
            r["status"] = "suppressed"
            continue
        try:
            if j.get("type") not in TYPES:
                raise JointError(f"unknown joint type {j.get('type')!r}")
            ca, cb = a.get("component"), b.get("component")
            for side, c in (("A", ca), ("B", cb)):
                if c is None or c not in known:
                    raise JointError(f"component {side} " + (f"'{c}' does not exist" if c is not None else "is not selected"))
            if ca == cb:
                raise JointError("both sides are in the same component")
            try:
                FB = resolve_origin(b.get("origin"), bodies_of.get(cb, []), values, jorigins, cache)
            except JointError as exc:
                raise JointError(f"origin on {_comp_label(comps, cb)}: {exc}") from None
            if j.get("asBuilt"):
                L = FB
                R = np.linalg.inv(FB) @ assembly.invert(captured[cb]) @ captured[ca]
            else:
                try:
                    FA = resolve_origin(a.get("origin"), bodies_of.get(ca, []), values, jorigins, cache)
                except JointError as exc:
                    raise JointError(f"origin on {_comp_label(comps, ca)}: {exc}") from None
                off = j.get("offset") or [0, 0, 0]
                off = _vec3(off, values, "offset") if isinstance(off, (list, tuple)) else np.array([0, 0, _num(off, values)])
                L = FB @ trans(off) @ rot(AXES["z"], _num(j.get("angle", 0), values))
                R = (np.eye(4) if j.get("flip") else MATE) @ assembly.invert(FA)
                r["frameA"] = assembly.flat(FA)
            r["frameB"] = assembly.flat(FB)
            it.update(L=L, R=R, ok=True)
        except (JointError, FeatureError) as exc:
            r["status"] = "error"
            r["message"] = f"Joint '{_jlabel(j)}': {exc}"
    prep = {"comps": comps, "known": known, "captured": captured, "items": items}
    if state is not None:
        try:
            state._joint_prep = (key, prep)
        except Exception:  # noqa: BLE001
            pass
    return prep


def _link_graph(project, joint_items, values):
    """Validate the motion links: ([ok links], [link reports]); loops, unknown joints / keys and a DOF driven twice are
    errors naming the link (those links do nothing)."""
    reps, good = [], []
    byid = {str(it["j"].get("id")): it for it in joint_items}
    taken = {}
    for k, ln in enumerate(project.get("motionLinks") or []):
        if not isinstance(ln, dict):
            continue
        lid = str(ln.get("id") or f"ml{k + 1}")
        name = ln.get("name") or lid
        r = {"id": lid, "name": name, "status": "ok", "a": ln.get("a"), "b": ln.get("b")}
        reps.append(r)
        if ln.get("suppressed"):
            r["status"] = "suppressed"
            continue
        try:
            ends = []
            for side in ("a", "b"):
                e = ln.get(side) if isinstance(ln.get(side), dict) else {}
                jid, key = str(e.get("joint")), e.get("key")
                if jid not in byid:
                    raise JointError(f"joint {side.upper()} " + ("is not selected" if e.get("joint") is None else f"'{jid}' does not exist"))
                keys = [d[0] for d in dof_of(byid[jid]["j"])]
                if key not in keys:
                    raise JointError(f"joint '{byid[jid]['r']['name']}' has no motion '{key}'" + (f" (it has {', '.join(keys)})" if keys else " (it is rigid)"))
                ends.append((jid, key))
            if ends[0] == ends[1]:
                raise JointError("it links a motion to itself")
            if ends[1] in taken:
                raise JointError(f"{byid[ends[1][0]]['r']['name']} {ends[1][1]} is already driven by link '{taken[ends[1]]}'")
            ratio = _num(ln.get("ratio", 1), values)
            offs = _num(ln.get("offset", 0) or 0, values)
            taken[ends[1]] = name
            good.append({"id": lid, "r": r, "a": ends[0], "b": ends[1], "ratio": ratio, "offset": offs})
        except (JointError, FeatureError) as exc:
            r["status"] = "error"
            r["message"] = f"Motion link '{name}': {exc}"
    # loops: every link that lies on a cycle is an error (links downstream of a loop are fine)
    indeg = {}
    for ln in good:
        indeg[ln["a"]] = indeg.get(ln["a"], 0)
        indeg[ln["b"]] = indeg.get(ln["b"], 0) + 1
    queue = [n for n, d in indeg.items() if d == 0]
    done = set()
    while queue:
        n = queue.pop()
        done.add(n)
        for ln in good:
            if ln["a"] == n:
                indeg[ln["b"]] -= 1
                if indeg[ln["b"]] == 0:
                    queue.append(ln["b"])
    rest = [ln for ln in good if ln["a"] not in done and ln["b"] not in done]
    while True:   # prune links that only lead out of the loops: what remains is the cycles
        heads = {ln["a"] for ln in rest}
        keep = [ln for ln in rest if ln["b"] in heads]
        if len(keep) == len(rest):
            break
        rest = keep
    if rest:
        names = " -> ".join(byid[ln["a"][0]]["r"]["name"] for ln in rest)
        for ln in rest:
            ln["r"]["status"] = "error"
            ln["r"]["message"] = f"Motion link '{ln['r']['name']}' is part of a loop ({names}): a link chain must not come back to where it started"
        good = [ln for ln in good if ln not in rest]
    return good, reps


def _solve(project, values, state, overrides=None):
    prep = _prep(project, values, state)
    comps, known, captured = prep["comps"], prep["known"], prep["captured"]
    grounded = [assembly.ROOT] + [cid for cid, c in comps.items() if c.get("grounded")]

    # ---- joint values: stored (or overridden) -> motion links -> limits
    jitems = [dict(it, r=dict(it["r"])) for it in prep["items"]]
    for it in jitems:
        it["q"], it["lim"], it["warn"] = None, {}, []
        r, j = it["r"], it["j"]
        if r["status"] != "ok":
            continue
        try:
            it["q"] = _values_of(j, values)
            it["lim"] = _limits_of(j, values)
            for k, v in ((overrides or {}).get(str(j.get("id"))) or {}).items():
                if k in it["q"]:
                    it["q"][k] = float(v)
        except (JointError, FeatureError) as exc:
            r["status"], r["message"] = "error", f"Joint '{_jlabel(j)}': {exc}"
    live = [it for it in jitems if it["q"] is not None]
    byid = {str(it["j"].get("id")): it for it in live}
    links, lreports = _link_graph(project, live, values)
    linked = {}
    # clamp the free values first, then walk the links in order (a -> b), clamping what they drive
    for it in live:
        for k in it["q"]:
            if (str(it["j"].get("id")), k) in {ln["b"] for ln in links}:
                continue
            v = it["q"][k]
            c = _clamp(v, it["lim"].get(k))
            if c != v:
                it["warn"].append(f"{k} {_fmt(v)} is outside its limits ({_lim_text(it['lim'][k])}): stopped at {_fmt(c)}")
                it["q"][k] = c
    pending = list(links)
    guard = 0
    while pending and guard < 1000:
        guard += 1
        nxt = []
        for ln in pending:
            if any(o["b"] == ln["a"] for o in pending if o is not ln):
                nxt.append(ln)
                continue
            ja, ka = ln["a"]
            jb, kb = ln["b"]
            v = byid[ja]["q"][ka] * ln["ratio"] + ln["offset"]
            it = byid[jb]
            c = _clamp(v, it["lim"].get(kb))
            if c != v:
                it["warn"].append(f"{kb} driven to {_fmt(v)} by link '{ln['r']['name']}' is outside its limits ({_lim_text(it['lim'][kb])}): stopped at {_fmt(c)}")
            it["q"][kb] = c
            linked.setdefault(jb, {})[kb] = ln["id"]
        pending = nxt
    for it in live:
        r = it["r"]
        r["values"] = {k: float(v) for k, v in it["q"].items()}
        r["limits"] = {k: dict(v) for k, v in it["lim"].items()}
        if linked.get(str(it["j"].get("id"))):
            r["linked"] = linked[str(it["j"].get("id"))]
        if it["warn"] and r["status"] == "ok":
            r["status"] = "warning"
            r["message"] = f"Joint '{_jlabel(it['j'])}': " + "; ".join(it["warn"])

    reports, edges = [], []   # edge: {kind, a, b, L, R, j, r, q}  (A = B . L . motion . R)
    for it in jitems:
        reports.append(it["r"])
        if it["ok"] and it["q"] is not None and it["r"]["status"] != "error":
            edges.append({"kind": "joint", "a": it["ca"], "b": it["cb"], "L": it["L"], "R": it["R"], "j": it["j"], "r": it["r"], "q": it["q"]})
    greports = []
    for g in _groups(project):
        r = {"id": g["id"], "name": g.get("name") or g["id"], "components": g["components"], "status": "ok"}
        greports.append(r)
        if g["suppressed"]:
            r["status"] = "suppressed"
            continue
        members = [c for c in dict.fromkeys(g["components"])]
        bad = [c for c in members if c not in known]
        if bad or len(members) < 2:
            r["status"] = "error"
            r["message"] = f"Rigid group '{r['name']}': " + (f"component '{bad[0]}' does not exist" if bad else "needs two components")
            continue
        m0 = members[0]
        for c in members[1:]:
            # c = m0 . P_m0^-1 . P_c
            edges.append({"kind": "group", "a": c, "b": m0, "L": np.eye(4), "R": assembly.invert(captured[m0]) @ captured[c],
                          "j": None, "r": r, "q": {}})

    placed, parent = {}, {}
    used = set()
    order = []

    def K(e):
        if e["j"] is None:
            return e["L"] @ e["R"]
        return e["L"] @ motion(e["j"], e["q"]) @ e["R"]

    def walk(start):
        queue = [start]
        while queue:
            n = queue.pop(0)
            for i, e in enumerate(edges):
                if i in used or n not in (e["a"], e["b"]):
                    continue
                used.add(i)
                other = e["b"] if n == e["a"] else e["a"]
                if other in placed:
                    r = e["r"]
                    if r["status"] == "error":
                        continue
                    r["status"] = "error"
                    what = f"Joint '{r['name']}'" if e["kind"] == "joint" else f"Rigid group '{r['name']}'"
                    if other in grounded and n in grounded:
                        why = "both of its components are grounded"
                    else:
                        by = parent.get(other)
                        why = (f"{_comp_label(comps, other)} is already positioned"
                               + (f" by '{by}'" if by else "") + ": closed loops / over-constrained joints are not supported")
                    r["message"] = f"{what} over-constrains the assembly: {why}"
                    continue
                k = K(e)
                if other == e["a"]:
                    placed[other] = placed[n] @ k
                    e["child"] = other
                else:
                    placed[other] = placed[n] @ np.linalg.inv(k)
                    e["child"] = other
                parent[other] = e["r"]["name"]
                e["tree"] = True
                e["order"] = len(order)
                order.append(e)
                queue.append(other)

    for g in grounded:
        placed[g] = captured[g]
    for g in grounded:
        walk(g)
    for cid in comps:
        if cid not in placed and any(cid in (e["a"], e["b"]) for e in edges):
            placed[cid] = captured[cid]
            walk(cid)

    # client data per joint: the moving side, pre / post (child = pre . motion(q)^(+-1) . post), world frame
    children = {}
    for e in edges:
        if e.get("tree") and e["r"]["status"] != "error":
            par = e["b"] if e["child"] == e["a"] else e["a"]
            children.setdefault(par, []).append(e["child"])

    def subtree(c):
        out, st = [], [c]
        while st:
            x = st.pop()
            if x in out:
                continue
            out.append(x)
            st.extend(children.get(x, []))
        return out

    for e in edges:
        if e["kind"] != "joint":
            continue
        r = e["r"]
        WB = placed.get(e["b"], captured.get(e["b"], np.eye(4)))
        WA = placed.get(e["a"], captured.get(e["a"], np.eye(4)))
        M = motion(e["j"], e["q"])
        r["frame"] = assembly.flat(WB @ e["L"] @ M)
        if r["status"] == "error" or not e.get("tree"):
            continue
        if e["child"] == e["a"]:
            r.update(child=e["a"], parent=e["b"], pre=assembly.flat(WB @ e["L"]), post=assembly.flat(e["R"]), inv=False)
        else:
            r.update(child=e["b"], parent=e["a"], pre=assembly.flat(WA @ np.linalg.inv(e["R"])), post=assembly.flat(np.linalg.inv(e["L"])), inv=True)
        r["moves"] = subtree(r["child"])
        r["order"] = e["order"]

    mats = {cid: M for cid, M in placed.items() if cid != assembly.ROOT}
    return mats, {"joints": reports, "rigidGroups": greports, "motionLinks": lreports}


def _lim_text(L):
    lo = "-inf" if L.get("min") is None else _fmt(L["min"])
    hi = "inf" if L.get("max") is None else _fmt(L["max"])
    return f"{lo} to {hi}"


# --------------------------------------------------------------------------- joint_origin timeline feature

def f_joint_origin(state, ctx, f):
    """A named frame on a component: `origin` (joint origin spec on the bodies before it) plus `offset` [x,y,z]
    and `angle` (about its Z). Stored in state.joint_origins[fid] = {frame (component frame), component}."""
    spec = f.get("origin")
    if not isinstance(spec, dict):
        raise FeatureError("Select where the joint origin goes")
    bodies = state.bodies
    comp = f.get("component")
    if comp:
        asm = getattr(state, "asm", None)
        own = [b for b in bodies if assembly.comp_of(asm, b) == comp] if asm is not None else []
        bodies = own or bodies
    try:
        M = resolve_origin(spec, bodies, ctx.values, getattr(state, "joint_origins", {}))
    except JointError as exc:
        raise FeatureError(f"Joint origin: {exc}") from None
    off = f.get("offset") or [0, 0, 0]
    M = M @ trans([_num(x, ctx.values) for x in off]) @ rot(AXES["z"], _num(f.get("angle", 0), ctx.values))
    jo = dict(getattr(state, "joint_origins", {}) or {})
    jo[str(f.get("id"))] = {"frame": assembly.flat(M)}
    state.joint_origins = jo


HANDLERS = {"joint_origin": f_joint_origin}
