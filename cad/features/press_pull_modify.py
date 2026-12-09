"""Press Pull "Modify Existing Feature" (Stage 3 / 3A, Offset Face *Offset Type*).

Press Pull on a face offers Automatic | Modify Existing Feature | New Offset: instead of adding an
offset, Modify edits the parameter of the feature that made the face – the extrude distance for an extrude end
face, the hole diameter / depth, the fillet radius, the revolve angle, the shell thickness, a box size – so the
change lives in the timeline where it belongs.

The face -> feature map uses the Stage 3 face names (`cad/core/naming.py`: `<fid>/end`, `<ho>/<k>/wall`,
`<fl>/blend(..)`, `<sh>/inner(..)`, `<box>/top` ...), the parameter change comes from the face geometry:
the picked face must move by `distance` along its outward normal (+ adds material). Each mapper returns an
edit `{feature, path, value, from, to, label}`: `path` = key path in the feature dict (`["size", 2]`), `value`
= the new expression (the old expression `± delta` when it was an expression, else a number).

`plan_edits` builds the edits; `apply_modify` re-runs the timeline before the press pull with the edited
features ("virtual edit": the result equals editing the features themselves) and moves that result into the
state. The dialog's OK writes the same edits into the project and drops the press pull feature (no
Offset Face entry in the timeline).
"""
from __future__ import annotations

import copy
import math
import re

import cadquery as cq

from ..core import naming
from ..core.state import FeatureError
from .press_pull_delete import _edge_face_map, _neighbours, _normal_at, _radius_info

LEN_TOL = 1e-3          # mm: "the face sits at the end of the extrude"


class NotMappable(Exception):
    """The face does not map cleanly to a feature parameter (Automatic falls back to a new offset)."""


# --------------------------------------------------------------------------- expressions / paths

def _num_str(x):
    x = round(float(x), 6)
    if abs(x - round(x)) < 1e-9:
        return int(round(x))
    return x


_IDENT = re.compile(r"^[A-Za-z_]\w*$")
_NUMERIC = re.compile(r"^\s*[-+]?(\d+\.?\d*|\.\d+)([eE][-+]?\d+)?\s*$")


def expr_add(old, delta, current):
    """New expression for a value `old` (number / numeric string / expression / None) changed by `delta`.
    `current` = the evaluated old value (used when `old` is missing)."""
    if old is None or old == "":
        return _num_str(current + delta)
    if isinstance(old, (int, float)) and not isinstance(old, bool):
        return _num_str(float(old) + delta)
    s = str(old).strip()
    if _NUMERIC.match(s):
        return _num_str(float(s) + delta)
    d = _num_str(abs(delta))
    base = s if _IDENT.match(s) else f"({s})"
    return f"{base} {'+' if delta >= 0 else '-'} {d}"


def get_path(obj, path):
    for k in path:
        if isinstance(obj, dict):
            obj = obj.get(k)
        elif isinstance(obj, list) and isinstance(k, int) and 0 <= k < len(obj):
            obj = obj[k]
        else:
            return None
    return obj


def set_path(obj, path, value, fill=None):
    """Set obj[path] = value; missing lists are created from `fill` (e.g. a default position)."""
    for i, k in enumerate(path[:-1]):
        nxt = obj.get(k) if isinstance(obj, dict) else obj[k]
        if nxt is None:
            nxt = list(fill) if fill is not None and i == len(path) - 2 else {}
            if isinstance(obj, dict):
                obj[k] = nxt
            else:
                obj[k] = nxt
        obj = nxt
    obj[path[-1]] = value


# --------------------------------------------------------------------------- face -> feature

def _fname(F):
    return F.get("name") or F.get("id")


def _role(tag, fid):
    """'end' for 'ex1/end', 'wall' for 'ho1/0/wall', 'blend(..)' ... (None when the tag is not fid's)."""
    fam = naming.family(tag)
    if "@" in fam or not fam.startswith(fid + "/"):
        return None
    return fam[len(fid) + 1:]


