"""Fillet and chamfer (OCCT BRepFilletAPI_MakeFillet / MakeChamfer, one maker per body).

Feature JSON (both types):
  edges:  edge selection of set 1: {items: [edge items], selector: ">Z", body: id, faces: [face items]}
          `faces` are live face picks: each one expands on every rebuild to the face's sharp edges (no seam
          edges, no tangent / smooth edges).
  features: feature ids of set 1 ("select feature", Stage 3 / 3C): the sharp edges of every face the
          features made, found by the persistent face names on each rebuild (cad/core/naming.py; a copy made by a
          pattern / mirror / move belongs to that feature, see owner()). A deleted feature = lost reference,
          a suppressed one or one without faces left = warning.
  sets:   optional extra selection sets [{edges, features, <size params>}]; every set goes into the same maker
          per body, so the corners where sets with different sizes meet are blended ("+" rows).
  Live face picks (edges.faces, rule faces / faces2) carry their face name; a face that a later feature split
  into pieces (name#1, name#2 ...) stands for all of its pieces.
Fillet ("Fillet" dialog):
  filletType: fillet (default) | rule | full_round
  size of a set (top level = set 1, or a `sets` row):
    radiusType: constant (default) | chord | variable
    radius     constant radius; for variable the radius at the start of the edge
    chord      chord length (distance between the two lines where the fillet meets the faces); the radius is
               chord / (2 sin(phi/2)) with phi = angle between the face normals, sampled along the edge (a
               radius law when phi varies)
    radiusEnd  variable: radius at the end of the edge (default = radius)
    radiusPoints  variable: [{position: 0 < u < 1, radius}] intermediate points; position = arc-length
               fraction from the edge's start (the curve's first parameter, payload edge point `a`).
               The law is OCCT's interpolated (u, r) law (MakeFillet.Add(UandR, edge)); along a tangent chain
               it runs over the whole chain. A radius of 0 is rejected (OCCT cannot fade a fillet out).
  crossSection: rational (default, exact circular arc) | polynomial | quasi_angular (OCCT approximations)
  rule fillet: rule all (every sharp edge of the selected faces / features / bodies) | between (edges where a
    face of set 1 meets a face of set 2, "Between Faces/Features"); set 1 = faces {items} + features
    [ids] + bodies [ids], set 2 = faces2 {items} + features2 [ids]; edgeFilter both | rounds (convex edges
    only) | fillets (concave only); radius.
  full round: center {items: face items} (one or more center faces), side1 / side2 {items} (optional, only with
    one center face; default = the two faces along the center face's longest pair of parallel edges).
    Built exactly for a planar center face between planar side faces whose edges with it are parallel (ribs,
    tabs, walls, tapered ribs): the arc tangent to all three faces replaces the center face. Other
    geometry is an error, never an approximation.
  Mixed convex + concave edges that OCCT cannot blend in one maker (an inside-corner fillet ending at an
  outside edge) are built in two passes, concave first (constant sizes; warning), instead of failing.
  Not available (OCCT has no such blend): asymmetric radius, curvature (G2) continuity, setback corners.
Chamfer size: chamferType equal | two | angle, distance, distance2 (two), angle (angle,
degrees, 0 < a < 90), flip (two / angle: swap the faces).  Legacy chamfers with only `distance2` are "two".

Chamfer side ("face 1", where `distance` is measured): the face the edge came from for face picks, otherwise
the adjacent face whose normal is most vertical (then most along Y, then X) — deterministic, and `flip` swaps it.

Failures are reported clearly: the failing edges / corners go to the status `badEdges` (drawn red by the
dialog), and the message names the cause (radius too large for the adjacent faces, twisted blend surface,
corner that cannot be blended, overlapping fillets → invalid solid) plus a bisected maximum size. The
bisection result is cached per (body geometry fingerprint, edges, size ratios), so an erroring dialog stays
responsive and a rebuild that re-creates the same body (any parameter edit) reuses it.
OCCT always propagates a fillet / chamfer along tangent-connected edges (there is no way to switch it off).
"""
from __future__ import annotations

import math
import re
import time
from collections import OrderedDict

import cadquery as cq
import numpy as np
from OCP.BRep import BRep_Tool
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepFilletAPI import BRepFilletAPI_MakeChamfer, BRepFilletAPI_MakeFillet
from OCP.ChFi3d import ChFi3d_Polynomial, ChFi3d_QuasiAngular, ChFi3d_Rational
from OCP.ChFiDS import ChFiDS_ErrorStatus
from OCP.GCPnts import GCPnts_AbscissaPoint
from OCP.BRepPrimAPI import BRepPrimAPI_MakePrism
from OCP.gp import gp_Pnt2d, gp_Vec
from OCP.TColgp import TColgp_Array1OfPnt2d
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.TopoDS import TopoDS

from ..core import naming
from ..core.geom import shape_fingerprint
from ..core.ops import _validate_result
from ..core.refs import ReferenceLost, _report_lost, resolve_edges, resolve_faces
from ..core.state import FeatureError, require_positive
from ..tessellate import edge_info

BISECT_STEPS = 10        # max-size search: iterations (precision = size / 2**steps)
BISECT_BUDGET = 2.0      # ... and seconds
CACHE_SIZE = 64          # cached max-size results (see _max_scale)

CROSS_SECTIONS = {"rational": ChFi3d_Rational, "polynomial": ChFi3d_Polynomial, "quasi_angular": ChFi3d_QuasiAngular}
RADIUS_TYPES = ("constant", "chord", "variable")


class BlendError(FeatureError):
    """A fillet / chamfer failure with the failing geometry: `badEdges` = [{m: [x,y,z]}] (edge midpoints or
    corner points); rebuild() copies it into the feature status and the dialog draws it red."""

    def __init__(self, msg, bad=None):
        super().__init__(msg)
        self.badEdges = [{"m": [round(float(c), 6) for c in p]} for p in (bad or [])]


# --------------------------------------------------------------------------- selection

def _empty_spec(spec):
    if spec in (None, "", [], {}):
        return True
    if spec == "all":
        return False
    if isinstance(spec, list):
        return not spec
    if not isinstance(spec, dict):
        return False
    return not (spec.get("items") or spec.get("selector") or spec.get("faces"))


def _check_selector(sel):
    try:
        cq.selectors.StringSyntaxSelector(sel)
    except Exception:  # noqa: BLE001  (pyparsing.ParseException: never show its grammar dump)
        raise FeatureError(f"Invalid edge selector '{sel}' – use e.g. >Z, |Z, %CIRCLE or '>Z and |X'") from None


