"""Linked Project / Intersect (Stage 4D): sketch entities that follow model geometry.

A projected sketch entity carries `projected: true` and, when it is linked, a `ref` naming what it came from:

  {"edge": edge item}                    body edge (cad/core/refs.py edge item, `ft` names first)
  {"axis": axis spec, "len": L}          origin / construction axis ("X", {"axis": id}, ...): a line of length L
  {"point": point ref}                   construction point / origin / body vertex / circle centre / sketch point
                                         (point refs of cad/features/construct.py)
  {"sketch": sid, "entity": eid}         an entity of an earlier sketch
  {"section": {"face": face item} | {"body": id}, "tag": face name, "m": [x, y, z], "t": "line"}
                                         Intersect: a curve where the face / body cuts the sketch plane; `tag`
                                         (the body face it lies on) and `m` (its 3D midpoint) pick the curve among
                                         the section curves on every rebuild

Every rebuild re-resolves the references against the model before the sketch, projects them onto the sketch
plane (along its normal) and moves the entity's points (they are `fix`ed, so the rest of the sketch follows when
it is solved). A lost reference or a curve whose type changed (line -> arc) is a warning naming the entity; it
stays at its last position. Projected circles / ellipses keep their (driven) radius dimension in step.
`project_sources()` serves the sketcher (POST /api/sketch/project) with the same geometry for new picks.
"""
from __future__ import annotations

import copy
import json
import math

import cadquery as cq
import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepAlgoAPI import BRepAlgoAPI_Section
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Ellipse, GeomAbs_Line
from OCP.TopoDS import TopoDS_Shape
from OCP.gp import gp_Dir, gp_Pln, gp_Pnt

from ..core import naming
from ..core.refs import _axis_from_spec, _match_edge_item, _match_face_item
from ..core.state import FeatureError
from ..sketchgeo import sketch_edges

EPS = 1e-6
SPLINE_N = 9          # fit points of a projected free-form open curve
SPLINE_N_CLOSED = 12  # ... closed curve (no repeated end point)


class LinkLost(Exception):
    """The reference of a linked entity matched nothing ('reason' is shown in the warning)."""


# --------------------------------------------------------------------------- 3D sources

def _np3(p):
    if hasattr(p, "toTuple"):
        p = p.toTuple()
    return np.array([float(p[0]), float(p[1]), float(p[2])])


def _pv(p):
    return np.array([p.X(), p.Y(), p.Z()])


def _source_edges(state, ctx, plane, src):
    """3D geometry of a ref: list of ('edge', cq.Edge, tag) / ('point', np.array, None). Raises LinkLost."""
    if not isinstance(src, dict):
        raise LinkLost("bad reference")
    if "edge" in src:
        ent, why = _match_edge_item(src["edge"], state.bodies, {})
        if ent is None:
            raise LinkLost("removed by an earlier feature" if why == "removed" else
                           "ambiguous" if why == "ambiguous" else "edge not found")
        return [("edge", ent["e"], None)]
    if "axis" in src:
        try:
            o, d = _axis_from_spec(state, ctx, src["axis"])
        except FeatureError as exc:
            raise LinkLost(str(exc)) from None
        o, d = _np3(o), _np3(d)
        d = d / (np.linalg.norm(d) or 1.0)
        # centre the segment on the point of the axis nearest the sketch origin
        t = float((plane.origin - o) @ d)
        c = o + t * d
        L = float(src.get("len") or 100.0) / 2
        return [("edge", cq.Edge.makeLine(cq.Vector(*(c - L * d)), cq.Vector(*(c + L * d))), None)]
    if "point" in src:
        from .construct import _point
        try:
            p = _point(state, ctx, src["point"], "point")
        except FeatureError as exc:
            raise LinkLost(str(exc)) from None
        return [("point", _np3(p), None)]
    if "sketch" in src:
        sk = state.sketches.get(src.get("sketch"))
        if sk is None:
            raise LinkLost(f"sketch '{src.get('sketch')}' not found before this sketch")
        data = sk["data"]
        ent = next((e for e in data["entities"] if e["id"] == src.get("entity")), None)
        if ent is None:
            raise LinkLost(f"entity '{src.get('entity')}' of {src.get('sketch')} no longer exists")
        if ent["type"] == "point":
            uv = data["points"].get(ent["p"])
            return [("point", _np3(sk["plane"].to3d(*uv)), None)]
        for eid, ed in sketch_edges(data, sk["plane"], include_construction=True):
            if eid == ent["id"]:
                return [("edge", ed, None)]
        raise LinkLost(f"entity '{ent['id']}' of {src.get('sketch')} is degenerate")
    if "section" in src:
        return [("edge", e, tag) for e, tag in _section(state, plane, src["section"])]
    raise LinkLost("unknown reference")


