"""Rectangular / circular / path pattern, mirror, move / copy and align (roadmap Stage 1 / 1H, 2G, Stage 3 / 3B).

Pattern / mirror inputs (feature JSON):
- `features: [ids]` re-applies each feature's tool body (`state.tools[fid]`) once per instance, on the bodies
  the original feature acted on (its `targets`, else its recorded `affected` bodies), or
  `bodies: [ids]` copies whole bodies, or `faces: {items}` ("Faces") repeats the material the faces
  enclose (cad/features/pmm_delta.py: the body healed without them; a boss joins, a pocket cuts).
  `patternType: 'faces'|'bodies'|'features'` picks one explicitly; without it the non-empty key wins (features,
  bodies, faces). Nothing selected is an error (never "the last body").
- Features without a tool body (fillet, chamfer, shell, draft, delete face...) are patterned by the delta
  rebuild() recorded for them (pmm_delta.record: removed material is cut, added material joined at every
  instance); sketches, construction geometry, move / align / scale / combine / split cannot be patterned.
- Feature instances are applied one at a time: a join instance that touches none of the original's bodies,
  or a cut / intersect instance that changes nothing, is skipped with the warning "Instance k had no effect".
- `compute: 'identical'` (default; legacy 'optimized' = the same) copies the feature's tool body;
  `'adjust'` re-runs the feature at every instance (cad/features/pmm_adjust.py), so terminations (to face,
  through all, rib to the body) are solved per instance.
- Body copies: `operation: 'new'` (every copy is a new body, the dialog default) | `'join'` (copies that touch
  the source fuse into it, the others become new bodies with a warning). Legacy files without `operation`
  use `join` (default true) and keep quiet about disjoint copies.
- `skip: [index, ...]` suppresses instances ("Suppression", Onshape "Skip instances"). Indices count steps
  from the original, 0-based: rectangular `[i, j]` (i along direction 1, j along direction 2; a bare number or
  `[i]` = `[i, 0]`), circular / path `k` (or `[k]`). Symmetric patterns use negative indices for the other side.
  The original `[0, 0]` / `0` cannot be skipped; unknown indices are a warning.
- The pattern / mirror registers its own tool entry (`parts` = the applied instances with their operation and
  bodies), so a pattern can itself be mirrored or patterned. `state.participants` lists the bodies it changed.
  The status reports `instances: [{i, p, skip?}]` (index and position of every instance's selection centre)
  and the tool entry carries `handles` for the dialog (directions / axis / path, instance matrices, a coarse
  ghost mesh of the selection; see `_handles`).

Rectangular: `dir1`/`dir2` = any axis spec ('X', '-Y', [x,y,z], {world}, {edge}, {entity, sketch}, {axis}...),
`count1/2` (>= 1, rounded with a warning), `spacing1/2`, `distribution1/2: 'spacing'|'extent'` (legacy
`extentMode: 'total'` = extent for both), `symmetric1/2` (count per side, the original in the middle),
`flip1/2`. Direction 2 is used when `count2` is set.
Circular: `axis` (axis spec; null = "Select an axis"), `count`, `angle`, `extentType: 'full'|'angle'|'symmetric'`
(legacy: full when angle = 360, else angle; symmetric = count per side over +-angle/2), `flip`.
Path (`pattern_path`): `path` ({sketch, entities} | {edges}), `count`, `distribution: 'extent'|'spacing'`
(default extent), `distance` (extent: the length the instances span, default the path from the start point to
its end; spacing: between instances), `startPoint` (0..1 along the path: where the original sits on it),
`flip` (walk the path backwards), `symmetric` (count per side), `orientation: 'identical'|'path'` (copies keep
their orientation / turn with the path tangent, rotation-minimising frame). Instances beyond the end of an open
path are left out with a warning; a closed path wraps around.

Move (`move`): `bodies`, `copy`, `moveType`:
  'free'              `translate` [x,y,z] and `angles` [rx, ry, rz] (degrees, about world X then Y then Z) about
                      `pivot` ('center' = bounding-box centre of the selection, default | 'point' + `pivotPoint`)
  'translate'         `translate` [x,y,z]
  'rotate'            `rotateAxis` + `rotateAngle` about `pivot` ('center' | 'axis' | 'origin' | 'point')
  'point_to_point'    `from` -> `to` point references (cad/features/pmm_refs.py; re-resolved on every rebuild)
  'point_to_position' `from` point reference -> `position` [x,y,z]
  (none)              legacy: rotation (`rotateAxis` / `rotateAngle` or `rotate: {axis, angle, origin}`) first,
                      then `translate`; default pivot: a world axis turns about the selection's centre, a
                      geometric axis (edge, sketch line, cylinder, construction axis) about itself.
Align (`align`): `bodies`, `from` and `to` references (face / edge / circle / vertex / sketch point / plane),
`flip`, `angle` (about the aligned direction), `copy`. Face to face mates the faces (normals opposed), edges
and axes line up (same direction); `flip` reverses. The From point lands on the To point.
"""
from __future__ import annotations

import math
from collections import namedtuple

import cadquery as cq
import numpy as np
from OCP.BRepBuilderAPI import BRepBuilderAPI_Transform
from OCP.gp import gp_Ax1, gp_Ax2, gp_Dir, gp_Pnt, gp_Trsf, gp_Vec

from ..core import naming
from ..core.ops import (_bbox_overlap, _common_volume, _eps, _fuse_all, _solids, _touches, _volume, apply_operation,
                        shape_bbox)
from ..core.refs import _axis_from_spec, resolve_faces, resolve_plane
from ..core.state import FeatureError
from ..core import ops
from ..tessellate import b64
from .pmm_delta import NO_DELTA, delta_parts, faces_parts
from .pmm_refs import resolve_frame

_DIR_STRINGS = {"X", "Y", "Z", "-X", "-Y", "-Z"}
_MAX_INSTANCES = 10000
_GHOST_TRIS = 60000