def face_owner(b, face, feats_by_id):
    """(feature dict, role) of the feature that made `face`, from its names. Raises NotMappable."""
    tags = naming.face_tags(b, face)
    if not tags:
        raise NotMappable("the face has no name (made before face naming or by a script / import)")
    owners = {}
    for t in tags:
        if "@" in t:
            raise NotMappable("the face is a pattern / mirror / move copy – modify the original")
        fid = naming.root(t)
        F = feats_by_id.get(fid)
        if F is None:
            continue
        role = _role(t, fid)
        if role is None:
            continue
        owners.setdefault((fid, role), F)
    if not owners:
        raise NotMappable("the feature that made the face is not in the timeline")
    if len({fid for fid, _r in owners}) > 1:
        names = ", ".join(sorted({_fname(F) for F in owners.values()}))
        raise NotMappable(f"the face is shared by several features ({names}) – a new offset moves it")
    (fid, role), F = next(iter(owners.items()))
    if len(owners) > 1:
        # one feature, several roles (e.g. a merged face): only the cap roles of the same side are safe
        raise NotMappable(f"the face is made of several faces of {_fname(F)}")
    return F, role


def _outward(face):
    """(point on the face, outward unit normal there) – planar faces: the centre."""
    try:
        if face.geomType() == "PLANE":
            p = face.Center()
            n = _normal_at(face, p)
        else:
            q = naming.sample_point(face.wrapped)
            p = cq.Vector(*map(float, q))
            n = cq.Vector(*map(float, naming.outward_normal(face.wrapped, q)))
            n = n.normalized() if n.Length > 1e-12 else None
    except Exception:  # noqa: BLE001
        n = None
    if n is None:
        raise NotMappable("the face has no normal")
    return p, n


def _ev(ctx, v, default):
    if v is None or v == "":
        return float(default)
    return float(ctx.ev(v))


def _edit(F, path, delta, current, unit="mm", label=None):
    old = get_path(F, path)
    return {"feature": F["id"], "name": _fname(F), "path": list(path), "value": expr_add(old, delta, current),
            "from": _num_str(current), "to": _num_str(current + delta), "label": label or str(path[0]),
            "unit": unit, "_old": old}


# --- extrude

def _map_extrude(ctx, F, role, face, b, env):
    if F.get("thin") and role.startswith("side"):
        raise NotMappable("a thin wall side changes the wall thickness, not a distance")
    if role not in ("start", "end"):
        raise NotMappable(f"only the end faces of {_fname(F)} have a distance (this is a side face)")
    extent = {"through": "all", "toFace": "to", "toObject": "to"}.get(F.get("extent") or "distance",
                                                                    F.get("extent") or "distance")
    if extent not in ("distance", "symmetric", "two"):
        raise NotMappable(f"{_fname(F)} goes {'up to an object' if extent == 'to' else 'through all'}: "
                          f"it has no distance to change")
    st = (env["statuses"]() or {}).get(F["id"]) or {}
    fr = st.get("frame")
    if not fr:
        raise NotMappable(f"{_fname(F)} has no direction in its status")
    o, n = cq.Vector(*fr["o"]), cq.Vector(*fr["n"]).normalized()
    if face.geomType() != "PLANE":
        raise NotMappable("the end face is not flat")
    p, nf = _outward(face)
    s = nf.dot(n)
    if abs(s) < 0.9999:
        raise NotMappable("the end face is no longer square to the extrude direction")
    s = 1.0 if s > 0 else -1.0
    h = (p - o).dot(n)
    if extent == "distance":
        dist = _ev(ctx, F.get("distance"), 10)
        if abs(h - dist) > LEN_TOL:
            raise NotMappable(f"this is the start face of {_fname(F)} (the profile plane)" if abs(h) <= LEN_TOL
                              else "the face is not at the end of the extrude any more")
        return [_edit(F, ["distance"], env["d"] * s, dist, label="distance")]
    if extent == "symmetric":
        dist = abs(_ev(ctx, F.get("distance"), 10))
        half = dist if F.get("halfLength") else dist / 2
        if abs(abs(h) - half) > LEN_TOL:
            raise NotMappable("the face is not at the end of the extrude any more")
        g = env["d"] * s * (1.0 if h > 0 else -1.0)
        return [_edit(F, ["distance"], g if F.get("halfLength") else 2 * g, dist, label="distance")]
    d1, d2 = _ev(ctx, F.get("distance"), 10), _ev(ctx, F.get("distance2"), 10)
    if abs(h - d1) <= LEN_TOL and abs(d1) > LEN_TOL:
        return [_edit(F, ["distance"], env["d"] * s, d1, label="distance")]
    if abs(h + d2) <= LEN_TOL and abs(d2) > LEN_TOL:
        return [_edit(F, ["distance2"], -env["d"] * s, d2, label="distance 2")]
    raise NotMappable("the face is not at either end of the extrude any more")