def _section(state, plane, spec):
    """[(cq.Edge, face tag | None)]: where a face / body cuts the sketch plane."""
    if not isinstance(spec, dict):
        raise LinkLost("bad intersect reference")
    if spec.get("face"):
        ent, why = _match_face_item(spec["face"], state.bodies, {})
        if ent is None:
            raise LinkLost("removed by an earlier feature" if why == "removed" else "face not found")
        shapes = [(ent["b"], ent["f"].wrapped)]
    elif spec.get("body"):
        b = next((x for x in state.bodies if x["id"] == spec["body"]), None)
        if b is None:
            raise LinkLost(f"body '{spec['body']}' not found")
        shapes = [(b, b["shape"].wrapped)]
    else:
        raise LinkLost("bad intersect reference")
    pln = gp_Pln(gp_Pnt(*plane.origin), gp_Dir(*plane.normal))
    out = []
    for b, shp in shapes:
        sec = BRepAlgoAPI_Section(shp, pln, False)
        sec.ComputePCurveOn1(True)
        sec.Approximation(True)
        sec.Build()
        if not sec.IsDone():
            continue
        res = cq.Shape.cast(sec.Shape())
        for e in res.Edges():
            fo = TopoDS_Shape()
            face = fo if sec.HasAncestorFaceOn1(e.wrapped, fo) else _face_under(b, shp, e)
            tags = naming.face_tags(b, face) if face is not None else ()
            out.append((e, tags[0] if tags else None))
    return out