# one pattern instance: display label, index (rect (i, j), else k), transform (gp_Trsf), skipped by the user
Inst = namedtuple("Inst", "label idx tr skip", defaults=(False,))


# --------------------------------------------------------------------------- transforms

def _gp_vec(v):
    return gp_Vec(*_xyz(v))


def t_translate(v):
    t = gp_Trsf()
    t.SetTranslation(_gp_vec(v))
    return t


def t_rotate(o, d, deg):
    t = gp_Trsf()
    t.SetRotation(gp_Ax1(gp_Pnt(*_xyz(o)), gp_Dir(*_xyz(d))), math.radians(deg))
    return t


def t_mirror(o, n):
    t = gp_Trsf()
    t.SetMirror(gp_Ax2(gp_Pnt(*_xyz(o)), gp_Dir(*_xyz(n))))
    return t


def _xyz(v):
    if hasattr(v, "x"):
        return float(v.x), float(v.y), float(v.z)
    return float(v[0]), float(v[1]), float(v[2])


def _then(a, b):
    """Transform `a` followed by `b`."""
    return b.Multiplied(a)


def _legacy_trsf(tr):
    if isinstance(tr, gp_Trsf):
        return tr
    if tr[0] == "t":
        return t_translate(tr[1])
    if tr[0] == "r":
        return t_rotate(tr[1], tr[2], tr[3])
    if tr[0] == "m":
        return t_mirror(tr[1], tr[2])
    raise ValueError(tr)


def _apply_transform(shape, tr):
    """`shape` moved by `tr` (a gp_Trsf, or a legacy ('t', v) / ('r', o, d, deg) / ('m', o, n) tuple)."""
    tr = _legacy_trsf(tr)
    out = cq.Shape.cast(BRepBuilderAPI_Transform(shape.wrapped, tr, True).Shape())
    ops.carry_valid(shape, out, tr)
    return out


def _xform(shape, tr, sfx=None):
    """_apply_transform + Stage 3 face names: the copy gets the source's tags (+ `@sfx` for a copy)."""
    out = _apply_transform(shape, tr)
    naming.carry(shape, out, sfx)
    return out


def _tp(tr, p):
    q = gp_Pnt(*_xyz(p))
    q.Transform(tr)
    return [q.X(), q.Y(), q.Z()]


def _matrix(tr):
    return [round(tr.Value(r, c), 9) for r in (1, 2, 3) for c in (1, 2, 3, 4)]


# --------------------------------------------------------------------------- inputs

def _count(ctx, f, key, label, default, warnings):
    """Validated instance count: an integer >= 1 (a fractional value is rounded with a warning)."""
    v = ctx.ev(f.get(key), default)
    if not math.isfinite(v):
        raise FeatureError(f"{label} must be a number")
    n = int(round(v))
    if n < 1:
        raise FeatureError(f"{label} must be at least 1 (got {v:g})")
    if abs(v - n) > 1e-9:
        warnings.append(f"{label} {v:g} was rounded to {n}")
    if n > _MAX_INSTANCES:
        raise FeatureError(f"{label} {n} is too large (at most {_MAX_INSTANCES} instances)")
    return n


def _direction(state, ctx, spec, label):
    if spec is None or spec == "":
        raise FeatureError(f"Select {label}")
    if isinstance(spec, str) and spec.upper() in _DIR_STRINGS:
        return ctx.vec(spec.upper())
    d = ctx.vec(spec) if isinstance(spec, (list, tuple)) else _axis_from_spec(state, ctx, spec)[1]
    if d.Length < 1e-12:
        raise FeatureError(f"{label} has zero length")
    return d.normalized()


def _steps(n, symmetric):
    """Signed step indices of one direction, the original (0) first. Symmetric: n per side (incl. original)."""
    return [0] + [k for i in range(1, n) for k in (i, -i)] if symmetric else list(range(n))


def _offsets(n, step, symmetric):
    return [k * step for k in _steps(n, symmetric)]


def _step(n, s, dist, label):
    if dist == "extent":
        return s / max(n - 1, 1)
    if dist != "spacing":
        raise FeatureError(f"Unknown {label} distribution '{dist}' (use spacing or extent)")
    return s


def _skip_set(f, pair):
    """The user's skip list as a set of indices ((i, j) for rectangular, k otherwise)."""
    out = set()
    raw = f.get("skip") or []
    if not isinstance(raw, list):
        raise FeatureError("Skip must be a list of instance indices")
    for it in raw:
        try:
            if isinstance(it, (list, tuple)):
                v = [int(round(float(x))) for x in it]
            else:
                v = [int(round(float(it)))]
        except (TypeError, ValueError):
            raise FeatureError(f"Bad skipped instance index {it!r}") from None
        if pair:
            out.add((v[0], v[1] if len(v) > 1 else 0))
        else:
            out.add(v[0])
    return out


def _mark_skips(f, insts, original, pair, warnings):
    skip = _skip_set(f, pair)
    if not skip:
        return insts
    fmt = (lambda i: f"[{i[0]}, {i[1]}]") if pair else str
    if original in skip:
        warnings.append(f"The original ({fmt(original)}) cannot be skipped")
        skip.discard(original)
    have = {i.idx for i in insts}
    bad = sorted(skip - have)
    if bad:
        warnings.append(f"Skipped instance{'s' if len(bad) > 1 else ''} {', '.join(fmt(b) for b in bad)} "
                        f"do{'' if len(bad) > 1 else 'es'} not exist – ignored")
    return [i._replace(skip=i.idx in skip) for i in insts]