# --- hole

def _map_hole(ctx, F, role, face, b, env):
    from .hole import _diameter
    part = role.split("/")[-1]
    try:
        d, row, thr = _diameter(ctx, F)
    except FeatureError as exc:
        raise NotMappable(str(exc)) from None
    Δ = env["d"]
    if part == "wall":
        if thr is not None:
            raise NotMappable("the drill size of a tapped hole comes from its thread size")
        info = _radius_info(face)
        if info is None or info[0] != "cylinder":
            raise NotMappable("the hole wall is not a cylinder any more")
        g = -2 * Δ * (1.0 if info[2] < 0 else -1.0)     # + adds material: the hole gets smaller
        if abs(2 * info[1] - d) > 1e-3:
            raise NotMappable("the hole wall no longer has the hole diameter")
        tap = F.get("tapType")
        if tap == "simple" or (tap is None and not F.get("standard")):
            return [_edit(F, ["diameter"], g, d, label="diameter")]
        off = _ev(ctx, F.get("diameterOffset"), 0)
        e = _edit(F, ["diameterOffset"], g, off, label="diameter offset")
        e["from"], e["to"] = _num_str(d), _num_str(d + g)
        e["label"] = "diameter (offset)"
        return [e]
    if part == "floor":
        if (F.get("extent") or "distance") != "distance":
            raise NotMappable("the hole goes through / up to a face: it has no depth to change")
        depth = _ev(ctx, F.get("depth"), 10)
        return [_edit(F, ["depth"], -Δ, depth, label="depth")]
    if part == "cbore":
        cbd = _ev(ctx, F.get("cbDiameter"), row["cbD"] if row else d * 1.8)
        return [_edit(F, ["cbDiameter"], -2 * Δ, cbd, label="counterbore diameter")]
    if part == "cbfloor":
        cbh = _ev(ctx, F.get("cbDepth"), row["cbH"] if row else d)
        return [_edit(F, ["cbDepth"], -Δ, cbh, label="counterbore depth")]
    raise NotMappable(f"the {part} face of a hole has no single size parameter")


# --- fillet / chamfer

def _map_fillet(ctx, F, role, face, b, env):
    if not role.startswith("blend"):
        raise NotMappable("only the round faces of a fillet have its radius")
    if (F.get("filletType") or "fillet") != "fillet" or (F.get("radiusType") or "constant") != "constant":
        raise NotMappable(f"{_fname(F)} is not a constant-radius fillet")
    info = _radius_info(face)
    if info is None:
        raise NotMappable("the fillet face is not round any more")
    kind, r, s = info
    cands = [(["radius"], _ev(ctx, F.get("radius"), 1))]
    for i, st in enumerate(F.get("sets") or []):
        if isinstance(st, dict) and st.get("radius") not in (None, ""):
            cands.append((["sets", i, "radius"], _ev(ctx, st.get("radius"), 1)))
    hit = [c for c in cands if abs(c[1] - r) <= 1e-3]
    if len({round(c[1], 6) for c in hit}) != 1:
        raise NotMappable("the fillet face radius does not match one of the fillet's radii")
    path, cur = hit[0]
    if len(hit) > 1:
        raise NotMappable("several fillet sets have this radius")
    return [_edit(F, path, -s * env["d"], cur, label="radius")]