def _face_under(b, shp, edge):
    """The face of `shp` an (ancestor-less, e.g. seam) section edge lies on: nearest to its midpoint."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    c = BRepAdaptor_Curve(edge.wrapped)
    v = BRepBuilderAPI_MakeVertex(c.Value((c.FirstParameter() + c.LastParameter()) / 2)).Vertex()
    best, bd = None, 1e-5
    for f in naming.faces_of(shp):
        d = BRepExtrema_DistShapeShape(v, f)
        if d.IsDone() and d.Value() < bd:
            best, bd = f, d.Value()
    return best


# --------------------------------------------------------------------------- projection onto the sketch plane

def _r(v):
    return [round(float(v[0]), 9), round(float(v[1]), 9)]


def _sample(edge, n, closed):
    c = BRepAdaptor_Curve(edge.wrapped)
    a, b = c.FirstParameter(), c.LastParameter()
    k = n if closed else n - 1
    return [_pv(c.Value(a + (b - a) * i / k)) for i in range(n)]


def _on_edge(edge, p, tol=1e-6):
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    d = BRepExtrema_DistShapeShape(BRepBuilderAPI_MakeVertex(gp_Pnt(*[float(x) for x in p])).Vertex(), edge.wrapped)
    return d.IsDone() and d.Value() < tol


def project_edge(edge, plane, n_spline=None):
    """2D curve of a 3D edge projected along the sketch normal:
    {t: line, a, b} | {t: circle, c, r} | {t: arc, c, a, b} (counter-clockwise a -> b) |
    {t: ellipse, c, p1, r2} | {t: spline, pts, closed} | {t: point, p}; plus m3 (3D midpoint)."""
    c = BRepAdaptor_Curve(edge.wrapped)
    u0, u1 = c.FirstParameter(), c.LastParameter()
    p0, p1, pm = _pv(c.Value(u0)), _pv(c.Value(u1)), _pv(c.Value((u0 + u1) / 2))
    closed = bool(np.linalg.norm(p0 - p1) < 1e-7)
    n = plane.normal
    to2 = lambda p: np.array(plane.to2d(p))  # noqa: E731
    out = {"m3": [float(x) for x in pm]}
    typ = c.GetType()
    if typ == GeomAbs_Line:
        a, b = to2(p0), to2(p1)
        if np.linalg.norm(a - b) < EPS:
            out.update(t="point", p=_r(a))
        else:
            out.update(t="line", a=_r(a), b=_r(b))
        return out
    if typ == GeomAbs_Circle:
        circ = c.Circle()
        ax = _pv(circ.Axis().Direction())
        ctr, rad = _pv(circ.Location()), circ.Radius()
        cosn = abs(float(ax @ n))
        if cosn > 1 - 1e-9:
            c2 = to2(ctr)
            if closed:
                out.update(t="circle", c=_r(c2), r=round(rad, 9))
            else:
                a, b, m = to2(p0), to2(p1), to2(pm)
                ang = lambda q: math.atan2(q[1] - c2[1], q[0] - c2[0])  # noqa: E731
                N = lambda x: x % (2 * math.pi)  # noqa: E731
                ccw = N(ang(m) - ang(a)) < N(ang(b) - ang(a))
                out.update(t="arc", c=_r(c2), a=_r(a if ccw else b), b=_r(b if ccw else a))
            return out
        if cosn < 1e-9:  # circle seen edge-on: a line between its extreme projections
            w = np.cross(ax, n)
            w = w / np.linalg.norm(w)
            cand = _sample(edge, 65, False)
            for q in (ctr + rad * w, ctr - rad * w):  # the exact extremes, when they lie on the arc
                if closed or _on_edge(edge, q):
                    cand.append(q)
            s = [float((q - ctr) @ w) for q in cand]
            out.update(t="line", a=_r(to2(cand[int(np.argmin(s))])), b=_r(to2(cand[int(np.argmax(s))])))
            return out
        if not closed:
            out.update(t="spline", pts=[_r(to2(p)) for p in _sample(edge, n_spline or SPLINE_N, False)], closed=False)
            return out
        # a full circle on a tilted plane: an ellipse (major axis = the direction in both planes)
        d = np.cross(ax, n)
        d = d / np.linalg.norm(d)
        c2 = to2(ctr)
        maj = to2(ctr + rad * d) - c2
        out.update(t="ellipse", c=_r(c2), p1=_r(c2 + maj), r2=round(rad * cosn, 9))
        return out
    if typ == GeomAbs_Ellipse and closed:
        el = c.Ellipse()
        ax = _pv(el.Axis().Direction())
        if abs(float(ax @ n)) > 1 - 1e-9:
            ctr = _pv(el.Location())
            xd = _pv(el.XAxis().Direction())
            c2 = to2(ctr)
            out.update(t="ellipse", c=_r(c2), p1=_r(to2(ctr + el.MajorRadius() * xd)), r2=round(el.MinorRadius(), 9))
            return out
    k = n_spline or (SPLINE_N_CLOSED if closed else SPLINE_N)
    pts = _sample(edge, k, closed)
    out.update(t="spline", pts=[_r(to2(p)) for p in pts], closed=closed)
    return out


def source_curves(state, ctx, plane, src, n_spline=None):
    """[2D curve dicts] of a ref on the sketch plane (each with `tag` for intersect curves). Raises LinkLost."""
    out = []
    for kind, g, tag in _source_edges(state, ctx, plane, src):
        if kind == "point":
            cur = {"t": "point", "p": _r(plane.to2d(g)), "m3": [float(x) for x in g]}
        else:
            cur = project_edge(g, plane, n_spline)
        if tag:
            cur["tag"] = tag
        out.append(cur)
    return out


def project_sources(state, ctx, plane, sources):
    """POST /api/sketch/project: for every source -> {curves: [...]} or {error}. Intersect sources come back one
    ref per curve (`section` + tag / m / t), ready to store on the new entities."""
    res = []
    for src in sources:
        try:
            curves = source_curves(state, ctx, plane, src)
            if "section" in src:
                for cur in curves:
                    cur["ref"] = {"section": src["section"], "tag": cur.get("tag"), "m": cur["m3"], "t": cur["t"]}
            if not curves:
                raise LinkLost("the selection does not cross the sketch plane" if "section" in src else "nothing to project")
            res.append({"curves": curves})
        except LinkLost as exc:
            res.append({"error": str(exc)})
        except Exception as exc:  # noqa: BLE001
            res.append({"error": f"{exc.__class__.__name__}: {exc}"})
    return res


# --------------------------------------------------------------------------- re-projection of a sketch

_TYPE_OF = {"line": "line", "circle": "circle", "arc": "arc", "ellipse": "ellipse", "spline": "spline", "point": "point"}


def _ent_pts(e):
    t = e.get("type")
    if t == "line":
        return [e["p1"], e["p2"]]
    if t in ("circle",):
        return [e["c"]]
    if t == "arc":
        return [e["c"], e["p1"], e["p2"]]
    if t == "ellipse":
        return [e["c"], e["p1"]]
    if t == "spline":
        return list(e.get("pts") or [])
    if t == "point":
        return [e["p"]]
    return []


def _d2(a, b):
    return math.hypot(a[0] - b[0], a[1] - b[1])


def _pick_section(cands, ref, used):
    """The section curve for a linked intersect entity: same face name family first, then nearest 3D midpoint."""
    t = ref.get("t")
    m = np.array(ref.get("m") or [0, 0, 0], float)
    tag = ref.get("tag")
    pool = [(i, c) for i, c in enumerate(cands) if i not in used and (not t or c["t"] == t)]
    if tag:
        same = [(i, c) for i, c in pool if c.get("tag") == tag]
        fam = [(i, c) for i, c in pool if c.get("tag") and naming.family(c["tag"]) == naming.family(tag)]
        pool = same or fam or pool
    if not pool:
        pool = [(i, c) for i, c in enumerate(cands) if i not in used]
    if not pool:
        return None, None
    i, c = min(pool, key=lambda ic: float(np.linalg.norm(np.array(ic[1]["m3"]) - m)))
    return i, c


def relink(state, ctx, f, plane):
    """Re-project the linked entities of sketch feature `f`. Returns (feature copy with moved points / radii,
    info) where info = {points, entities, constraints, lost, changed} for the client (None when nothing linked)."""
    ents = [e for e in f.get("entities") or [] if e.get("projected") and isinstance(e.get("ref"), dict)]
    if not ents:
        return f, None
    f = copy.deepcopy(f)
    pts = f.setdefault("points", {})
    ents = [e for e in f["entities"] if e.get("projected") and isinstance(e.get("ref"), dict)]
    info = {"points": {}, "entities": {}, "constraints": {}, "lost": [], "changed": [], "linked": []}
    lost_why = {}
    cache = {}
    used = {}
    for e in ents:
        ref = e["ref"]
        is_sec = "section" in ref
        key = json.dumps(ref["section"] if is_sec else ref, sort_keys=True)
        n_spline = len(e.get("pts") or []) if e.get("type") == "spline" else None
        if not is_sec:
            key += f"#{n_spline}"
        try:
            if key not in cache:
                src = {"section": ref["section"]} if is_sec else ref
                cache[key] = source_curves(state, ctx, plane, src, n_spline)
            cands = cache[key]
            if is_sec:
                i, cur = _pick_section(cands, ref, used.setdefault(key, set()))
                if cur is None:
                    raise LinkLost("no longer crosses the sketch plane")
                used[key].add(i)
            else:
                if not cands:
                    raise LinkLost("nothing to project")
                cur = cands[0]
        except LinkLost as exc:
            info["lost"].append(e["id"])
            lost_why.setdefault(str(exc), []).append(e["id"])
            continue
        except Exception as exc:  # noqa: BLE001
            info["lost"].append(e["id"])
            lost_why.setdefault(f"{exc.__class__.__name__}: {exc}", []).append(e["id"])
            continue
        if cur["t"] != _TYPE_OF.get(e["type"]):
            info["changed"].append(e["id"])
            state.warnings.append(f"Projected {e['id']} is now a{'n' if cur['t'][0] in 'aeiou' else ''} {cur['t']} "
                                  f"(was a{'n' if e['type'][0] in 'aeiou' else ''} {e['type']}); kept at its last position "
                                  f"- delete and project it again")
            continue
        _apply(e, cur, pts, info, f)
        info["linked"].append(e["id"])
    for why, ids in lost_why.items():
        state.warnings.append(f"Projected {', '.join(ids)} lost {'its' if len(ids) == 1 else 'their'} reference "
                              f"({why}); kept at the last position")
    # projected points are always fixed for the solver (they carry `fix` constraints from the sketcher)
    fixed = {c.get("p") for c in f.get("constraints") or [] if c.get("type") == "fix"}
    for pid in info["points"]:
        if pid not in fixed:
            f.setdefault("constraints", []).append({"type": "fix", "p": pid, "id": f"_lk_{pid}"})
    return f, info


def _set(pts, info, pid, uv):
    if pid in (None, "O"):
        return
    pts[pid] = [float(uv[0]), float(uv[1])]
    info["points"][pid] = pts[pid]


def _apply(e, cur, pts, info, f):
    t = e["type"]
    P = lambda k: pts.get(k) or [0.0, 0.0]  # noqa: E731
    if t == "line":
        a, b = cur["a"], cur["b"]
        o1, o2 = P(e["p1"]), P(e["p2"])
        old = (o2[0] - o1[0], o2[1] - o1[1])
        new = (b[0] - a[0], b[1] - a[1])
        if old[0] * new[0] + old[1] * new[1] < 0:
            a, b = b, a
        _set(pts, info, e["p1"], a)
        _set(pts, info, e["p2"], b)
    elif t == "circle":
        _set(pts, info, e["c"], cur["c"])
        e["r"] = cur["r"]
        info["entities"][e["id"]] = {"r": cur["r"]}
        _radius_dims(f, e["id"], cur["r"], info)
    elif t == "arc":
        _set(pts, info, e["c"], cur["c"])
        _set(pts, info, e["p1"], cur["a"])
        _set(pts, info, e["p2"], cur["b"])
    elif t == "ellipse":
        c, p1 = cur["c"], cur["p1"]
        old = P(e["p1"])
        alt = [2 * c[0] - p1[0], 2 * c[1] - p1[1]]
        if _d2(alt, old) < _d2(p1, old):
            p1 = alt
        _set(pts, info, e["c"], c)
        _set(pts, info, e["p1"], p1)
        e["r2"] = cur["r2"]
        info["entities"][e["id"]] = {"r2": cur["r2"]}
        _radius_dims(f, e["id"], cur["r2"], info)
    elif t == "spline":
        ids = list(e.get("pts") or [])
        new = list(cur["pts"])
        if len(new) != len(ids):
            return
        if not e.get("closed") and len(ids) > 1 and _d2(new[-1], P(ids[0])) + _d2(new[0], P(ids[-1])) \
                < _d2(new[0], P(ids[0])) + _d2(new[-1], P(ids[-1])):
            new.reverse()
        for pid, uv in zip(ids, new):
            _set(pts, info, pid, uv)
    elif t == "point":
        _set(pts, info, e["p"], cur["p"])


def _radius_dims(f, eid, r, info):
    for c in f.get("constraints") or []:
        if c.get("e") == eid and c.get("type") in ("radius", "diameter"):
            v = round(r * (2 if c["type"] == "diameter" else 1), 9)
            c["value"] = v
            if c.get("id"):
                info["constraints"][c["id"]] = v