class _Adj:
    """Edge → adjacent faces of one body."""

    def __init__(self, shape):
        self.map = TopTools_IndexedDataMapOfShapeListOfShape()
        TopExp.MapShapesAndAncestors_s(shape.wrapped, TopAbs_EDGE, TopAbs_FACE, self.map)

    def faces(self, edge):
        out = []
        idx = self.map.FindIndex(edge.wrapped)
        if idx:
            for f in self.map.FindFromIndex(idx):
                if not any(f.IsSame(u) for u in out):
                    out.append(f)
        return out


def _edge_convexity(edge, adj):
    """"seam" (one face), "smooth" (tangent faces), "convex" (outside corner) or "concave" (inside corner)."""
    faces = adj.faces(edge)
    if len(faces) < 2:
        return "seam"
    info = edge_info(edge.wrapped, faces)
    cv = info.get("convex")
    if cv is None:
        return "smooth" if info.get("f1") is not None and info.get("f2") is not None else "convex"
    return "convex" if cv else "concave"


def _edge_kind(edge, adj):
    """"sharp" for an edge between two faces that meet at an angle, "seam" for seam / free edges (one face),
    "smooth" where the two faces meet tangentially. Only sharp edges can be filleted or chamfered."""
    k = _edge_convexity(edge, adj)
    return k if k in ("seam", "smooth") else "sharp"


# ----------------------------------------------------------- live face / feature sets (Stage 3 / 3C)

def _feature_ids(v):
    """The `features` list of a set: feature ids (strings); anything else is ignored."""
    if isinstance(v, str):
        v = [v]
    return [str(x) for x in (v or []) if isinstance(x, (str, int)) and str(x)] if isinstance(v, list) else []


def owner(tag):
    """The feature a face belongs to for a feature selection ("select feature"): the creating feature
    (`ex1/side/l3` -> ex1), or for a copy the pattern / mirror / move that made it (`ex1/end@pat1:2` -> pat1,
    `b1/top@mv1` -> mv1; adjusted pattern re-runs `ex1@pat1:2/end` -> pat1)."""
    if not tag:
        return ""
    if "@" in tag:
        return re.split(r"[:/#@]", tag.rsplit("@", 1)[1], 1)[0]
    return naming.root(tag)


def _feature_faces(state, ids, key, alone, kind, where=""):
    """{body_id: [cq.Face]}: every face (of every body) that belongs to one of the features `ids` (by its
    persistent names, see owner()). A feature that no longer exists is a lost reference (`lost[key]`), one
    that is suppressed or has no faces left is a warning; when nothing is left and the set has no other
    selection (`alone`) the feature errors."""
    noun = kind.lower()
    if not naming.ENABLED:
        raise FeatureError(f"{kind}: selecting features needs face names (FORGE_NAMING is off)")
    feats = {str(g.get("id")): g for g in (getattr(state, "feature_list", None) or []) if isinstance(g, dict)}
    cur = state.feature.get("id") if isinstance(getattr(state, "feature", None), dict) else None
    earlier = naming.earlier_features()
    want, lost, notes = [], [], []
    for i, fid in enumerate(ids):
        g = feats.get(fid)
        label = f"'{g.get('name') or fid}'" if g else f"'{fid}'"
        if fid == cur:
            raise FeatureError(f"A {noun} cannot select itself as a feature")
        if feats and g is None:
            lost.append(i)
            notes.append(f"feature {label} no longer exists")
            continue
        if earlier is not None and fid not in earlier:
            raise FeatureError(f"Feature {label} comes after this {noun} in the timeline – only earlier "
                               f"features can be selected")
        if g is not None and g.get("suppressed"):
            notes.append(f"feature {label} is suppressed")
            continue
        want.append((fid, label))
    out: dict = {}
    found = set()
    if want:
        ids_set = {fid for fid, _l in want}
        tagged = False
        for b in state.bodies:
            tags = naming.body_tags(b)
            if tags is None:
                continue
            tagged = True
            fl = naming.faces_of(b["shape"])
            for k, tg in enumerate(tags):
                hit = {owner(t) for t in tg} & ids_set
                if hit and k < len(fl):
                    out.setdefault(b["id"], []).append(cq.Face(fl[k]))
                    found |= hit
        if not tagged and state.bodies:
            raise FeatureError(f"{kind}: the bodies have no face names – the features cannot be found")
        notes += [f"feature {label} has no faces on any body" for fid, label in want if fid not in found]
    if lost:
        _report_lost(state, key, lost)
    if not out:
        if alone:
            if lost and len(lost) == len(ids):
                raise ReferenceLost(f"Feature reference lost – reselect ({'; '.join(notes)})", {key: lost})
            raise FeatureError(f"{kind}{where}: nothing to {noun} – " + "; ".join(notes or ["no features selected"]))
    if notes:
        state.warnings.append(f"{kind}{where}: " + "; ".join(notes))
    return out


def _sharp_edges_of(faces_by_body, state, adjs, hint=False):
    """{body_id: [(edge, hint face | None)]}: the sharp edges of the faces (seam / tangent edges skipped)."""
    out: dict = {}
    for bid, faces in faces_by_body.items():
        adj = adjs.setdefault(bid, _Adj(state.body(bid)["shape"]))
        dst = out.setdefault(bid, [])
        for face in faces:
            for e in face.Edges():
                if _edge_kind(e, adj) == "sharp" and not any(e.isSame(x[0]) for x in dst):
                    dst.append((e, face.wrapped if hint else None))
    return out


def _family_pieces(state, tag, bid):
    """[(face tag, cq.Face)] of body `bid` when a later feature split the face named `tag` into pieces
    (`tag#1`, `tag#2`, ...) and no face carries `tag` itself; else []."""
    b = state.body(bid) if bid else None
    if b is None:
        return []
    out = []
    for bb in state.bodies:
        tags = naming.body_tags(bb)
        if tags is None:
            continue
        for k, tg in enumerate(tags):
            if tag in tg:
                return []          # the face still exists whole: the normal reference resolution
            if bb is b:
                piece = next((t for t in tg if t != tag and naming.family(t) == tag), None)
                if piece:
                    out.append((piece, cq.Face(naming.faces_of(bb["shape"])[k])))
    return out if len(out) > 1 else []