def _transforms_rect(state, ctx, f, warnings, meta=None):
    """Instances (except the original) of a rectangular pattern; `meta` gets the handle frame."""
    legacy_total = f.get("extentMode") == "total"
    n1 = _count(ctx, f, "count1", "Count 1", 2, warnings)
    d1 = _direction(state, ctx, f.get("dir1", "X"), "Direction 1")
    if f.get("flip1"):
        d1 = d1 * -1
    st1 = _step(n1, ctx.ev(f.get("spacing1"), 10), f.get("distribution1") or ("extent" if legacy_total else "spacing"),
                "direction 1")
    sym1 = bool(f.get("symmetric1"))
    d2, n2, st2, sym2 = None, 1, 0.0, False
    if f.get("count2") not in (None, ""):
        n2 = _count(ctx, f, "count2", "Count 2", 1, warnings)
        d2 = _direction(state, ctx, f.get("dir2", "Y"), "Direction 2")
        if f.get("flip2"):
            d2 = d2 * -1
        st2 = _step(n2, ctx.ev(f.get("spacing2"), 10),
                    f.get("distribution2") or ("extent" if legacy_total else "spacing"), "direction 2")
        sym2 = bool(f.get("symmetric2"))
    if n1 > 1 and abs(st1) < 1e-9:
        raise FeatureError("Spacing 1 is zero – all instances would sit on top of each other")
    two = d2 is not None and n2 > 1
    if two:
        if abs(st2) < 1e-9:
            raise FeatureError("Spacing 2 is zero – all instances would sit on top of each other")
        if n1 > 1 and abs(d1.dot(d2)) > 1 - 1e-6:
            raise FeatureError("Direction 2 is parallel to Direction 1 – pick a different direction")
    if n1 * n2 > _MAX_INSTANCES:
        raise FeatureError(f"{n1 * n2} instances is too many (at most {_MAX_INSTANCES})")
    if meta is not None:
        meta.update({"kind": "rect", "dir1": _xyz(d1), "dir2": _xyz(d2) if d2 is not None else None,
                     "step1": st1, "step2": st2})
    out = []
    for ia, ka in enumerate(_steps(n1, sym1)):
        for ib, kb in enumerate(_steps(n2, sym2) if two else [0]):
            if ia == 0 and ib == 0:
                continue
            v = d1 * (ka * st1) + (d2 * (kb * st2) if two else cq.Vector(0, 0, 0))
            out.append(Inst(f"Instance ({ia + 1}, {ib + 1})" if two else f"Instance {ia + 1}", (ka, kb), t_translate(v)))
    return _mark_skips(f, out, (0, 0), True, warnings)


def _transforms_circ(state, ctx, f, warnings, meta=None):
    n = _count(ctx, f, "count", "Count", 4, warnings)
    origin, d = _axis_from_spec(state, ctx, f["axis"] if "axis" in f else "Z")
    if d.Length < 1e-12:
        raise FeatureError("The pattern axis has no direction")
    d = d.normalized()
    if f.get("flip"):
        d = d * -1
    total = ctx.ev(f.get("angle"), 360)
    kind = f.get("extentType") or ("full" if abs(abs(total) - 360) < 1e-9 else "angle")
    if kind == "full":
        step, sym = (360.0 if total >= 0 else -360.0) / n, False
    elif kind in ("angle", "symmetric"):
        if abs(total) < 1e-9 and n > 1:
            raise FeatureError("Total angle is zero – all instances would sit on top of each other")
        if abs(total) > 360 + 1e-9:
            raise FeatureError("Total angle must be between -360 and 360 degrees")
        if kind == "angle":
            step, sym = total / max(n - 1, 1), False
            if abs(abs(total) - 360) < 1e-9 and n > 1:
                warnings.append("The last instance lands on the original (angle 360) – use type Full")
        else:
            step, sym = total / 2 / max(n - 1, 1), True
    else:
        raise FeatureError(f"Unknown circular pattern type '{kind}' (use full, angle or symmetric)")
    if meta is not None:
        meta.update({"kind": "circ", "origin": _xyz(origin), "axis": _xyz(d), "step": step})
    out = [Inst(f"Instance {i + 1}", k, t_rotate(origin, d, k * step))
           for i, k in enumerate(_steps(n, sym)) if i > 0]
    return _mark_skips(f, out, 0, False, warnings)


def _transforms_path(state, ctx, f, warnings, meta=None):
    from .pmm_path import PathCurve, displacement
    n = _count(ctx, f, "count", "Quantity", 3, warnings)
    curve = PathCurve(state, f)
    L = curve.length
    s0f = ctx.ev(f.get("startPoint"), 0)
    if not 0 <= s0f <= 1:
        raise FeatureError(f"Start point must be between 0 and 1 (a fraction of the path; got {s0f:g})")
    s0 = s0f * L
    sym = bool(f.get("symmetric"))
    sgn = -1.0 if f.get("flip") else 1.0
    dist = f.get("distribution") or "extent"
    if dist not in ("extent", "spacing"):
        raise FeatureError(f"Unknown distribution '{dist}' (use extent or spacing)")
    room = (L - s0 if sgn > 0 else s0) if not curve.closed else L
    d = ctx.ev(f.get("distance"), room if dist == "extent" else L / max(n - 1, 1))
    if not math.isfinite(d) or d < 0:
        raise FeatureError(f"Distance must be 0 or more (got {d:g})")
    if dist == "extent":
        full = curve.closed and abs(d - L) <= 1e-6 * L and not sym
        step = d / n if full else d / max(n - 1, 1)
    else:
        step = d
    if n > 1 and step < 1e-9:
        raise FeatureError("Distance is zero – all instances would sit on top of each other")
    orient = f.get("orientation") or "identical"
    if orient not in ("identical", "path"):
        raise FeatureError(f"Unknown orientation '{orient}' (use identical or path)")
    p0, t0, u0 = curve.frame(s0)
    if meta is not None:
        meta.update({"kind": "path", "length": L, "closed": curve.closed, "start": s0f, "step": step * sgn,
                     "poly": curve.polyline(), "p0": [float(c) for c in p0], "t0": [float(c) for c in t0]})
    out, beyond = [], []
    for i, k in enumerate(_steps(n, sym)):
        if i == 0:
            continue
        s = s0 + sgn * k * step
        if curve.closed:
            s %= L
        elif s < -1e-7 * L or s > L * (1 + 1e-7):
            beyond.append(f"{i + 1}")
            continue
        p, t, u = curve.frame(s)
        tr = displacement(p0, t0, u0, p, t, u) if orient == "path" else t_translate(p - p0)
        out.append(Inst(f"Instance {i + 1}", k, tr))
    if beyond:
        one = len(beyond) == 1
        warnings.append(f"Instance{'' if one else 's'} {', '.join(beyond)} lie{'s' if one else ''} beyond the end of "
                        f"the path – left out (reduce the quantity or the distance, or move the start point)")
    if not out and n > 1:
        raise FeatureError("Every instance lies beyond the end of the path – flip the direction or move the start point")
    return _mark_skips(f, out, 0, False, warnings)