def _map_chamfer(ctx, F, role, face, b, env):
    if not role.startswith("chamfer"):
        raise NotMappable("only the flat faces of a chamfer have its size")
    if F.get("sets"):
        raise NotMappable(f"{_fname(F)} has several selection sets")
    if face.geomType() != "PLANE":
        raise NotMappable("the chamfer face is not flat")
    e2f = _edge_face_map(b["shape"])
    p, nc = _outward(face)
    # the two spring faces: flat neighbours across the chamfer's two long parallel edges
    springs = []
    for e, g in _neighbours(face, e2f):
        if g.geomType() != "PLANE" or e.geomType() != "LINE":
            continue
        ng = _normal_at(g, g.Center())
        if ng is None or abs(ng.dot(nc)) < 0.05 or abs(ng.dot(nc)) > 0.9999:
            continue
        springs.append((e, g, ng))
    pair = None
    for e, g, ng in springs:
        t = (e.endPoint() - e.startPoint()).normalized()
        same = [x for x in springs if x[1] is not g
                and abs(abs((x[0].endPoint() - x[0].startPoint()).normalized().dot(t)) - 1) < 1e-6]
        if len(same) == 1:
            pair = ((e, g, ng, t), same[0])
            break
    if pair is None:
        raise NotMappable("the chamfer's two neighbouring faces were not found")
    (e1, g1, n1, t), (_e2, g2, n2) = pair[0], pair[1]
    # the old corner: the line where the two spring planes meet; nearest point to the chamfer centre
    q1, q2 = g1.Center(), g2.Center()
    A = [[n1.x, n1.y, n1.z], [n2.x, n2.y, n2.z], [t.x, t.y, t.z]]
    rhs = [n1.dot(q1), n2.dot(q2), t.dot(p)]
    try:
        import numpy as np
        X = cq.Vector(*np.linalg.solve(np.array(A, float), np.array(rhs, float)))
    except Exception:  # noqa: BLE001
        raise NotMappable("the chamfer's neighbouring faces are parallel") from None
    h = (X - p).dot(nc)        # > 0: the corner lies outside (convex chamfer)
    if abs(h) < 1e-6:
        raise NotMappable("the chamfer has no size")
    conv = 1.0 if h > 0 else -1.0
    ratio = (abs(h) - conv * env["d"]) / abs(h)
    if ratio <= 1e-6:
        raise NotMappable("the offset removes the chamfer")
    out = []
    dist = _ev(ctx, F.get("distance"), 1)
    out.append(_edit(F, ["distance"], dist * (ratio - 1), dist, label="distance"))
    if (F.get("chamferType") or ("two" if F.get("distance2") not in (None, "") else "equal")) == "two" \
            and F.get("distance2") not in (None, ""):
        d2 = _ev(ctx, F.get("distance2"), dist)
        out.append(_edit(F, ["distance2"], d2 * (ratio - 1), d2, label="distance 2"))
    return out


# --- revolve

def _map_revolve(ctx, F, role, face, b, env):
    if role not in ("start", "end"):
        raise NotMappable(f"only the end faces of {_fname(F)} have its angle")
    extent = F.get("extent") or "angle"
    if extent != "angle":
        raise NotMappable(f"{_fname(F)} is a {'full' if extent == 'full' else 'to-object'} revolve: it has no "
                          f"angle to change")
    state = env["state"]
    hd = ((state.tools or {}).get(F["id"]) or {}).get("handles")
    if not hd:
        raise NotMappable(f"{_fname(F)} has no axis frame")
    if face.geomType() != "PLANE":
        raise NotMappable("the end face is not flat")
    o, d, ref = cq.Vector(*hd["origin"]), cq.Vector(*hd["axis"]).normalized(), cq.Vector(*hd["ref"])
    p, nf = _outward(face)
    if abs(nf.dot(d)) > 1e-6 or abs((p - o).dot(nf)) > LEN_TOL:
        raise NotMappable("the end face no longer contains the revolve axis")
    q = p - o
    radial = q - d * q.dot(d)
    R = radial.Length
    if R < 1e-6 or ref.Length < 1e-9:
        raise NotMappable("the end face sits on the axis")
    u = radial * (1.0 / R)
    phi = math.degrees(math.atan2(ref.cross(u).dot(d), ref.dot(u)))
    tdir = d.cross(u)
    delta = math.degrees(env["d"] * nf.dot(tdir) / R)       # signed (right-hand about the axis)
    from .revolve import revolve_span
    try:
        start, sweep = revolve_span(state, ctx, F)
    except FeatureError as exc:
        raise NotMappable(str(exc)) from None
    if abs(abs(sweep) - 360) < 1e-9:
        raise NotMappable(f"{_fname(F)} is a full revolve")
    sign = -1.0 if F.get("flip") else 1.0

    def near(a, b_):
        return abs((a - b_ + 180) % 360 - 180) < 1e-3

    direction = F.get("direction") or ("symmetric" if F.get("symmetric") else "one")
    at_end, at_start = near(phi, start + sweep), near(phi, start)
    a1 = _ev(ctx, F.get("angle"), 360)
    if direction == "one":
        if at_end:
            return [_edit(F, ["angle"], sign * delta, a1, unit="°", label="angle")]
        if at_start:
            raise NotMappable(f"this is the start face of {_fname(F)} (the profile plane)")
    elif direction == "symmetric":
        if at_end:
            return [_edit(F, ["angle"], 2 * sign * delta, a1, unit="°", label="angle")]
        if at_start:
            return [_edit(F, ["angle"], -2 * sign * delta, a1, unit="°", label="angle")]
    elif direction == "two":
        if at_end:
            return [_edit(F, ["angle"], sign * delta, a1, unit="°", label="angle")]
        if at_start:
            a2 = _ev(ctx, F.get("angle2"), a1)
            return [_edit(F, ["angle2"], -sign * delta, a2, unit="°", label="angle 2")]
    raise NotMappable("the face is not at either end of the revolve any more")