def _resolve_live_faces(state, spec, key):
    """resolve_faces() for a fillet's face sets (live face picks, rule fillet faces): a face picked by its name
    before a later feature split it stands for all of its pieces (keeps every piece of a selected face);
    everything else (untagged items, piece tags, faces that still exist) resolves as usual."""
    if isinstance(spec, list):
        spec = {"items": spec}
    if not isinstance(spec, dict):
        raise FeatureError("Bad face selection")
    items = list(spec.get("items") or [])
    extra: dict = {}
    if naming.ENABLED:
        for i, it in enumerate(items):
            tag = it.get("tag") if isinstance(it, dict) else None
            if not isinstance(tag, str) or not tag or "#" in tag:
                continue
            pieces = _family_pieces(state, tag, it.get("body") or spec.get("body"))
            if not pieces:
                continue
            bid = it.get("body") or spec.get("body")
            items[i] = {"tag": pieces[0][0], "body": bid}
            extra.setdefault(bid, []).extend(fc for _t, fc in pieces[1:])
    res = resolve_faces(state, {**spec, "items": items}, key=key)
    for bid, faces in extra.items():
        lst = res.setdefault(bid, [])
        lst.extend(fc for fc in faces if not any(fc.isSame(x) for x in lst))
    return res


def _set_edges(state, spec, key, adjs, features=None, kind="Fillet", where="", blunt=None):
    """{body_id: [(cq.Edge, hint face | None)]} for one set's edge spec (items / selector / live faces) and
    its feature selection (`features`: the sharp edges of every face the features made). `blunt` (list) gets
    `where` when the features have faces but none of their edges is sharp (all blended already)."""
    out: dict = {}
    if features:
        alone = _empty_spec(spec)
        fkey = key[:-len("edges")] + "features" if key.endswith("edges") else f"{key}.features"
        ff = _feature_faces(state, features, fkey, alone, kind, where)
        sharp = _sharp_edges_of(ff, state, adjs)
        if ff and not any(sharp.values()) and blunt is not None:
            blunt.append(where)
        for bid, lst in sharp.items():
            out.setdefault(bid, []).extend(lst)
        if alone:
            return out
    if spec == "all":
        return {b["id"]: [(e, None) for e in b["shape"].Edges()] for b in state.bodies}
    if isinstance(spec, list):
        spec = {"items": spec}
    if not isinstance(spec, dict):
        raise FeatureError("Bad edge selection")
    if spec.get("selector"):
        _check_selector(spec["selector"])
    if spec.get("items") or spec.get("selector"):
        res = resolve_edges(state, {k: v for k, v in spec.items() if k != "faces"}, key=key)
        for bid, edges in res.items():
            out.setdefault(bid, []).extend((e, None) for e in edges)
    if spec.get("faces"):
        fres = _resolve_live_faces(state, {"items": spec["faces"], "body": spec.get("body")}, key=f"{key}.faces")
        for bid, lst in _sharp_edges_of(fres, state, adjs, hint=True).items():
            out.setdefault(bid, []).extend(lst)
    return out


def _sets(f):
    """[(status key, edge spec, row)]: set 1 is the top-level `edges` (+ `features`) + size, then the `sets`
    rows (each with its own `edges`, `features` and size)."""
    out = []
    rows = [r for r in (f.get("sets") or []) if isinstance(r, dict)]
    if not _empty_set(f.get("edges"), f) or not rows:
        out.append(("edges", f.get("edges"), f))
    for i, row in enumerate(rows):
        out.append((f"sets.{i}.edges", row.get("edges"), row))
    return out


def _empty_set(spec, row):
    return _empty_spec(spec) and not _feature_ids(row.get("features"))


def _collect(state, kind, f, params_of):
    """Resolve every set: ({body_id: [(edge, params, hint face, set no)]}, adjacency cache).
    Smooth edges are dropped with a warning (an error when nothing else is left)."""
    sets = _sets(f)
    if all(_empty_set(spec, row) for _k, spec, row in sets):
        raise FeatureError(f"Select the edges (or faces / features) to {kind.lower()}")
    adjs: dict = {}
    per_body: dict = {}
    smooth = seam = 0
    blunt: list = []
    multi = len(sets) > 1
    for no, (key, spec, row) in enumerate(sets, 1):
        if _empty_set(spec, row):
            if multi:
                state.warnings.append(f"{kind}: set {no} has no edges")
            continue
        params = params_of(row, f"Set {no}: " if multi else "")
        feats = _feature_ids(row.get("features"))
        for bid, lst in _set_edges(state, spec, key, adjs, feats, kind,
                                   f" set {no}" if multi else "", blunt).items():
            adj = adjs.setdefault(bid, _Adj(state.body(bid)["shape"]))
            dst = per_body.setdefault(bid, [])
            for e, hint in lst:
                if any(e.isSame(x[0]) for x in dst):
                    continue    # an edge in several sets: the first set wins
                if hint is None:
                    ek = _edge_kind(e, adj)
                    if ek != "sharp":
                        smooth += ek == "smooth"
                        seam += ek == "seam"    # seam / free edges (e.g. from "all") are skipped silently
                        continue
                dst.append((e, params, hint, no))
    per_body = {k: v for k, v in per_body.items() if v}
    noun = kind.lower()
    nosharp = ("no sharp edges are left on the faces of the selected features (they meet their neighbours "
               "smoothly, e.g. filleted already)")
    if not per_body:
        if blunt:
            raise FeatureError(f"{kind}{blunt[0]}: {nosharp} – nothing to {noun}")
        if smooth:
            raise FeatureError(f"The selected edge{'s are' if smooth > 1 else ' is'} smooth (the faces meet "
                               f"tangentially) – there is nothing to {noun}")
        if seam:
            raise FeatureError(f"The selected edge{'s are seam edges' if seam > 1 else ' is a seam edge'} (it lies "
                               f"inside one face) – there is nothing to {noun}")
        raise FeatureError("No edges matched the selection")
    for where in blunt:
        state.warnings.append(f"{kind}{where}: {nosharp}")
    if smooth:
        state.warnings.append(f"{kind}: skipped {smooth} smooth edge{'s' if smooth > 1 else ''} (the faces meet "
                              f"tangentially – nothing to {noun})")
    return per_body, adjs


# --------------------------------------------------------------------------- rule fillet

RULE_FILTERS = {"both": ("convex", "concave"), "rounds": ("convex",), "fillets": ("concave",)}