# --------------------------------------------------------------------------- pattern core

def _targets_of(state, t):
    """Bodies the original feature acted on (those that still exist), or None (= automatic)."""
    have = {b["id"] for b in state.bodies}
    src = t.get("targets") or t.get("affected") or []
    ids = [x for x in src if x in have]
    return ids or None


def _feature_dict(state, fid):
    for g in getattr(state, "feature_list", None) or []:
        if g.get("id") == fid:
            return g
    return None


def _parts_of(state, fid):
    """Tool parts [(shape, op, targets | None)] of an earlier feature (one per tool or pattern instance). A
    feature that changed a body in place (fillet, chamfer, shell...) gives its recorded delta (pmm_delta)."""
    t = state.tools.get(fid)
    g = _feature_dict(state, fid)
    label = f"Feature '{(g or {}).get('name') or fid}'"
    if t is None or (t.get("shape") is None and not t.get("parts") and not t.get("delta")):
        if g is None:
            raise FeatureError(f"Feature '{fid}' not found (it was deleted, or it comes after this feature)")
        if g.get("suppressed"):
            raise FeatureError(f"{label} is suppressed – it has nothing to pattern")
        typ = g.get("type")
        if typ in NO_DELTA:
            raise FeatureError(f"{label} ({typ}) cannot be patterned – pattern the bodies instead")
        raise FeatureError(f"{label} has no tool body to pattern (it changed no solid)")
    if t.get("parts"):
        have = {b["id"] for b in state.bodies}
        return [(p["shape"], p["op"], [x for x in (p.get("targets") or []) if x in have] or None) for p in t["parts"]]
    if t.get("shape") is None:
        parts = delta_parts(state, fid, t, (g or {}).get("type", ""))
        if not parts:
            raise FeatureError(f"{label} added or removed no material that can be patterned")
        return parts
    return [(t["shape"], str(t.get("op") or "new").lower(), _targets_of(state, t))]


def _names(state, ids):
    out = []
    for i in ids or []:
        try:
            out.append(state.body(i)["name"])
        except FeatureError:
            out.append(str(i))
    return ", ".join(out) or "the body"


def _effect(state, c, op, targets):
    """Why feature instance `c` would change nothing ("" when it has an effect), judged against the bodies
    before the pattern is applied (cheap per-instance checks; the booleans themselves run once, batched)."""
    pool = [state.body(t) for t in targets] if targets else state.bodies
    near = [b for b in pool if _bbox_overlap(b["shape"], c)]
    if op in ("cut", "intersect"):
        vc = _volume(c)
        if any(_common_volume(b["shape"], c) > _eps(_volume(b["shape"]), vc) for b in near):
            return ""
        return "it removed no material"
    if op == "join":
        touching = [b for b in near if _touches(b["shape"], c)]
        if not touching:
            return f"it does not touch {_names(state, targets)}" if targets else "it touches no body"
        vc = _volume(c)
        if all(vc - _common_volume(b["shape"], c) <= _eps(vc, _volume(b["shape"])) for b in touching):
            return "it added no material"
    return ""


def _all_effective(state, copies, op, targets):
    """The fused tool of `copies` when one boolean against the union proves that every copy changes the body it
    meets (what `_effect` would answer for each, one boolean per copy), else None (then each is checked alone).

    Every copy must lie near the same single body b. With U = union of the copies and V = vol(b & U):
    vol(b & c) <= V for every copy c (c lies in U), and vol(b & c) >= V - (sum of the other copies' volumes)
    (V is at most the sum of the parts). So a cut copy surely removes material when V - (total - vol(c)) is
    above the "changed nothing" limit, and a join copy that touches b surely adds material when vol(c) - V is."""
    if op not in ("cut", "join") or len(copies) < 2:
        return None
    pool = [state.body(t) for t in targets] if targets else state.bodies
    body = None
    for _label, c in copies:
        near = [b for b in pool if _bbox_overlap(b["shape"], c)]
        if len(near) != 1 or (body is not None and near[0] is not body):
            return None
        body = near[0]
    shapes = [c for _l, c in copies]
    vb = _volume(body["shape"])
    vols = [_volume(c) for c in shapes]
    total = sum(vols)
    margin = 1e-6 * max(total, vb, 1.0)
    if op == "join" and not all(_touches(body["shape"], c) for c in shapes):
        return None
    tool = _fuse_all(shapes)
    # V = vol(b & U) from the result the operation keeps anyway (memoised, so the boolean runs once):
    # cut: vol(b) - vol(b - U); join: vol(b) + vol(U) - vol(b + U)
    if op == "cut":
        V = vb - _volume(ops.cut_result(body["shape"], tool))
    else:
        V = vb + _volume(tool) - _volume(ops.fuse_result(body["shape"], tool))
    if op == "cut":
        ok = all(V - (total - v) > _eps(vb, v) + margin for v in vols)
    else:
        ok = all(v - V > _eps(v, vb) + margin for v in vols)
    return tool if ok else None