# --- shell

def _map_shell(ctx, F, role, face, b, env):
    if not role.startswith("inner"):
        raise NotMappable("only the inner walls of a shell have its thickness")
    if (F.get("direction") or "inside") != "inside":
        raise NotMappable(f"{_fname(F)} is not an inside shell")
    if F.get("faceThickness"):
        raise NotMappable(f"{_fname(F)} has walls with their own thickness")
    t = _ev(ctx, F.get("thickness"), 2)
    return [_edit(F, ["thickness"], env["d"], t, label="thickness")]


# --- primitives

_BOX_DIR = {"top": (2, 1), "bottom": (2, -1), "right": (0, 1), "left": (0, -1), "back": (1, 1), "front": (1, -1)}


def _map_primitive(ctx, F, role, face, b, env):
    t = F["type"]
    p, nf = _outward(face)
    Δ = env["d"]
    if t == "box":
        if role not in _BOX_DIR:
            raise NotMappable("unknown box face")
        ax, sg = _BOX_DIR[role]
        r = [0.0, 0.0, 0.0]
        r[ax] = sg
        s = nf.dot(cq.Vector(*r))
        if abs(s) < 0.9999:
            raise NotMappable("the box face is no longer square to the box")
        g = Δ * (1.0 if s > 0 else -1.0)
        size = F.get("size") or [10, 10, 10]
        cur = _ev(ctx, size[ax], 10)
        if cur + g <= 1e-6:
            raise NotMappable("the box would have no size")
        centered = F.get("centered", True)
        pv = ctx.vec(F.get("position"), (0, 0, 0))
        lo = pv.toTuple()[ax] - (cur / 2 if ax < 2 and centered else 0.0)
        if abs(p.toTuple()[ax] - (lo + cur if sg > 0 else lo)) > LEN_TOL:
            raise NotMappable("the box face has been moved since the box was made")
        out = [_edit(F, ["size", ax], g, cur, label=f"size {'XYZ'[ax]}")]
        if ax < 2 and centered:
            shift = g / 2 * sg
        elif sg < 0:
            shift = -g
        else:
            shift = 0.0
        if shift:
            pos = F.get("position") or [0, 0, 0]
            e = _edit(F, ["position", ax], shift, _ev(ctx, pos[ax] if ax < len(pos) else 0, 0),
                      label=f"position {'XYZ'[ax]}")
            e["_fill"] = [0, 0, 0]
            out.append(e)
        return out
    if t in ("cylinder", "sphere"):
        if role in ("side", "surface"):
            info = _radius_info(face)
            if info is None:
                raise NotMappable("the face is not round any more")
            g = Δ * info[2]
            r0 = _ev(ctx, F.get("diameter"), 10) / 2 if F.get("diameter") not in (None, "") else                 _ev(ctx, F.get("radius"), 5)
            if abs(info[1] - r0) > LEN_TOL:
                raise NotMappable(f"the {t} no longer has its own radius")
            if F.get("diameter") not in (None, ""):
                cur = _ev(ctx, F.get("diameter"), 10)
                return [_edit(F, ["diameter"], 2 * g, cur, label="diameter")]
            cur = _ev(ctx, F.get("radius"), 5)
            return [_edit(F, ["radius"], g, cur, label="radius")]
        if t == "cylinder" and role in ("top", "bottom"):
            dv = ctx.vec(F.get("direction"), (0, 0, 1)).normalized()
            r = dv if role == "top" else dv * -1
            s = nf.dot(r)
            if abs(s) < 0.9999:
                raise NotMappable("the cylinder end is no longer square to its axis")
            g = Δ * (1.0 if s > 0 else -1.0)
            hcur = _ev(ctx, F.get("height"), 10)
            at = (p - ctx.vec(F.get("position"), (0, 0, 0))).dot(dv)
            if abs(at - (hcur if role == "top" else 0.0)) > LEN_TOL:
                raise NotMappable("the cylinder end has been moved since the cylinder was made")
            out = [_edit(F, ["height"], g, hcur, label="height")]
            if role == "bottom":
                pos = F.get("position") or [0, 0, 0]
                for i, c in enumerate((dv.x, dv.y, dv.z)):
                    if abs(c) > 1e-12:
                        e = _edit(F, ["position", i], -g * c, _ev(ctx, pos[i] if i < len(pos) else 0, 0),
                                  label=f"position {'XYZ'[i]}")
                        e["_fill"] = [0, 0, 0]
                        out.append(e)
            return out
    raise NotMappable(f"a {t} face has no single size parameter here")