def _rule_collect(state, f, params):
    """Rule fillet: every sharp edge of the selected faces / bodies (rule all) or the edges where a
    face of `faces` meets a face of `faces2` (rule between), filtered to rounds (convex) / fillets (concave)."""
    rule = f.get("rule") or "all"
    if rule not in ("all", "between"):
        raise FeatureError(f"Unknown rule '{rule}' (all or between)")
    filt = f.get("edgeFilter") or "both"
    if filt not in RULE_FILTERS:
        raise FeatureError(f"Unknown edge filter '{filt}' (both, rounds or fillets)")
    keep = RULE_FILTERS[filt]
    body_ids = [b for b in (f.get("bodies") or []) if b]
    has_faces = not _empty_spec(f.get("faces"))
    feats1, feats2 = _feature_ids(f.get("features")), _feature_ids(f.get("features2"))
    if not has_faces and not body_ids and not feats1:
        raise FeatureError("Select the faces or bodies (or features) for the rule fillet" if rule == "all" else
                           "Select the first set of faces / features for the rule fillet")
    set1: dict = {}

    def add(dst, res):
        for bid, faces in res.items():
            lst = dst.setdefault(bid, [])
            lst.extend(fc for fc in faces if not any(fc.isSame(x) for x in lst))
    if has_faces:
        add(set1, _resolve_live_faces(state, f.get("faces"), key="faces"))
    if feats1:
        add(set1, _feature_faces(state, feats1, "features", not has_faces and not body_ids, "Fillet"))
    for bid in body_ids:
        b = state.body(bid)
        if b is None:
            raise FeatureError(f"Body '{bid}' does not exist")
        add(set1, {bid: b["shape"].Faces()})
    set2: dict = {}
    if rule == "between":
        has2 = not _empty_spec(f.get("faces2"))
        if not has2 and not feats2:
            raise FeatureError("Select the second set of faces / features (Between faces/features)")
        if has2:
            add(set2, _resolve_live_faces(state, f.get("faces2"), key="faces2"))
        if feats2:
            add(set2, _feature_faces(state, feats2, "features2", not has2, "Fillet"))
    adjs: dict = {}
    per_body: dict = {}
    found = 0
    for bid, faces1 in set1.items():
        if rule == "between" and bid not in set2:
            continue
        adj = adjs.setdefault(bid, _Adj(state.body(bid)["shape"]))
        faces2 = set2.get(bid, [])
        dst = per_body.setdefault(bid, [])
        for face in faces1:
            for e in face.Edges():
                if any(e.isSame(x[0]) for x in dst):
                    continue
                if rule == "between":
                    others = [x for x in adj.faces(e) if not x.IsSame(face.wrapped)]
                    if not any(o.IsSame(g.wrapped) for o in others for g in faces2):
                        continue
                ck = _edge_convexity(e, adj)
                if ck in ("seam", "smooth"):
                    continue
                found += 1
                if ck in keep:
                    dst.append((e, params, None, 1))
    per_body = {k: v for k, v in per_body.items() if v}
    if not per_body:
        if rule == "between" and not found:
            raise FeatureError("The two face sets share no sharp edges – pick faces that meet each other")
        if found:
            what = {"rounds": ("Rounds only", "convex (outside)"), "fillets": ("Fillets only", "concave (inside)")}[filt]
            raise FeatureError(f"{what[0]}: the selection has no {what[1]} edges – nothing to fillet")
        raise FeatureError("The selected faces have no sharp edges to fillet")
    return per_body, adjs


# --------------------------------------------------------------------------- radius laws

def _curve_ends(e):
    c = BRepAdaptor_Curve(e.wrapped)
    a, b = c.Value(c.FirstParameter()), c.Value(c.LastParameter())
    return np.array([a.X(), a.Y(), a.Z()]), np.array([b.X(), b.Y(), b.Z()])


def _point_at(e, u):
    """Point at arc-length fraction u from the curve's first parameter (payload point `a`)."""
    c = BRepAdaptor_Curve(e.wrapped)
    u0, u1 = c.FirstParameter(), c.LastParameter()
    L = GCPnts_AbscissaPoint.Length_s(c)
    if L <= 1e-12:
        p = c.Value(u0)
    else:
        ap = GCPnts_AbscissaPoint(c, u * L, u0)
        p = c.Value(ap.Parameter() if ap.IsDone() else u0 + u * (u1 - u0))
    return np.array([p.X(), p.Y(), p.Z()])


def _spine(shape, e):
    """(reversed, edges in the tangent chain) of the fillet contour OCCT builds from edge e: reversed = the
    contour starts at the edge's curve end `b` (positions are measured from `a`)."""
    mk = BRepFilletAPI_MakeFillet(shape.wrapped, ChFi3d_Rational)
    mk.Add(1.0, e.wrapped)
    ic = mk.Contour(e.wrapped)
    if not ic:
        return False, 1
    v = BRep_Tool.Pnt_s(mk.FirstVertex(ic))
    p = np.array([v.X(), v.Y(), v.Z()])
    a, b = _curve_ends(e)
    return bool(np.linalg.norm(p - b) + 1e-9 < np.linalg.norm(p - a)), mk.NbEdges(ic)


def _face_angle(e, adj, u):
    """Angle (rad) between the outward normals of the edge's two faces at fraction u."""
    faces = adj.faces(e)
    if len(faces) < 2:
        return None
    p = cq.Vector(*_point_at(e, u))
    ns = [cq.Face(TopoDS.Face_s(fc)).normalAt(p) for fc in faces[:2]]
    d = max(-1.0, min(1.0, ns[0].normalized().dot(ns[1].normalized())))
    return math.acos(d)


def _prepare_fillet(shape, entries, adj, state):
    """Turn every chord / variable entry into an OCCT law: entry params get `law` = r (float) or
    [(spine u, r)] (unscaled), in the orientation of the contour OCCT builds. Chain notes go to warnings."""
    out, chained = [], 0
    for e, p, h, no in entries:
        mode = p.get("mode", "constant")
        if mode == "constant":
            out.append((e, p, h, no))
            continue
        if mode == "chord":
            us = (0.02, 0.25, 0.5, 0.75, 0.98)
            angs = [_face_angle(e, adj, u) for u in us]
            if any(a is None or a < 1e-3 for a in angs):
                raise FeatureError("Chord length: the faces at this edge meet tangentially – nothing to fillet")
            rs = [p["c"] / (2 * math.sin(a / 2)) for a in angs]
            if max(rs) - min(rs) <= 1e-3 * max(rs):
                law = rs[2]
            else:
                law = list(zip(us, rs))
                law = [(0.0, law[0][1])] + law[1:-1] + [(1.0, law[-1][1])]
        else:
            law = [(0.0, p["r"])] + list(p["pts"]) + [(1.0, p["rEnd"])]
            if max(r for _u, r in law) - min(r for _u, r in law) <= 1e-9:
                law = p["r"]
        if not isinstance(law, float):
            rev, nb = _spine(shape, e)
            if nb > 1:
                chained += 1
            if rev:
                law = [(1.0 - u, r) for u, r in reversed(law)]
        out.append((e, {**p, "law": law}, h, no))
    if chained:
        state.warnings.append("Fillet: a varying radius runs along the whole tangent chain of the edge "
                              "(OCCT fillets tangent-connected edges together)")
    return out