def _apply_instances(state, copies, op, targets, fid):
    """Apply the instances of one tool part: those that would change nothing are skipped with a warning, the
    others are fused into one tool and applied in a single boolean. Returns (applied [(label, shape)], affected)."""
    keep, skipped = [], []
    fused = _all_effective(state, copies, op, targets)
    for label, c in copies:
        why = "" if op == "new" or fused is not None else _effect(state, c, op, targets)
        if why:
            skipped.append(f"{label} had no effect ({why}) – skipped")
        else:
            keep.append((label, c))
    state.warnings += skipped
    if not keep:
        return [], []
    try:
        if op == "new":
            aff = [i for _l, c in keep for i in apply_operation(state, c, "new", None, fid)]
        else:
            aff = apply_operation(state, fused if fused is not None else _fuse_all([c for _l, c in keep]), op, targets, fid)
    except FeatureError as exc:
        raise FeatureError(f"{keep[0][0] if len(keep) == 1 else 'Pattern instances'}: {exc}") from None
    return keep, aff


def _face_items(f):
    v = f.get("faces")
    if isinstance(v, list):
        return v
    return (v.get("items") or []) if isinstance(v, dict) else []


def _selection(f):
    kind = f.get("patternType")
    if kind not in (None, "", "features", "bodies", "faces"):
        raise FeatureError(f"Unknown pattern type '{kind}' (use faces, bodies or features)")
    feats, bodies, faces = f.get("features") or [], f.get("bodies") or [], _face_items(f)
    if kind == "features" or (not kind and feats):
        return "features", list(dict.fromkeys(feats))
    if kind == "bodies" or (not kind and bodies):
        return "bodies", list(dict.fromkeys(bodies))
    if kind == "faces" or (not kind and faces):
        return "faces", list(faces)
    return kind or "", []


def _require(f, what):
    kind, sel = _selection(f)
    if not sel:
        raise FeatureError({"features": f"Select features to {what}", "bodies": f"Select bodies to {what}",
                            "faces": f"Select faces to {what}"}.get(kind, f"Select features or bodies to {what}"))
    return kind, sel


def _compute(f):
    c = str(f.get("compute") or "identical").lower()
    if c in ("identical", "optimized"):
        return "identical"
    if c != "adjust":
        raise FeatureError(f"Unknown compute type '{c}' (use identical or adjust)")
    return c


def _inst_key(inst):
    """Instance index for face names: rectangular (i, j) -> 'i.j', else 'k'."""
    k = inst.idx
    return ".".join(str(x) for x in k) if isinstance(k, (tuple, list)) else str(k)


def _instance_copies(state, ctx, sid, shape, insts, adjust, sfx):
    """[(label, shape)] of one tool part at every (not skipped) instance. Adjust re-runs the source feature."""
    out = []
    if adjust:
        from .pmm_adjust import adjusted_tool
        src = adjust
        for i, inst in enumerate(insts):
            try:
                c = adjusted_tool(state, ctx, src, inst.tr, f"{state.feature['id'] if state.feature else 'p'}:{i}")
            except Exception as exc:  # noqa: BLE001  (one bad instance must not fail the pattern)
                msg = str(exc).strip().splitlines()[0] if str(exc).strip() else exc.__class__.__name__
                state.warnings.append(f"{inst.label}{sfx} could not be computed ({msg}) – skipped")
                continue
            out.append((inst.label + sfx, c))
        return out
    pid = state.feature["id"] if state.feature else "p"
    return [(inst.label + sfx, _xform(shape, inst.tr, f"{pid}:{_inst_key(inst)}")) for inst in insts]


def _feature_sources(state, f, sel, what):
    fid = f["id"]
    srcs = []
    for sid in sel:
        if sid == fid:
            raise FeatureError(f"A {what} cannot {what} itself")
        srcs.append((sid, _parts_of(state, sid)))
    return srcs


def _face_sources(state, f, what):
    sel = resolve_faces(state, {"items": _face_items(f)}, "faces")
    return [("the faces", faces_parts(state, sel, f["id"], what))]


def _pattern_features(state, ctx, f, srcs, insts, what, faces=False):
    fid = f["id"]
    adjust = _compute(f) == "adjust" and what == "pattern" and not faces
    parts_out, touched = [], []
    for sid, parts in srcs:
        src_f = None
        if adjust and len(parts) == 1:
            from .pmm_adjust import ADJUSTABLE, source_feature
            sf = source_feature(state, sid)
            src_f = sf if sf is not None and sf.get("type") in ADJUSTABLE else None
        for k, (shape, op, targets) in enumerate(parts):
            sfx = (f" of {sid}" if not faces and (len(srcs) > 1 or len(parts) > 1) else "") + \
                (f" (tool {k + 1} of {len(parts)})" if len(parts) > 1 else "")
            copies = _instance_copies(state, ctx, sid, shape, insts, src_f, sfx)
            if op in ("new", "newbody", "new body"):
                op = "new"
            if op == "intersect":
                # intersecting again with each instance alone would delete the body: intersect once with the
                # union of the original tool and its copies (it can only keep the common region)
                tool = _fuse_all([shape] + [c for _l, c in copies])
                n0 = len(state.warnings)
                aff = apply_operation(state, tool, "intersect", targets, fid)
                if len(state.warnings) > n0:
                    state.warnings.append(f"The {what} of {sid} had no effect (its instances add nothing to the "
                                          f"region the original keeps)")
                touched += aff
                if aff:
                    parts_out.append({"shape": tool, "op": "intersect", "targets": targets})
                continue
            applied, aff = _apply_instances(state, copies, op, targets, fid)
            touched += aff
            parts_out += [{"shape": c, "op": op, "targets": targets if op != "new" else None} for _l, c in applied]
    return parts_out, touched