_MAPPERS = {"extrude": _map_extrude, "hole": _map_hole, "fillet": _map_fillet, "chamfer": _map_chamfer,
            "revolve": _map_revolve, "shell": _map_shell, "box": _map_primitive, "cylinder": _map_primitive, "sphere": _map_primitive}


def _prefix_statuses(ctx, feats, idx):
    from ..model import rebuild
    _st, statuses, _v, _e = nested_rebuild(rebuild, ctx, feats, idx)
    return {s.get("id"): s for s in statuses}


def nested_rebuild(rebuild, ctx, feats, upto=None):
    """rebuild() of `feats` with this rebuild's parameter values (cache hits for unchanged features), keeping
    the face-naming context of the feature being rebuilt."""
    params = {k: {"expr": repr(float(v))} for k, v in (ctx.values or {}).items()
              if isinstance(v, (int, float)) and not isinstance(v, bool)}
    saved = naming._CUR.get("state")
    try:
        return rebuild({"parameters": params, "features": feats}, upto)
    finally:
        naming._CUR["state"] = saved


def plan_edits(state, ctx, f, sel, d):
    """Feature edits for Modify Existing Feature: [edit] (merged per feature + path). Raises NotMappable."""
    feats = getattr(state, "feature_list", None) or []
    idx = next((i for i, g in enumerate(feats) if g is f), None)
    if idx is None:
        idx = next((i for i, g in enumerate(feats) if g.get("id") == f.get("id")), None)
    if idx is None:
        raise NotMappable("the press pull is not in the timeline")
    by_id = {g.get("id"): g for g in feats[:idx] if g.get("id") and not g.get("suppressed")}
    cache = {}

    def statuses():     # earlier features' statuses (extrude frames): a cached rebuild of the prefix
        if "st" not in cache:
            cache["st"] = _prefix_statuses(ctx, feats, idx)
        return cache["st"]

    env = {"d": d, "state": state, "statuses": statuses}
    edits = {}
    for bid, faces in sel.items():
        b = state.body(bid)
        for fc in faces:
            F, role = face_owner(b, fc, by_id)
            fn = _MAPPERS.get(F.get("type"))
            if fn is None:
                raise NotMappable(f"{_fname(F)} ({F.get('type')}) has no parameter Press Pull can change")
            out = fn(ctx, F, role, fc, b, env)
            for e in out:
                key = (e["feature"], tuple(e["path"]))
                if key in edits and edits[key]["value"] != e["value"]:
                    raise NotMappable(f"the faces ask for different {e['label']} values of {e['name']}")
                edits[key] = e
    if not edits:
        raise NotMappable("no face selected")
    return list(edits.values()), idx