def _add_fillet(mk, e, p, scale):
    law = p["law"] if "law" in p else p["r"]
    if isinstance(law, (int, float)):
        mk.Add(float(law) * scale, e.wrapped)
        return
    arr = TColgp_Array1OfPnt2d(1, len(law))
    for i, (u, r) in enumerate(law, 1):
        arr.SetValue(i, gp_Pnt2d(float(u), float(r) * scale))
    mk.Add(arr, e.wrapped)


# --------------------------------------------------------------------------- makers

def _edge_mid(e):
    return list(e.positionAt(0.5))


def _fmt(v):
    return f"{v:.3g}" if abs(v) < 1000 else f"{v:.0f}"


_STRIPE_REASON = {
    ChFiDS_ErrorStatus.ChFiDS_WalkingFailure: "too_large",
    ChFiDS_ErrorStatus.ChFiDS_StartsolFailure: "too_large",
    ChFiDS_ErrorStatus.ChFiDS_TwistedSurface: "twisted",
}


def _chamfer_face(e, hint, adj, flip):
    """Face 1 (where `distance` is measured) of a two-distance / distance-angle chamfer (see module doc)."""
    faces = adj.faces(e)
    if len(faces) < 2:
        return faces[0] if faces else None
    if hint is not None and any(hint.IsSame(x) for x in faces):
        f1 = next(x for x in faces if hint.IsSame(x))
    else:
        info = edge_info(e.wrapped, faces)
        ns = [info.get("f1"), info.get("f2")]
        if any(n is None for n in ns):
            f1 = faces[0]
        else:
            key = [(-round(abs(n[2]), 6), -round(abs(n[1]), 6), -round(abs(n[0]), 6), i) for i, n in enumerate(ns)]
            f1 = faces[min(key)[3]]
    if flip:
        return next(x for x in faces if not x.IsSame(f1))
    return f1


def _build(kind, shape, entries, scale, adj, fshape=ChFi3d_Rational):
    """Run the maker once with every size multiplied by `scale`. Returns (valid result | None, failure)."""
    fail = {"reasons": set(), "bad": [], "corners": []}
    try:
        if kind == "Fillet":
            mk = BRepFilletAPI_MakeFillet(shape.wrapped, fshape)
            for e, p, _h, _n in entries:
                _add_fillet(mk, e, p, scale)
        else:
            mk = BRepFilletAPI_MakeChamfer(shape.wrapped)
            for e, p, h, _n in entries:
                face = None if p["type"] == "equal" else _chamfer_face(e, h, adj, p["flip"])
                if face is None:
                    mk.Add(p["d"] * scale, e.wrapped)
                elif p["type"] == "two":
                    mk.Add(p["d"] * scale, p["d2"] * scale, e.wrapped, TopoDS.Face_s(face))
                else:
                    mk.AddDA(p["d"] * scale, math.radians(p["a"]), e.wrapped, TopoDS.Face_s(face))
        mk.Build()
        done = mk.IsDone()
    except Exception:  # noqa: BLE001  (StdFail_NotDone / Standard_Failure raised inside ChFi3d)
        done = False
    if done:
        try:
            return _validate_result(cq.Shape.cast(mk.Shape()), kind), fail
        except Exception:  # noqa: BLE001
            fail["reasons"].add("invalid")
            return None, fail
    if kind == "Fillet":
        try:
            nc = mk.NbContours()
            for i in range(1, mk.NbFaultyContours() + 1):
                ic = mk.FaultyContour(i)
                if not 1 <= ic <= nc:
                    # OCCT can report a contour index past NbContours (a stripe it dropped); StripeStatus /
                    # NbEdges on it dereference a null stripe and crash the process (access violation)
                    fail["reasons"].add("contour")
                    continue
                fail["reasons"].add(_STRIPE_REASON.get(mk.StripeStatus(ic), "contour"))
                for j in range(1, mk.NbEdges(ic) + 1):
                    fail["bad"].append(_edge_mid(cq.Edge(mk.Edge(ic, j))))
            for i in range(1, mk.NbFaultyVertices() + 1):
                p = BRep_Tool.Pnt_s(mk.FaultyVertex(i))
                fail["reasons"].add("corner")
                fail["corners"].append([p.X(), p.Y(), p.Z()])
        except Exception:  # noqa: BLE001
            pass
    if not fail["reasons"]:
        fail["reasons"].add("kernel")
    return None, fail


def _main_size(kind, p):
    """The size a set is described by (radius, chord length, start radius, chamfer distance 1)."""
    if kind != "Fillet":
        return p["d"]
    return p["c"] if p.get("mode") == "chord" else p["r"]


_MAX_CACHE: OrderedDict = OrderedDict()


def _cache_key(kind, shape, entries, fshape):
    """Key of a max-size search: body shape, edges and the size *ratios* (all sizes / the first set's), so a
    result found for one size is reused when only the overall size changes (dialog typing, handle drags)."""
    ref = _main_size(kind, entries[0][1]) or 1.0

    def norm(p):
        out = []
        for k in sorted(p):
            v = p[k]
            if k in ("r", "rEnd", "c", "d", "d2"):
                v = round(v / ref, 6)
            elif k == "pts":
                v = tuple((round(u, 6), round(r / ref, 6)) for u, r in v)
            elif k == "law":
                v = round(v / ref, 6) if isinstance(v, float) else tuple((round(u, 6), round(r / ref, 6)) for u, r in v)
            out.append((k, v))
        return tuple(out)
    edges = tuple((tuple(round(c, 5) for c in _edge_mid(e)), norm(p), no) for e, p, _h, no in entries)
    try:
        sh = shape_fingerprint(shape)   # geometric: survives rebuilds that re-create the same body
    except Exception:  # noqa: BLE001
        sh = (shape.hashCode(), round(shape.Volume(), 4))
    return kind, sh, int(fshape), edges


def _max_scale(kind, shape, entries, adj, fshape=ChFi3d_Rational):
    """Largest size scale (0..1) that still builds a valid result: bisection, BISECT_STEPS / BISECT_BUDGET.
    Cached as an absolute size of the first set (see _cache_key, so typing / dragging other failing sizes
    reuses it): this is only called after `ref` failed, so any failing size above the cached maximum has the
    same maximum (to the bisection precision of the first search)."""
    ref = _main_size(kind, entries[0][1])
    key = _cache_key(kind, shape, entries, fshape)
    hit = _MAX_CACHE.get(key)
    if hit is not None and ref > 0:
        best, _failed = hit
        if ref > best:
            _MAX_CACHE.move_to_end(key)
            return min(1.0, best / ref)
    lo, hi = 0.0, 1.0
    t0 = time.monotonic()
    for _ in range(BISECT_STEPS):
        if time.monotonic() - t0 > BISECT_BUDGET:
            break
        mid = (lo + hi) / 2
        try:
            res, _f = _build(kind, shape, entries, mid, adj, fshape)
        except Exception:  # noqa: BLE001
            res = None
        if res is not None:
            lo = mid
        else:
            hi = mid
    _MAX_CACHE[key] = (lo * ref, ref)
    while len(_MAX_CACHE) > CACHE_SIZE:
        _MAX_CACHE.popitem(last=False)
    return lo