def _pattern_bodies(state, f, sel, insts, what):
    fid = f["id"]
    bodies = [state.body(b) for b in sel]
    op = f.get("operation")
    quiet = op in (None, "")
    if quiet:   # legacy files: `join` flag (default true), disjoint copies silently become bodies
        op = "join" if f.get("join", True) else "new"
    op = str(op).lower()
    if op not in ("new", "join"):
        raise FeatureError(f"Body {what} operation must be new or join (got '{op}')")
    parts_out, touched = [], []
    for b in bodies:
        copies = [(inst.label, _xform(b["shape"], inst.tr, f"{fid}:{_inst_key(inst)}")) for inst in insts]
        apart = copies
        if op == "join":
            cur, joined = b["shape"], []
            grew = True
            while grew and apart:   # a copy may touch the source only through another copy
                grew, rest = False, []
                for label, c in apart:
                    if _touches(cur, c):
                        cur = cur.fuse(c).clean()
                        joined.append((label, c))
                        grew = True
                    else:
                        rest.append((label, c))
                apart = rest
            if joined:
                sol = _solids(cur)
                state.set_shape(b, sol[0] if len(sol) == 1 else cq.Compound.makeCompound(sol))
                touched.append(b["id"])
                parts_out += [{"shape": c, "op": "join", "targets": [b["id"]]} for _l, c in joined]
            if apart and not quiet:
                labs = ", ".join(l for l, _c in apart)
                one = len(apart) == 1
                state.warnings.append(f"{labs} of {b['name']} do{'es' if one else ''} not touch it – kept as "
                                      f"{'a separate body' if one else 'separate bodies'}")
        for _label, c in apart:
            touched.append(state.new_body(c, fid)["id"])
            parts_out.append({"shape": c, "op": "new", "targets": None})
    return parts_out, touched


def _source_shapes(state, kind, srcs):
    if kind == "bodies":
        return [state.body(b)["shape"] for b in srcs]
    return [s for _sid, parts in srcs for s, _op, _t in parts if s is not None]


def _union_bbox(shapes):
    """Optimal box of the compound of `shapes`: the union of their (memoised) optimal boxes, the same numbers."""
    from OCP.Bnd import Bnd_Box
    from cadquery.occ_impl.geom import BoundBox
    shapes = [s for s in shapes if s is not None]
    try:
        if shapes and all(ops._faces_only(s.wrapped) for s in shapes):
            # all faces at once: a curved face inside the box of the others (a fillet inside its pocket) is skipped
            u = ops._union_boxes([f for s in shapes for f in ops._faces_of(s.wrapped)], ops._memo_face_box)
            if not u.IsVoid():
                return BoundBox(u)
    except Exception:  # noqa: BLE001
        pass
    u = Bnd_Box()
    for s in shapes:
        u.Add(shape_bbox(s).wrapped)
    return BoundBox(u)


def _bbox_center(shapes):
    bb = _union_bbox(shapes)
    return cq.Vector((bb.xmin + bb.xmax) / 2, (bb.ymin + bb.ymax) / 2, (bb.zmin + bb.zmax) / 2)


class LazyGhost:
    """The coarse ghost mesh of a pattern / move selection, made only when a dialog preview asks for it
    (`resolve_ghost`): a rebuild never pays for the ghosts of features nobody is editing."""
    __slots__ = ("shapes", "_mesh", "_done")

    def __init__(self, shapes):
        self.shapes = [s for s in shapes if s is not None]
        self._mesh, self._done = None, False

    def __call__(self):
        if not self._done:
            self._mesh, self._done = ghost_mesh(self.shapes), True
        return self._mesh


def resolve_ghost(handles):
    """`handles` with a lazy `ghost` replaced by the mesh (a copy; the stored handles are left as they are)."""
    if isinstance(handles, dict) and isinstance(handles.get("ghost"), LazyGhost):
        return {**handles, "ghost": handles["ghost"]()}
    return handles


def ghost_mesh(shapes):
    """Coarse triangles {pos, idx} (base64, like the body meshes) of `shapes` for the client-side ghosts, or None."""
    try:
        shapes = [s for s in shapes if s is not None]
        diag = _union_bbox(shapes).DiagonalLength   # the copies below have the same box
        # copies: meshing the real shapes would leave a coarse triangulation on them (it changes their bbox)
        comp = cq.Compound.makeCompound([s.copy() for s in shapes])
        verts, tris = comp.tessellate(max(diag / 150.0, 0.02), 0.5)
    except Exception:  # noqa: BLE001  (no ghost is better than a failed pattern)
        return None
    if not tris or len(tris) > _GHOST_TRIS:
        return None
    pos = np.array([[v.x, v.y, v.z] for v in verts], dtype=np.float32).reshape(-1, 3)
    idx = np.array(tris, dtype=np.uint32).reshape(-1)
    return {"pos": b64(pos), "idx": b64(idx)}


def _r(v, k=5):
    return [round(float(c), k) for c in v]


def _instances_info(anchor, insts, pair):
    orig = (0, 0) if pair else 0
    rows = [{"i": list(orig) if pair else orig, "p": _r(anchor), "original": True}]
    for inst in insts:
        row = {"i": list(inst.idx) if pair else inst.idx, "p": _r(_tp(inst.tr, anchor))}
        if inst.skip:
            row["skip"] = True
        rows.append(row)
    return rows