def apply_edits(feats, edits):
    """A deep copy of `feats` with the edits written in (also what the dialog's OK does)."""
    out = copy.deepcopy(feats)
    by_id = {g.get("id"): g for g in out}
    for e in edits:
        F = by_id.get(e["feature"])
        if F is not None:
            set_path(F, e["path"], e["value"], fill=e.get("_fill"))
    return out


def _same_geometry(a, b):
    """True when two shapes are the same solid re-made (a later feature re-run on an unchanged body): same face
    count, volume, area and vertex positions. Such a body keeps its old shape (no 'changed' body in the preview)."""
    try:
        fa, fb = a.Faces(), b.Faces()
        if len(fa) != len(fb):
            return False
        va, vb = a.Volume(), b.Volume()
        if abs(va - vb) > 1e-9 * max(1.0, abs(va)) or abs(a.Area() - b.Area()) > 1e-9 * max(1.0, a.Area()):
            return False
        pa = sorted(tuple(round(c, 6) for c in v.toTuple()) for v in a.Vertices())
        pb = sorted(tuple(round(c, 6) for c in v.toTuple()) for v in b.Vertices())
        return pa == pb
    except Exception:  # noqa: BLE001
        return False


def apply_modify(state, ctx, f, edits, idx):
    """Re-run the timeline before the press pull with the edited features and move the result into `state`.
    Returns the ids of the bodies that changed."""
    from ..model import rebuild
    feats = state.feature_list
    before = {s.get("id"): s for s in nested_rebuild(rebuild, ctx, feats, idx)[1]}
    edited = apply_edits(feats[:idx], edits)
    new_state, statuses, _v, _e = nested_rebuild(rebuild, ctx, edited)
    for st in statuses:
        if st.get("status") == "error" and (before.get(st["id"]) or {}).get("status") != "error":
            what = ", ".join(f"{e['name']} {e['label']} {e['from']} → {e['to']}" for e in edits)
            g = next((x for x in edited if x.get("id") == st["id"]), {})
            raise FeatureError(f"Modify existing feature ({what}) makes {_fname(g) or st['id']} fail: "
                               f"{st.get('message') or 'error'}")
    old = {b["id"]: b for b in state.bodies}
    changed = []
    bodies = []
    for nb in new_state.bodies:
        ob = old.get(nb["id"])
        if ob is not None and ob.get("shape") is not None and nb.get("shape") is not None \
                and (ob["shape"].wrapped.IsSame(nb["shape"].wrapped) or _same_geometry(ob["shape"], nb["shape"])):
            bodies.append(ob)
            continue
        nb = dict(nb)
        tags = naming.body_tags(nb)
        nb["key"] = f"{state.cur_hash}:{nb['id']}"
        if tags is not None:
            naming.set_body_tags(nb, tags)
        bodies.append(nb)
        changed.append(nb["id"])
    removed = [bid for bid in old if bid not in {b["id"] for b in bodies}]
    state.bodies = bodies
    for k in ("sketches", "planes", "axes", "points", "cdisplay"):
        setattr(state, k, dict(getattr(new_state, k)))
    tools = dict(new_state.tools)
    state.tools = tools
    state.counter = max(state.counter, new_state.counter)
    return changed + removed


def describe(edits):
    parts = []
    for e in edits:
        if e["label"].startswith("position"):
            continue
        u = "°" if e.get("unit") == "°" else " mm"
        parts.append(f"{e['name']} {e['label']} {e['from']} → {e['to']}{u}")
    return "; ".join(parts)


def public(edits):
    """Edits for the status / dialog (JSON)."""
    out = []
    for e in edits:
        x = {k: v for k, v in e.items() if not k.startswith("_")}
        if e.get("_fill") is not None:
            x["fill"] = e["_fill"]
        out.append(x)
    return out