def _sizes(kind, entries):
    """[(set no, size)] — the radius / first distance of each set involved."""
    out = {}
    for _e, p, _h, no in entries:
        out.setdefault(no, _main_size(kind, p))
    return sorted(out.items())


def _noun(kind, entries):
    if kind != "Fillet":
        return "distance"
    modes = {p.get("mode", "constant") for _e, p, _h, _n in entries}
    if modes == {"chord"}:
        return "chord length"
    if modes == {"variable"}:
        return "start radius"
    return "radius"


def _hint(kind, entries, scale):
    noun = _noun(kind, entries)
    if scale <= 0:
        return f" No {noun} works for these edges – check the selection or {kind.lower()} them in separate features."
    sizes = _sizes(kind, entries)
    variable = any(p.get("mode") == "variable" for _e, p, _h, _n in entries)
    if len(sizes) == 1 and not variable:
        v = math.floor(sizes[0][1] * scale * 100) / 100
        return f" Largest {noun} that works: {_fmt(v)} mm." if v > 0 else f" Largest {noun} that works: < 0.01 mm."
    if len(sizes) == 1:
        return f" About {int(scale * 100)} % of the current radii works."
    parts = ", ".join(f"set {no}: {_fmt(math.floor(v * scale * 100) / 100)}" for no, v in sizes)
    return f" About {int(scale * 100)} % of the current sizes works ({parts} mm)."


def _failure_message(kind, entries, fail):
    noun = _noun(kind, entries)
    sizes = _sizes(kind, entries)
    size = f"{noun} {_fmt(sizes[0][1])} mm" if len(sizes) == 1 else f"the {noun.split()[-1]}s"
    variable = any(p.get("mode") == "variable" for _e, p, _h, _n in entries)
    if variable:
        size, noun = "the radii", "radius"
    verb = "is" if len(sizes) == 1 and not variable else "are"
    nbad = len(fail["bad"])
    on = f" on {nbad} edge{'s' if nbad != 1 else ''} (red)" if nbad else ""
    r = fail["reasons"]
    if "invalid" in r:
        return (f"{kind} produced invalid geometry: {size} {verb} too large for the selected edges "
                f"(neighbouring {kind.lower()}s overlap or run off a face).")
    if "corner" in r and not nbad:
        pts = "; ".join("(" + ", ".join(_fmt(c) for c in p) + ")" for p in fail["corners"][:2])
        return (f"{kind} failed: cannot blend the corner at {pts} (red) – try different {noun}s or "
                f"{kind.lower()} these edges in separate features.")
    if "twisted" in r:
        return f"{kind} failed{on}: the blend surface would twist – try a smaller {noun}."
    if "too_large" in r:
        return f"{kind} failed{on}: {size} {verb} too large for the adjacent faces."
    return f"{kind} failed{on}: the geometry kernel could not build it with {size}."


def _refind(mk, shape, res, e):
    """Edge(s) of the result that edge e of `shape` became after a fillet maker (history, then same edge,
    then the nearest edge of the same type by midpoint)."""
    try:
        lst = [cq.Edge(TopoDS.Edge_s(x)) for x in mk.Modified(e.wrapped)]
    except Exception:  # noqa: BLE001
        lst = []
    if lst:
        return lst
    same = [x for x in res.Edges() if x.isSame(e)]
    if same:
        return same
    m = np.array(_edge_mid(e))
    cands = [x for x in res.Edges() if x.geomType() == e.geomType()]
    if not cands:
        return []
    best = min(cands, key=lambda x: float(np.linalg.norm(np.array(_edge_mid(x)) - m)))
    return [best] if np.linalg.norm(np.array(_edge_mid(best)) - m) < 0.5 * max(e.Length(), 1e-3) else []


def _two_pass(kind, shape, entries, adj, fshape):
    """Fallback when OCCT cannot blend convex and concave edges in one maker (typically where an inside-corner
    fillet ends at an outside edge): fillet the concave edges first, then the convex ones on that result (they
    follow their new tangent chains). Constant sizes only. Returns the valid result or None."""
    if any(not isinstance(p.get("law", p.get("r")), (int, float)) for _e, p, _h, _n in entries):
        return None    # radius laws are tied to the original edges' parametrisation
    conc = [x for x in entries if _edge_convexity(x[0], adj) == "concave"]
    conv = [x for x in entries if _edge_convexity(x[0], adj) == "convex"]
    if not conc or not conv:
        return None
    try:
        mk = BRepFilletAPI_MakeFillet(shape.wrapped, fshape)
        for e, p, _h, _n in conc:
            _add_fillet(mk, e, p, 1.0)
        mk.Build()
        if not mk.IsDone():
            return None
        mid = _validate_result(cq.Shape.cast(mk.Shape()), kind)
        if len(mid.Solids()) != 1:
            return None
        mid = mid.Solids()[0]
        second = []
        for e, p, h, no in conv:
            for x in _refind(mk, shape, mid, e):
                if not any(x.isSame(y[0]) for y in second):
                    second.append((x, p, h, no))
        if not second:
            return None
        res, _f = _build(kind, mid, second, 1.0, _Adj(mid), fshape)
        return res
    except Exception:  # noqa: BLE001
        return None


def _blend(state, kind, per_body, adjs, fshape=ChFi3d_Rational, two_pass=False):
    for bid, entries in per_body.items():
        b = state.body(bid)
        adj = adjs.setdefault(bid, _Adj(b["shape"]))
        if kind == "Fillet":
            entries = _prepare_fillet(b["shape"], entries, adj, state)
        res, fail = _build(kind, b["shape"], entries, 1.0, adj, fshape)
        if res is not None:
            state.set_shape(b, res)
            continue
        if two_pass and kind == "Fillet":
            res = _two_pass(kind, b["shape"], entries, adj, fshape)
            if res is not None:
                state.set_shape(b, res)
                state.warnings.append("Fillet: the inside (concave) edges were filleted first and the outside "
                                      "(convex) edges on that result – the kernel cannot blend both at the corners "
                                      "where they meet")
                continue
        bad = fail["bad"] + fail["corners"]
        if "invalid" in fail["reasons"] or not bad:
            bad = [_edge_mid(e) for e, *_ in entries]
        scale = _max_scale(kind, b["shape"], entries, adj, fshape)
        if fail["reasons"] == {"kernel"} and scale > 0:
            fail["reasons"] = {"too_large"}   # a smaller size builds: the size is the problem
        raise BlendError(_failure_message(kind, entries, fail) + _hint(kind, entries, scale), bad)