def _pattern(state, ctx, f, insts, what="pattern", meta=None):
    kind, sel = _require(f, what)
    fid = f["id"]
    pair = bool(meta) and meta.get("kind") == "rect"
    live = [i for i in insts if not i.skip]
    if kind == "features":
        srcs = _feature_sources(state, f, sel, what)
    elif kind == "faces":
        srcs = _face_sources(state, f, what)
    else:
        srcs = sel
    src_shapes = _source_shapes(state, kind, srcs)
    # own tool entry first, so apply_operation records `affected` on it
    state.tools[fid] = {"shape": None, "op": None, "targets": None, "affected": []}
    if kind in ("features", "faces"):
        parts, touched = _pattern_features(state, ctx, f, srcs, live, what, faces=kind == "faces")
    else:
        parts, touched = _pattern_bodies(state, f, sel, live, what)
    have = {b["id"] for b in state.bodies}
    aff = [i for i in dict.fromkeys(touched) if i in have]
    if parts:
        ops = {p["op"] for p in parts}
        one_op = len(ops) == 1
        tg = None
        if one_op and all(p.get("targets") for p in parts):
            tg = list(dict.fromkeys(t for p in parts for t in p["targets"]))
        state.tools[fid] = {"shape": _fuse_all([p["shape"] for p in parts]),
                            "op": parts[0]["op"] if one_op else "join", "targets": tg,
                            "parts": parts, "affected": aff}
    else:   # keep an (empty) entry: the dialog still needs the handles to un-skip instances
        state.tools[fid] = {"shape": None, "op": None, "targets": None, "affected": []}
        if insts and not live:
            state.warnings.append(f"Every instance is skipped – the {what} does nothing")
    state.participants = aff
    if meta is not None and src_shapes:
        anchor = _bbox_center(src_shapes)
        rows = _instances_info(anchor, insts, pair)
        state.status_info = {**(getattr(state, "status_info", None) or {}), "instances": rows}
        if fid in state.tools:
            state.tools[fid]["handles"] = {
                **{k: v for k, v in meta.items()}, "anchor": _r(anchor), "type": f.get("type"),
                "instances": [{"i": r["i"], "p": r["p"], "skip": bool(r.get("skip"))} for r in rows],
                "matrices": [_matrix(i.tr) for i in insts], "ghost": LazyGhost(src_shapes)}


# --------------------------------------------------------------------------- handlers

def _run_pattern(state, ctx, f, builder):
    _require(f, "pattern")
    _compute(f)
    warns: list = []
    meta: dict = {}
    insts = builder(state, ctx, f, warns, meta)
    state.warnings += warns
    _pattern(state, ctx, f, insts, meta=meta)


def f_pattern_rect(state, ctx, f):
    _run_pattern(state, ctx, f, _transforms_rect)


def f_pattern_circ(state, ctx, f):
    _run_pattern(state, ctx, f, _transforms_circ)


def f_pattern_path(state, ctx, f):
    _run_pattern(state, ctx, f, _transforms_path)


def f_mirror(state, ctx, f):
    _require(f, "mirror")
    if "plane" in f and f.get("plane") in (None, ""):
        raise FeatureError("Select a mirror plane")
    pl = resolve_plane(state, ctx, f.get("plane", "YZ"))
    o, n = cq.Vector(*pl.origin), cq.Vector(*pl.normal)
    meta = {"kind": "mirror", "origin": _xyz(o), "normal": _xyz(n)}
    _pattern(state, ctx, f, [Inst("Mirror copy", 1, t_mirror(o, n))], what="mirror", meta=meta)


# --------------------------------------------------------------------------- move / align

def _is_world_axis(spec):
    if isinstance(spec, str):
        return spec.upper() in ("X", "Y", "Z")
    return isinstance(spec, dict) and "world" in spec


def _move_bodies(state, f):
    ids = f.get("bodies") or []
    if not ids:
        raise FeatureError(f"Select bodies to {'align' if f.get('type') == 'align' else 'move'}")
    return [state.body(b) for b in dict.fromkeys(ids)]


def _rotate_trsf(state, ctx, f, bodies, legacy):
    """Rotation of Move type 'rotate' (and the legacy move): (gp_Trsf | None, pivot | None)."""
    rot = f.get("rotate") if isinstance(f.get("rotate"), dict) else {}
    angle = ctx.ev(f["rotateAngle"] if "rotateAngle" in f else rot.get("angle"), 0)
    axis_spec = f["rotateAxis"] if "rotateAxis" in f else rot.get("axis", "Z")
    pivot = f["pivot"] if "pivot" in f else rot.get("origin")
    if abs(angle) <= 1e-12:
        return None, None
    if axis_spec in (None, ""):
        raise FeatureError("Select a rotation axis")
    o, d = _axis_from_spec(state, ctx, axis_spec)
    if d.Length < 1e-12:
        raise FeatureError("The rotation axis has no direction")
    if pivot == "point":
        if not f.get("pivotPoint"):
            raise FeatureError("Select a pivot point")
        o = ctx.vec(f["pivotPoint"])
    elif isinstance(pivot, (list, tuple)) and pivot:
        o = ctx.vec(pivot)
    elif pivot == "origin":
        o = cq.Vector(0, 0, 0)
    elif pivot == "center" or (pivot in (None, "") and _is_world_axis(axis_spec)):
        o = _bbox_center([b["shape"] for b in bodies])
    elif pivot not in (None, "", "axis"):
        raise FeatureError(f"Unknown pivot '{pivot}' (use center, axis, origin or point)")
    return t_rotate(o, d, angle), o


def _rotate_axis_dir(state, ctx, f):
    """Unit direction of the Rotate move's axis (for the dialog's angle ring), or None."""
    spec = f.get("rotateAxis", "Z")
    if spec in (None, ""):
        return None
    try:
        d = _axis_from_spec(state, ctx, spec)[1]
    except FeatureError:
        return None
    return _r(d.normalized()) if d.Length > 1e-12 else None


def _free_trsf(state, ctx, f, bodies):
    piv = f.get("pivot") or "center"
    if piv == "point":
        if not f.get("pivotPoint"):
            raise FeatureError("Select a pivot point")
        o = ctx.vec(f["pivotPoint"])
    elif isinstance(piv, (list, tuple)):
        o = ctx.vec(piv)
    elif piv == "origin":
        o = cq.Vector(0, 0, 0)
    elif piv == "center":
        o = _bbox_center([b["shape"] for b in bodies])
    else:
        raise FeatureError(f"Unknown pivot '{piv}' (use center, origin or point)")
    ang = f.get("angles") or [0, 0, 0]
    if not isinstance(ang, (list, tuple)) or len(ang) != 3:
        raise FeatureError("Angles must be [x, y, z] in degrees")
    tr = gp_Trsf()
    for a, d in zip(ang, ((1, 0, 0), (0, 1, 0), (0, 0, 1))):
        v = ctx.ev(a, 0)
        if abs(v) > 1e-12:
            tr = _then(tr, t_rotate(o, d, v))
    t = ctx.vec(f.get("translate")) if f.get("translate") else cq.Vector(0, 0, 0)
    return _then(tr, t_translate(t)), o


def _is_identity(tr):
    return all(abs(a - b) < 1e-12 for a, b in zip(_matrix(tr), [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0]))


def _place(state, f, bodies, tr, what, pivot=None, extra=None):
    """Apply `tr` to the bodies (or copies); records participants and the dialog's handle frame:
    centre / pivot of the selection before the move, `at` = the pivot after it (where the triad sits), the
    move matrix (row-major 3x4) and a coarse ghost mesh of the unmoved selection (client-side drag ghost)."""
    if _is_identity(tr) and not f.get("copy"):
        state.warnings.append(f"{what}: nothing moved")
    center = _bbox_center([b["shape"] for b in bodies])
    ghost = LazyGhost([b["shape"] for b in bodies])
    moved = []
    for b in bodies:
        s = _xform(b["shape"], tr, f["id"] if f.get("copy") else None)
        if f.get("copy"):
            moved.append(state.new_body(s, f["id"])["id"])
        else:
            state.set_shape(b, s)
            moved.append(b["id"])
    state.participants = moved
    state.tools[f["id"]] = {"shape": None, "op": None, "targets": None, "affected": list(moved),
                            "handles": {"kind": "move", "type": f.get("type"), "center": _r(center),
                                        "pivot": _r(pivot if pivot is not None else center),
                                        "at": _r(_tp(tr, pivot if pivot is not None else center)),
                                        "matrix": _matrix(tr), "ghost": ghost, **(extra or {})}}


def f_move(state, ctx, f):
    bodies = _move_bodies(state, f)
    mt = f.get("moveType") or ""
    pivot, extra = None, None
    if mt == "":
        rt, pivot = _rotate_trsf(state, ctx, f, bodies, True)
        t = ctx.vec(f.get("translate")) if f.get("translate") else cq.Vector(0, 0, 0)
        tr = _then(rt or gp_Trsf(), t_translate(t))
    elif mt == "free":
        tr, pivot = _free_trsf(state, ctx, f, bodies)
    elif mt == "translate":
        tr = t_translate(ctx.vec(f.get("translate")) if f.get("translate") else cq.Vector(0, 0, 0))
    elif mt == "rotate":
        tr, pivot = _rotate_trsf(state, ctx, f, bodies, False)
        if tr is None:   # angle 0: the ring still needs its pivot
            f0 = {**f, "rotateAngle": 1}
            pivot = _rotate_trsf(state, ctx, f0, bodies, False)[1]
            tr = gp_Trsf()
        extra = {"axis": _rotate_axis_dir(state, ctx, f)}
    elif mt in ("point_to_point", "point_to_position"):
        a = resolve_frame(state, ctx, f.get("from"), "from", "origin point")[0]
        if mt == "point_to_point":
            b = resolve_frame(state, ctx, f.get("to"), "to", "target point")[0]
        else:
            if not f.get("position"):
                raise FeatureError("Enter the target position")
            b = ctx.vec(f.get("position"))
        tr, pivot = t_translate(b - a), a
    else:
        raise FeatureError(f"Unknown move type '{mt}' (use free, translate, rotate, point_to_point or "
                           f"point_to_position)")
    _place(state, f, bodies, tr, "Move", pivot, extra)


def _rotation_between(o, a, b):
    """gp_Trsf rotating unit direction a onto unit direction b about point o (minimal rotation)."""
    c = max(-1.0, min(1.0, a.dot(b)))
    if c > 1 - 1e-12:
        return gp_Trsf()
    ax = a.cross(b)
    if ax.Length < 1e-9:   # opposite: turn 180 degrees about any perpendicular
        ref = cq.Vector(1, 0, 0) if abs(a.x) < 0.9 else cq.Vector(0, 1, 0)
        ax = a.cross(ref)
    return t_rotate(o, ax.normalized(), math.degrees(math.acos(c)))


def f_align(state, ctx, f):
    bodies = _move_bodies(state, f)
    fo, fd, fk = resolve_frame(state, ctx, f.get("from"), "from", "From geometry")
    to, td, tk = resolve_frame(state, ctx, f.get("to"), "to", "To geometry")
    angle = ctx.ev(f.get("angle"), 0)
    tr = gp_Trsf()
    if fd is not None and td is not None:
        fd, td = fd.normalized(), td.normalized()
        tgt = td * -1 if (fk == "face" and tk == "face") else td   # faces mate: normals opposed
        if f.get("flip"):
            tgt = tgt * -1
        tr = _rotation_between(fo, fd, tgt)
        if abs(angle) > 1e-12:
            tr = _then(tr, t_rotate(fo, tgt, angle))
    else:
        if f.get("flip"):
            state.warnings.append("Align: Flip needs a direction on both sides (a face, edge or axis) – ignored")
        if abs(angle) > 1e-12:
            state.warnings.append("Align: Angle needs a direction on both sides (a face, edge or axis) – ignored")
    tr = _then(tr, t_translate(to - fo))
    _place(state, f, bodies, tr, "Align", fo)


HANDLERS = {"pattern_rect": f_pattern_rect, "pattern_circ": f_pattern_circ, "pattern_path": f_pattern_path,
            "mirror": f_mirror, "move": f_move, "align": f_align}