# --------------------------------------------------------------------------- full round

def _unit(v):
    v = np.asarray(v, float)
    n = np.linalg.norm(v)
    return v / n if n > 1e-12 else None


def _vec(v):
    return np.array([v.x, v.y, v.z], float)


def _plane_of(face):
    """(point, outward unit normal) of a planar cq.Face, or None."""
    if face.geomType() != "PLANE":
        return None
    c = face.Center()
    return _vec(c), _unit(_vec(face.normalAt(c)))


def _line_dir(e):
    if e.geomType() != "LINE":
        return None
    a, b = _curve_ends(e)
    return _unit(b - a)


def _shared_edges(f1, f2):
    return [e for e in f1.Edges() if any(e.isSame(x) for x in f2.Edges())]


def _auto_sides(center, adj):
    """Side faces of a full round: the faces across the center face's longest pair of parallel line edges."""
    lines = [(e, _line_dir(e)) for e in center.Edges()]
    lines = [(e, d) for e, d in lines if d is not None]
    best = None
    for i in range(len(lines)):
        for j in range(i + 1, len(lines)):
            (e1, d1), (e2, d2) = lines[i], lines[j]
            if abs(abs(float(d1 @ d2)) - 1) > 1e-6:
                continue
            a1, _ = _curve_ends(e1)
            a2, _ = _curve_ends(e2)
            gap = a2 - a1
            if np.linalg.norm(gap - (gap @ d1) * d1) < 1e-6:
                continue    # collinear pieces of one side
            s1 = [x for x in adj.faces(e1) if not x.IsSame(center.wrapped)]
            s2 = [x for x in adj.faces(e2) if not x.IsSame(center.wrapped)]
            if not s1 or not s2 or s1[0].IsSame(s2[0]):
                continue
            score = min(e1.Length(), e2.Length())
            if best is None or score > best[0] + 1e-9:
                best = (score, cq.Face(TopoDS.Face_s(s1[0])), cq.Face(TopoDS.Face_s(s2[0])))
    if best is None:
        raise FeatureError("Full round: no pair of side faces found – the center face needs two parallel "
                           "straight edges (or pick Side 1 and Side 2)")
    return best[1], best[2]


def _full_round_tool(center, s1, s2, diag):
    """Solid to cut away so that the arc tangent to the center face and both side faces replaces the center
    face (planar faces, prismatic along the center face's side edges)."""
    pc, s1p, s2p = _plane_of(center), _plane_of(s1), _plane_of(s2)
    if pc is None or s1p is None or s2p is None:
        raise FeatureError("Full round needs a planar center face between two planar side faces "
                           "(curved faces are not supported)")
    e1, e2 = _shared_edges(center, s1), _shared_edges(center, s2)
    if not e1 or not e2:
        raise FeatureError("Full round: Side 1 and Side 2 must both share an edge with the center face")
    d1, d2 = _line_dir(e1[0]), _line_dir(e2[0])
    if d1 is None or d2 is None or abs(abs(float(d1 @ d2)) - 1) > 1e-6:
        raise FeatureError("Full round: the side faces must meet the center face along parallel straight edges")
    a = d1
    (p0, n), (q1, n1), (q2, n2) = pc, s1p, s2p
    if max(abs(float(a @ n)), abs(float(a @ n1)), abs(float(a @ n2))) > 1e-6:
        raise FeatureError("Full round: the faces must be prismatic along the side edges")
    if float(n1 @ n2) > 1 - 1e-6:
        raise FeatureError("Full round: Side 1 and Side 2 are the same face direction")
    # centre c and radius r of the circle tangent (inside the material) to the three planes, in the
    # cross-section plane through p0
    A = np.array([[*n, 1.0], [*n1, 1.0], [*n2, 1.0], [*a, 0.0]])
    rhs = np.array([n @ p0, n1 @ q1, n2 @ q2, a @ p0])
    try:
        sol = np.linalg.solve(A, rhs)
    except np.linalg.LinAlgError:
        raise FeatureError("Full round: the side faces do not enclose the center face") from None
    c, r = sol[:3], float(sol[3])
    if not r > 1e-6:
        raise FeatureError("Full round: the side faces open away from the center face – no round fits")
    t0, t1, t2 = c + r * n, c + r * n1, c + r * n2
    tol = max(1e-4, 1e-6 * diag)
    for t, s, name in ((t1, s1, "Side 1"), (t2, s2, "Side 2")):
        if s.distance(cq.Vertex.makeVertex(*t)) > tol * 10:
            raise FeatureError(f"Full round: {name} is too short – the round (radius {_fmt(r)} mm) touches it "
                               f"{_fmt(float(n @ (p0 - t)))} mm below the center face")
    if center.distance(cq.Vertex.makeVertex(*t0)) > tol * 10:
        raise FeatureError("Full round: the round's top point lies outside the center face")
    # cross-section corners on the edge lines, in the plane through c
    def on_plane(q):
        return q - a * float(a @ (q - c))
    k1 = on_plane(_curve_ends(e1[0])[0])
    k2 = on_plane(_curve_ends(e2[0])[0])
    eps = max(1e-3, 1e-4 * diag)
    poly = [k1 + eps * (n + n1), k2 + eps * (n + n2), t2 + eps * n2, t1 + eps * n1]
    # axial extent of the center face
    proj = [float(a @ (_vec(v.Center()) - c)) for v in center.Vertices()]
    lo, hi = min(proj), max(proj)
    if hi - lo < 1e-6:
        raise FeatureError("Full round: the center face has no length along its side edges")
    pts = [cq.Vector(*(p + a * lo)) for p in poly]
    wire = cq.Wire.makePolygon(pts, close=True)
    prism = cq.Shape.cast(BRepPrimAPI_MakePrism(cq.Face.makeFromWires(wire).wrapped,
                                                gp_Vec(*(a * (hi - lo)))).Shape())
    cyl = cq.Solid.makeCylinder(r, hi - lo + 2 * eps, cq.Vector(*(c + a * (lo - eps))), cq.Vector(*a))
    tool = prism.cut(cyl)
    return tool, r


def _full_round(state, f):
    spec = f.get("center")
    if _empty_spec(spec):
        raise FeatureError("Select the center face of the full round fillet")
    centers = resolve_faces(state, spec, key="center")
    n_center = sum(len(v) for v in centers.values())
    sides = [f.get("side1"), f.get("side2")]
    explicit = [not _empty_spec(x) for x in sides]
    picked = None
    if any(explicit):
        if not all(explicit):
            raise FeatureError("Select both Side 1 and Side 2 (or neither, to find them automatically)")
        if n_center > 1:
            raise FeatureError("Side 1 / Side 2 can only be picked for a single center face")
        picked = []
        for key, sp in zip(("side1", "side2"), sides):
            res = resolve_faces(state, sp, key=key)
            fl = [x for v in res.values() for x in v]
            if len(fl) != 1:
                raise FeatureError(f"{'Side 1' if key == 'side1' else 'Side 2'}: pick exactly one face")
            picked.append(fl[0])
    for bid, faces in centers.items():
        b = state.body(bid)
        shape = b["shape"]
        adj = _Adj(shape)
        diag = shape.BoundingBox().DiagonalLength
        tools, bad = [], []
        for cf in faces:
            if cf.geomType() != "PLANE":
                raise BlendError("Full round needs a planar center face (curved center faces are not supported)",
                                 [_vec(cf.Center())])
            s1, s2 = picked if picked else _auto_sides(cf, adj)
            if s1.isSame(cf) or s2.isSame(cf) or s1.isSame(s2):
                raise FeatureError("Full round: the center face and the two side faces must be three different faces")
            try:
                tool, _r = _full_round_tool(cf, s1, s2, diag)
            except FeatureError as exc:
                raise BlendError(str(exc), [_vec(cf.Center())]) from None
            tools.append(tool)
            bad.append(_vec(cf.Center()))
        try:
            res = shape.cut(*tools)
            res = _validate_result(res, "Fillet")
        except FeatureError:
            raise
        except Exception:  # noqa: BLE001
            raise BlendError("Full round failed: the round could not be cut from the body", bad) from None
        solids = res.Solids() if hasattr(res, "Solids") else []
        if len(solids) != 1:
            raise BlendError("Full round failed: the result is not one solid (the round cuts the body apart)", bad)
        res = solids[0]
        try:
            cleaned = res.clean()   # merge the round's cylinder pieces (one face per round)
            if cleaned.isValid():
                res = cleaned
        except Exception:  # noqa: BLE001
            pass
        if not res.Volume() < shape.Volume() - 1e-9:
            raise BlendError("Full round removed no material", bad)
        state.set_shape(b, res)


# --------------------------------------------------------------------------- handlers

def _num(ctx, v, default=None):
    x = ctx.ev(v, default)
    if not math.isfinite(x):
        raise FeatureError(f"Bad value {v!r}")
    return x


def _radius_of(ctx):
    def get(row, label):
        t = row.get("radiusType") or "constant"
        if t not in RADIUS_TYPES:
            raise FeatureError(f"{label}Unknown radius type '{t}' (constant, chord or variable)")
        if t == "chord":
            return {"mode": "chord", "c": require_positive(f"{label}Chord length", ctx.ev(row.get("chord"), 1))}
        r = require_positive(f"{label}Radius", ctx.ev(row.get("radius"), 1))
        if t == "constant":
            return {"mode": "constant", "r": r}
        end = row.get("radiusEnd")
        r_end = require_positive(f"{label}End radius", ctx.ev(end) if end not in (None, "") else r)
        pts = []
        for i, pt in enumerate(row.get("radiusPoints") or [], 1):
            if not isinstance(pt, dict):
                raise FeatureError(f"{label}Radius point {i}: bad value")
            u = _num(ctx, pt.get("position"), 0.5)
            if not 0 < u < 1:
                raise FeatureError(f"{label}Radius point {i}: position must be between 0 and 1 (got {u:g})")
            rr = ctx.ev(pt.get("radius"), r)
            if not (math.isfinite(rr) and rr > 0):
                raise FeatureError(f"{label}Radius point {i}: radius must be greater than 0 (got {rr:g}) – "
                                   f"the kernel cannot fade a fillet out to zero")
            pts.append((u, rr))
        pts.sort()
        if any(pts[i + 1][0] - pts[i][0] < 1e-6 for i in range(len(pts) - 1)):
            raise FeatureError(f"{label}Two radius points share the same position")
        return {"mode": "variable", "r": r, "rEnd": r_end, "pts": tuple(pts)}
    return get


def _chamfer_of(ctx):
    def get(row, label):
        t = row.get("chamferType")
        if t in (None, ""):
            t = "two" if row.get("distance2") not in (None, "") else "equal"
        if t not in ("equal", "two", "angle"):
            raise FeatureError(f"{label}Unknown chamfer type '{t}' (equal, two or angle)")
        p = {"type": t, "d": require_positive(f"{label}Distance", ctx.ev(row.get("distance"), 1)),
             "flip": bool(row.get("flip"))}
        if t == "two":
            d2 = row.get("distance2")
            p["d2"] = require_positive(f"{label}Distance 2", ctx.ev(d2) if d2 not in (None, "") else p["d"])
        elif t == "angle":
            a = ctx.ev(row.get("angle"), 45)
            if not math.isfinite(a) or not 0 < a < 90:
                raise FeatureError(f"{label}Angle must be between 0 and 90° (got {a:g})")
            p["a"] = a
        return p
    return get


def f_fillet(state, ctx, f):
    ft = f.get("filletType") or "fillet"
    cs = f.get("crossSection") or "rational"
    if cs not in CROSS_SECTIONS:
        raise FeatureError(f"Unknown cross section '{cs}' (rational, polynomial or quasi_angular)")
    if ft == "full_round":
        _full_round(state, f)
        return
    if ft == "rule":
        params = {"mode": "constant", "r": require_positive("Radius", ctx.ev(f.get("radius"), 1))}
        per_body, adjs = _rule_collect(state, f, params)
    elif ft == "fillet":
        per_body, adjs = _collect(state, "Fillet", f, _radius_of(ctx))
    else:
        raise FeatureError(f"Unknown fillet type '{ft}' (fillet, rule or full_round)")
    _blend(state, "Fillet", per_body, adjs, CROSS_SECTIONS[cs], two_pass=True)


def f_chamfer(state, ctx, f):
    per_body, adjs = _collect(state, "Chamfer", f, _chamfer_of(ctx))
    _blend(state, "Chamfer", per_body, adjs)


HANDLERS = {"fillet": f_fillet, "chamfer": f_chamfer}
