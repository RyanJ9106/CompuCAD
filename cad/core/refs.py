"""Resolving references: edges, faces, planes and axes.

Face / edge references are geometric signatures recorded when the user picked them ("robust references
v1"). On rebuild each item is matched against the current geometry: candidates are filtered by body, type,
normal / cylinder axis / edge convexity, ranked by distance, and *rejected* when the best match is too far
away or ambiguous, so a reference is never silently re-bound to some other face or edge.

- face item {p, q, n, t, a, r, axis, body}: p = centroid, q = clicked point, n = normal (planar faces),
  t = surface type, a = area, r / axis = cylinder radius / axis direction. Ranked by the distance from q to
  the face, then by the centroid distance. Items without q (legacy {p, n}) use the smaller of the
  p-to-face and p-to-centroid distances. A lost face item is an error ("Face reference lost – reselect").
- edge item {m, t, len, dir, r, f1, f2, convex, body}: m = midpoint, dir = line direction, f1 / f2 =
  normals of the adjacent faces, convex = outside corner. Ranked by the distance from m to the edge plus
  direction / face-normal penalties, then by the midpoint distance. Lost items are a warning and their
  indices go to the feature status `lost` ({"edges": [1]}); if every item is lost the feature fails.
- Keys missing from an item skip their filter; legacy items get a slightly looser tolerance.

Tolerance: max(1 mm, 5 % of the candidate body's bounding-box diagonal) (legacy items: 2 mm floor).
"""
from __future__ import annotations

import math

import cadquery as cq
import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve
from OCP.BRepBndLib import BRepBndLib
from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.Bnd import Bnd_Box
from OCP.TopAbs import TopAbs_EDGE, TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedDataMapOfShapeListOfShape
from OCP.gp import gp_Pnt, gp_Vec

from ..sketchgeo import NAMED_PLANES, Plane
from ..tessellate import edge_info, face_info
from . import assembly, naming
from .state import FeatureError

REF_TOL_REL = 0.05      # fraction of the body's bbox diagonal
REF_TOL_ABS = 1.0       # mm, floor for items with a full signature
REF_TOL_LEGACY = 2.0    # mm, floor for legacy {p, n} / {m, t} items
ON_TOL = 1e-3           # mm: "lies on the face / edge"
NORMAL_COS = 0.999      # planar faces: same normal
AXIS_COS = 0.999        # cylinders: parallel axis


class ReferenceLost(FeatureError):
    """A face / edge / profile reference matched nothing (or several things equally well).
    `lost` = {selection key: [item indices]}; rebuild() copies it into the feature status."""

    def __init__(self, msg, lost=None):
        super().__init__(msg)
        self.lost = lost or {}


def _report_lost(state, key, idxs):
    """Record lost item indices on the state (rebuild() moves them into the feature status)."""
    lost = getattr(state, "lost", None)
    if lost is None:
        lost = {}
        state.lost = lost
    lst = lost.setdefault(key, [])
    lst.extend(i for i in idxs if i not in lst)


def _report_refound(state, key, i):
    """Stage 3: item i of `key` was found by its face name although its geometry moved beyond the F2
    tolerance (rebuild() copies this into the feature status as `refound`)."""
    ref = getattr(state, "refound", None)
    if ref is None:
        ref = {}
        state.refound = ref
    lst = ref.setdefault(key, [])
    if i not in lst:
        lst.append(i)


_WHY = {"ambiguous": " ambiguous", "removed": " removed"}


def _lost_msg(kind, lost, reasons, total):
    if total <= 1:
        why = reasons[0] if reasons else ""
        detail = {"ambiguous": "ambiguous", "removed": "the face it was on was removed by an earlier feature"
                  if kind == "Face" else "removed by an earlier feature"}.get(why, "")
    else:
        parts = [f"{i + 1}" + _WHY.get(why, "") for i, why in zip(lost, reasons)]
        detail = ("item " if len(parts) == 1 else "items ") + ", ".join(parts) + f" of {total}"
    return f"{kind} reference lost – reselect" + (f" ({detail})" if detail else "")


def _edge_mid(edge):
    c = BRepAdaptor_Curve(edge.wrapped)
    p = c.Value((c.FirstParameter() + c.LastParameter()) / 2)
    return np.array([p.X(), p.Y(), p.Z()])


def _candidate_bodies(state, spec):
    if isinstance(spec, dict) and spec.get("body"):
        return [state.body(spec["body"])]
    return state.bodies


def _item_bodies(bodies, it):
    """An item's own `body` narrows the search when that body still exists."""
    bid = it.get("body") if isinstance(it, dict) else None
    if bid:
        own = [b for b in bodies if b["id"] == bid]
        if own:
            return own
    return bodies


def _vec(v):
    if v is None:
        return None
    try:
        a = np.asarray(v, float).reshape(-1)
    except (TypeError, ValueError):
        return None
    if a.shape != (3,) or not np.all(np.isfinite(a)):
        return None
    return a


def _unit(v):
    a = _vec(v)
    if a is None:
        return None
    ln = np.linalg.norm(a)
    return a / ln if ln > 0.5 else None  # zero / garbage vectors mean "not recorded"


def _point_dist(p, shape):
    """Exact distance from point p to a TopoDS shape (face / edge)."""
    v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
    d = BRepExtrema_DistShapeShape(v, shape)
    return d.Value() if d.IsDone() else 1e18


def _bbox(shape):
    box = Bnd_Box()
    BRepBndLib.Add_s(shape, box)
    return box


def _bbox_dist(p, box):
    """Distance from p to an axis-aligned box (0 inside): a lower bound of the distance to the shape."""
    if box.IsVoid():
        return 1e18
    x0, y0, z0, x1, y1, z1 = box.Get()
    lo, hi = np.array([x0, y0, z0]), np.array([x1, y1, z1])
    return float(np.linalg.norm(np.maximum(0, np.maximum(lo - p, p - hi))))


def _tol(diag, legacy):
    return max(REF_TOL_LEGACY if legacy else REF_TOL_ABS, REF_TOL_REL * diag)


def _face_desc_raw(f):
    return face_info(f.wrapped), _bbox(f.wrapped)


_FACE_DESC = None


def _face_desc(f):
    """(face_info, box) of a face, memoised per OCCT face: a part that only gained a few faces in the last feature is
    not described again face by face on every reference lookup (read-only results)."""
    global _FACE_DESC
    if _FACE_DESC is None:
        from .ops import _ShapeMemo
        _FACE_DESC = _ShapeMemo(_face_desc_raw, size=20000)
    return _FACE_DESC(f)


class _BodyIndex:
    """Per-resolve cache of a body's faces / edges with their descriptors (edge ones computed lazily)."""

    def __init__(self, b):
        self.b = b
        self._diag = None
        self._faces = None
        self._edges = None
        self._e2f = None
        self._etags = None
        self.tags = naming.body_tags(b)

    @property
    def diag(self):
        """Diagonal of the body's optimal box (memoised per shape), measured on first use: a named face found
        well inside the tolerance floor never needs it."""
        if self._diag is None:
            try:
                from .ops import _bbox   # memoised per shape
                self._diag = _bbox(self.b["shape"]).DiagonalLength
            except Exception:  # noqa: BLE001
                self._diag = 100.0
        return self._diag

    def faces(self):
        if self._faces is None:
            self._faces = []
            tags = self.tags
            for k, f in enumerate(self.b["shape"].Faces()):
                fi, box = _face_desc(f)
                tg = tags[k] if tags is not None and k < len(tags) else ()
                self._faces.append({"b": self.b, "f": f, "fi": fi, "c": np.array(fi["p"]), "box": box,
                                    "tags": tg, "fams": {naming.family(t) for t in tg}})
        return self._faces

    def edges(self):
        if self._edges is None:
            self._edges = [{"b": self.b, "e": e, "box": _bbox(e.wrapped), "info": None} for e in self.b["shape"].Edges()]
        return self._edges

    def edge_info(self, ent):
        if ent["info"] is None:
            if self._e2f is None:
                self._e2f = TopTools_IndexedDataMapOfShapeListOfShape()
                TopExp.MapShapesAndAncestors_s(self.b["shape"].wrapped, TopAbs_EDGE, TopAbs_FACE, self._e2f)
            faces = []
            idx = self._e2f.FindIndex(ent["e"].wrapped)
            if idx:
                for f in self._e2f.FindFromIndex(idx):
                    if not any(f.IsSame(u) for u in faces):
                        faces.append(f)
            ent["info"] = edge_info(ent["e"].wrapped, faces)
        return ent["info"]

    def edge_tags(self):
        """[(edge entry, [tag families of adjacent face A, of face B])] (Stage 3 edge names)."""
        if self._etags is None:
            self._etags = []
            if self.tags is None:
                return self._etags
            faces = self.faces()
            efi = naming.edge_face_index(self.b["shape"])
            for ent in self.edges():
                ids = efi.get(hash(ent["e"].wrapped), ())
                if len(ids) == 2 and max(ids) < len(faces):
                    self._etags.append((ent, [faces[ids[0]]["fams"], faces[ids[1]]["fams"]]))
        return self._etags


def _index(cache, b):
    ix = cache.get(b["id"])
    if ix is None:
        ix = cache[b["id"]] = _BodyIndex(b)
    return ix


def _choose(scored):
    """scored: [(primary, secondary, candidate)], all within tolerance. Returns (candidate, None) or
    (None, "lost" | "ambiguous"). A runner-up about as close as the best one (primary within 25 %
    and secondary within 10 %) makes the reference ambiguous."""
    if not scored:
        return None, "lost"
    scored.sort(key=lambda s: (s[0], s[1]))
    p0, s0, best = scored[0]
    for p1, s1, _c in scored[1:]:
        if p1 - p0 > max(ON_TOL, 0.25 * p0):
            break
        if s1 - s0 <= max(ON_TOL, 0.1 * s0):
            return None, "ambiguous"
    return best, None


def _tag_dead(tags):
    """The faces these tags named were removed: their creating feature ran earlier in this rebuild (so its
    faces were named), yet no face carries the names any more. Outside a rebuild: unknown (False)."""
    earlier = naming.earlier_features()
    if earlier is None:
        return False
    return any(naming.root(t) in earlier for t in tags if t)


def _geo_score(it, ent, tol):
    """(primary, secondary) distance of a face entry from the item's recorded geometry, and whether the F2
    signature rules would have accepted it. `tol` may be a callable (asked only when the distance is above the
    smallest tolerance floor, which every tolerance exceeds)."""
    p, q = _vec(it.get("p")), _vec(it.get("q"))
    fi = ent["fi"]
    cd = float(np.linalg.norm(ent["c"] - p)) if p is not None else 0.0
    pt = q if q is not None else p
    prim = _point_dist(pt, ent["f"].wrapped) if pt is not None else 0.0
    if callable(tol):
        ok = prim <= min(REF_TOL_ABS, REF_TOL_LEGACY) or prim <= tol()
    else:
        ok = prim <= tol
    n, t = _unit(it.get("n")), it.get("t")
    if t and fi["t"] != t:
        ok = False
    if ok and fi["t"] == "plane" and n is not None:
        fn = _unit(fi.get("n"))
        ok = fn is not None and float(n @ fn) >= NORMAL_COS
    return prim, cd, ok


def _match_face_tag(it, bodies, cache):
    """Stage 3: the face named it["tag"]. Returns (entry, None, refound) | (None, reason, False) |
    (None, None, False) when the tag says nothing (fall back to the geometric signature)."""
    tag = it.get("tag")
    fam = naming.family(tag)
    legacy = _vec(it.get("q")) is None
    own = _item_bodies(bodies, it)
    for group in ((own, bodies) if own is not bodies else (bodies,)):
        exact, fams = [], []
        for b in group:
            ix = _index(cache, b)
            if ix.tags is None:
                continue
            for ent in ix.faces():
                if tag in ent["tags"]:
                    exact.append((ix, ent))
                elif fam in ent["fams"]:
                    fams.append((ix, ent))
        cands = exact or fams
        if not cands:
            continue
        if len(cands) == 1:
            ix, ent = cands[0]
            _p, _c, ok = _geo_score(it, ent, lambda: _tol(ix.diag, legacy))
            return ent, None, not ok
        scored = []
        for ix, ent in cands:
            prim, cd, ok = _geo_score(it, ent, lambda ix=ix: _tol(ix.diag, legacy))
            scored.append((prim, cd, (ent, ok)))
        best, why = _choose(scored)
        if best is None:
            return None, why, False
        return best[0], None, not best[1]
    return None, None, False


def _match_face_item(it, bodies, cache, info=None):
    ent, why = _match_face_item_raw(it, bodies, cache, info)
    if ent is not None:
        assembly.note_body(ent.get("b"))   # Stage 5.0: the component this reference uses
    return ent, why


def _match_face_item_raw(it, bodies, cache, info=None):
    """Best face for a face item {tag?, p, q, n, t, a, r, axis}: (entry, None) or (None, reason).
    A Stage 3 `tag` decides first (the signature only chooses among the faces of the tag's family); a tag
    whose faces were removed makes the reference lost, unless the geometric match is a face of the same
    feature. `info` (dict) gets "refound": True when the tag found a face the signature alone would not."""
    if not isinstance(it, dict):
        return None, "lost"
    if it.get("tag"):
        ent, why, refound = _match_face_tag(it, bodies, cache)
        if ent is not None:
            if info is not None and refound:
                info["refound"] = True
            return ent, None
        if why is not None:
            return None, why
        ent, why = _match_face_geo(it, bodies, cache)
        if ent is not None and _tag_dead([it["tag"]]):
            roots = {naming.root(t) for t in ent.get("tags") or ()}
            if naming.root(it["tag"]) not in roots:
                return None, "removed"
        return ent, why
    return _match_face_geo(it, bodies, cache)


def _match_face_geo(it, bodies, cache):
    """F2 geometric signature matching of a face item."""
    p, q = _vec(it.get("p")), _vec(it.get("q"))
    if p is None and q is None:
        return None, "lost"
    n, t = _unit(it.get("n")), it.get("t")
    axis = _unit(it.get("axis"))
    legacy = q is None
    scored = []
    for b in _item_bodies(bodies, it):
        ix = _index(cache, b)
        tol = _tol(ix.diag, legacy)
        for ent in ix.faces():
            fi = ent["fi"]
            if t and fi["t"] != t:
                continue
            if fi["t"] == "plane" and n is not None and t in (None, "plane"):
                fn = _unit(fi.get("n"))
                if fn is None or float(n @ fn) < NORMAL_COS:
                    continue
            if t == "cylinder" and axis is not None and _unit(fi.get("axis")) is not None:
                if abs(float(axis @ _unit(fi["axis"]))) < AXIS_COS:
                    continue
            cd = float(np.linalg.norm(ent["c"] - p)) if p is not None else 0.0
            if q is not None:
                if _bbox_dist(q, ent["box"]) > tol:
                    continue
                prim = _point_dist(q, ent["f"].wrapped)
            else:
                prim = cd
                if _bbox_dist(p, ent["box"]) <= min(tol, prim):
                    prim = min(prim, _point_dist(p, ent["f"].wrapped))
            if prim > tol:
                continue
            sec = cd
            if it.get("a") and fi.get("a"):
                a0, a1 = float(it["a"]), float(fi["a"])
                sec += 0.1 * tol * abs(a0 - a1) / max(a0, a1, 1e-9)
            if it.get("r") is not None and fi.get("r") is not None:
                sec += abs(float(it["r"]) - fi["r"])
            scored.append((prim, sec, ent))
    return _choose(scored)


def _normals_sim(it, info):
    """Similarity (-1..1) of the recorded adjacent-face normals with a candidate edge's ones."""
    a = [x for x in (_unit(it.get("f1")), _unit(it.get("f2"))) if x is not None]
    b = [x for x in (_unit(info.get("f1")), _unit(info.get("f2"))) if x is not None]
    if not a or not b:
        return None
    if len(a) == 2 and len(b) == 2:
        return max(float(a[0] @ b[0] + a[1] @ b[1]), float(a[0] @ b[1] + a[1] @ b[0])) / 2
    return max(float(x @ y) for x in a for y in b)


def _match_edge_tags(it, bodies, cache):
    """Stage 3: the edge between the faces named it["ft"] = [tagA, tagB]. Returns (entry, None, refound) |
    (None, reason, False) | (None, None, False) when the names say nothing."""
    ft = [t for t in (it.get("ft") or []) if isinstance(t, str) and t]
    if len(ft) != 2:
        return None, None, False
    fa, fb = naming.family(ft[0]), naming.family(ft[1])
    m = _vec(it.get("m"))
    d0 = _unit(it.get("dir"))
    own = _item_bodies(bodies, it)
    seen_a = seen_b = False
    for group in ((own, bodies) if own is not bodies else (bodies,)):
        scored = []
        for b in group:
            ix = _index(cache, b)
            if ix.tags is None:
                continue
            for ent in ix.faces():
                seen_a = seen_a or fa in ent["fams"]
                seen_b = seen_b or fb in ent["fams"]
            tol = _tol(ix.diag, False)
            for ent, (sa, sb) in ix.edge_tags():
                if not ((fa in sa and fb in sb) or (fa in sb and fb in sa)):
                    continue
                prim = _point_dist(m, ent["e"].wrapped) if m is not None else 0.0
                info = ix.edge_info(ent)
                pen = 0.0
                if d0 is not None and info.get("dir") is not None:
                    pen = 2 * tol * (1 - abs(float(d0 @ _unit(info["dir"]))))
                ok = prim + pen <= tol and (not it.get("t") or info["t"] == it.get("t"))
                sec = float(np.linalg.norm(np.array(info["m"]) - m)) if m is not None else 0.0
                scored.append((prim + pen, sec, (ent, ok)))
        if not scored:
            continue
        if len(scored) == 1:
            return scored[0][2][0], None, not scored[0][2][1]
        best, why = _choose(scored)
        if best is None:
            return None, why, False
        return best[0], None, not best[1]
    if seen_a and seen_b:
        return None, "removed", False     # both faces are there but no longer share an edge
    return None, None, False


def _match_edge_item(it, bodies, cache, info=None):
    ent, why = _match_edge_item_raw(it, bodies, cache, info)
    if ent is not None:
        assembly.note_body(ent.get("b"))
    return ent, why


def _match_edge_item_raw(it, bodies, cache, info=None):
    """Best edge for an edge item {ft?, m, t, len, dir, r, f1, f2, convex}: (entry, None) or (None, reason).
    Stage 3: `ft` (the names of the two adjacent faces) decides first; see _match_face_item."""
    if not isinstance(it, dict):
        return None, "lost"
    if it.get("ft"):
        ent, why, refound = _match_edge_tags(it, bodies, cache)
        if ent is not None:
            if info is not None and refound:
                info["refound"] = True
            return ent, None
        if why is not None:
            return None, why
        ent, why = _match_edge_geo(it, bodies, cache)
        ft = [t for t in it.get("ft") or [] if isinstance(t, str) and t]
        if ent is not None and _tag_dead(ft):
            ix = _index(cache, ent["b"])
            fams = set()
            for e2, (sa, sb) in ix.edge_tags():
                if e2 is ent:
                    fams = sa | sb
                    break
            if not ({naming.family(t) for t in ft} & fams) and \
                    not ({naming.root(t) for t in ft} & {naming.root(t) for t in fams}):
                return None, "removed"
        return ent, why
    return _match_edge_geo(it, bodies, cache)


def _match_edge_geo(it, bodies, cache):
    """F2 geometric signature matching of an edge item."""
    if not isinstance(it, dict):
        return None, "lost"
    m = _vec(it.get("m"))
    if m is None:
        return None, "lost"
    t = it.get("t")
    d0 = _unit(it.get("dir"))
    cv = it.get("convex")
    legacy = not any(k in it for k in ("len", "dir", "f1", "f2", "convex"))
    scored = []
    for b in _item_bodies(bodies, it):
        ix = _index(cache, b)
        tol = _tol(ix.diag, legacy)
        for ent in ix.edges():
            if _bbox_dist(m, ent["box"]) > tol:
                continue
            info = ix.edge_info(ent)
            if t and info["t"] != t:
                continue
            if isinstance(cv, bool) and isinstance(info.get("convex"), bool) and cv != info["convex"]:
                continue
            prim = _point_dist(m, ent["e"].wrapped)
            if prim > tol:
                continue
            if d0 is not None and info.get("dir") is not None:
                prim += 2 * tol * (1 - abs(float(d0 @ _unit(info["dir"]))))
            if info["t"] == "line":
                sim = _normals_sim(it, info)
                if sim is not None:
                    prim += tol * (1 - sim)
            if prim > tol:
                continue
            sec = float(np.linalg.norm(np.array(info["m"]) - m))
            if it.get("r") is not None and info.get("r") is not None:
                sec += abs(float(it["r"]) - info["r"])
            if it.get("len") is not None:
                sec += 0.1 * abs(float(it["len"]) - info["len"])
            scored.append((prim, sec, ent))
    return _choose(scored)


def resolve_edges(state, spec, key="edges"):
    """Return {body_id: [cq.Edge]} for an edge selection spec.

    spec: {"items": [{"m": [x,y,z], "t": "line", ...}], "selector": ">Z", "body": id}
          or a plain list of items, or "all". Items that match nothing become a warning (their indices
    go to the feature status `lost[key]`); if nothing is left the feature fails.
    """
    if spec == "all":
        return {b["id"]: b["shape"].Edges() for b in state.bodies}
    if isinstance(spec, list):
        spec = {"items": spec}
    if not isinstance(spec, dict):
        raise FeatureError("Bad edge selection")
    out: dict = {}
    bodies = _candidate_bodies(state, spec)
    if spec.get("selector"):
        for b in bodies:
            sel = cq.Workplane().add(b["shape"]).edges(spec["selector"]).vals()
            if sel:
                out.setdefault(b["id"], []).extend(sel)
    items = spec.get("items") or []
    lost, reasons, cache = [], [], {}
    for i, it in enumerate(items):
        inf = {}
        ent, why = _match_edge_item(it, bodies, cache, inf)
        if inf.get("refound"):
            _report_refound(state, key, i)
        if ent is None:
            lost.append(i)
            reasons.append(why)
            continue
        lst = out.setdefault(ent["b"]["id"], [])
        if not any(ent["e"].isSame(x) for x in lst):
            lst.append(ent["e"])
    if lost:
        msg = _lost_msg("Edge", lost, reasons, len(items))
        if not out:
            raise ReferenceLost(msg, {key: lost})
        _report_lost(state, key, lost)
        state.warnings.append(msg)
    if not out:
        raise FeatureError("No edges selected" if not (items or spec.get("selector")) else "No edges matched the selection")
    return out


def resolve_faces(state, spec, key="faces"):
    """Return {body_id: [cq.Face]} for a face selection spec ({"items": [{"p", "q", "n", ...}], "selector": ..}).
    Any item that matches no face (or several equally well) fails the feature: "Face reference lost"."""
    if isinstance(spec, list):
        spec = {"items": spec}
    if not isinstance(spec, dict):
        raise FeatureError("Bad face selection")
    out: dict = {}
    bodies = _candidate_bodies(state, spec)
    if spec.get("selector"):
        for b in bodies:
            sel = cq.Workplane().add(b["shape"]).faces(spec["selector"]).vals()
            if sel:
                out.setdefault(b["id"], []).extend(sel)
    items = spec.get("items") or []
    lost, reasons, cache = [], [], {}
    for i, it in enumerate(items):
        inf = {}
        ent, why = _match_face_item(it, bodies, cache, inf)
        if inf.get("refound"):
            _report_refound(state, key, i)
        if ent is None:
            lost.append(i)
            reasons.append(why)
            continue
        lst = out.setdefault(ent["b"]["id"], [])
        if not any(ent["f"].isSame(x) for x in lst):
            lst.append(ent["f"])
    if lost:
        raise ReferenceLost(_lost_msg("Face", lost, reasons, len(items)), {key: lost})
    if not out:
        raise FeatureError("No faces selected" if not (items or spec.get("selector")) else "No faces matched the selection")
    return out


def resolve_plane(state, ctx, spec) -> Plane:
    """Plane spec: "XY" | {"ref": "XY", "offset": e} | {"ref": "plane", "id": fid}
    | {"ref": "face", "point": [..], "normal": [..], "body": id?} (re-attached on rebuild)
    | {"origin": [..], "xDir": [..], "normal": [..]}"""
    if spec is None:
        spec = "XY"
    if isinstance(spec, str):
        spec = {"ref": spec}
    ref = spec.get("ref")
    offset = ctx.ev(spec.get("offset"), 0) if spec.get("offset") not in (None, "") else 0.0
    if ref in NAMED_PLANES:
        pl = Plane.from_dict(NAMED_PLANES[ref])
    elif ref == "plane":
        if spec.get("id") not in state.planes:
            raise FeatureError(f"Construction plane '{spec.get('id')}' not found")
        pl = state.planes[spec["id"]]
    elif ref == "face":
        pl = _reattach_face_plane(state, spec)
    elif ref == "joint_origin":
        pl = _joint_origin_plane(state, spec)
    elif "origin" in spec and "normal" in spec:
        pl = Plane(spec["origin"], spec.get("xDir", [1, 0, 0]), spec["normal"])
    else:
        raise FeatureError(f"Bad plane reference {spec}")
    if spec.get("flip"):
        pl = Plane(pl.origin, pl.xDir, -pl.normal)
    if offset:
        pl = pl.offset(offset)
    return pl


def _joint_origin_plane(state, spec) -> Plane:
    """Stage 5E: {"ref": "joint_origin", "id": fid, "normal": "x" | "y" | "z"} = the plane through a `joint_origin`
    feature's frame, normal to that frame axis (sketch x / y = the next two axes in turn: x -> (Y, Z), y -> (Z, X),
    z -> (X, Y)). Used by library presets: a sketch square to an edge that follows the edge by its names."""
    jo = (getattr(state, "joint_origins", None) or {}).get(spec.get("id"))
    if jo is None:
        raise FeatureError(f"Joint origin '{spec.get('id')}' not found")
    M = np.asarray(jo["frame"], float).reshape(4, 4)
    k = {"x": 0, "y": 1, "z": 2}.get(str(spec.get("normal") or "z").lower(), 2)
    return Plane(M[:3, 3], M[:3, (k + 1) % 3], M[:3, k])


def _default_xdir(n):
    """Sketch X direction for a face: world X on horizontal faces; on other faces chosen so
    that the sketch Y axis points as close to world +Z as possible."""
    n = np.asarray(n, float)
    if abs(n[2]) > 0.9:
        x = np.array([1.0, 0, 0]) - n[0] * n
        return x / np.linalg.norm(x)
    x = np.cross([0, 0, 1.0], n)
    return x / np.linalg.norm(x)


# Stage 3D: a sketch / hole on a tagged face follows the face when the part is moved or rotated.
FOLLOW_PER_TOL = 1e-4    # mm (+ 1e-7 relative): same perimeter = the face kept its size (moved rigidly)
FOLLOW_AREA_REL = 0.02   # the picked area `a` comes from the display mesh: only a coarse cross-check
FOLLOW_EPS = 1e-5        # below this (mm / rotation matrix entries) nothing moved: the stored values are rounded


class FaceMotion:
    """Rigid motion x -> R (x - a0) + a1 of a tagged face since it was picked. a0 / a1 = the midpoint of the
    recorded boundary edge `xe` then and now (exact, unlike the display-mesh centroid); R = the smallest rotation
    taking the recorded normal to the current one, turned about the new normal so the edge lines up again."""

    def __init__(self, a0, a1, R):
        self.a0, self.a1, self.R = np.asarray(a0, float), np.asarray(a1, float), R

    def point(self, p):
        return self.R @ (np.asarray(p, float) - self.a0) + self.a1

    def vec(self, v):
        return self.R @ np.asarray(v, float)


def _axis_rot(k, ang):
    """Rotation matrix by `ang` (rad) about unit axis k (Rodrigues)."""
    k = np.asarray(k, float)
    k = k / np.linalg.norm(k)
    K = np.array([[0, -k[2], k[1]], [k[2], 0, -k[0]], [-k[1], k[0], 0]])
    return np.eye(3) + math.sin(ang) * K + (1 - math.cos(ang)) * (K @ K)


def _rot_between(a, b):
    """Smallest rotation matrix taking unit vector a to unit vector b (180 deg: about an axis normal to a)."""
    a, b = _unit(a), _unit(b)
    v = np.cross(a, b)
    s, c = float(np.linalg.norm(v)), float(a @ b)
    if s < 1e-12:
        if c > 0:
            return np.eye(3)
        k = np.cross(a, [1.0, 0, 0] if abs(a[0]) < 0.9 else [0, 1.0, 0])
        return _axis_rot(k, math.pi)
    return _axis_rot(v, math.atan2(s, c))


def _flat(v, n):
    v = v - float(v @ n) * n
    ln = float(np.linalg.norm(v))
    return v / ln if ln > 1e-9 else None


def _boundary_edges(face):
    """Unique, non-degenerate edges of a TopoDS_Face (seams skipped): [(TopoDS_Edge, length)]."""
    from OCP.BRep import BRep_Tool
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopoDS import TopoDS
    out, count = [], {}
    exp = TopExp_Explorer(face, TopAbs_EDGE)
    while exp.More():
        e = TopoDS.Edge_s(exp.Current())
        exp.Next()
        if BRep_Tool.Degenerated_s(e):
            continue
        same = [x for x in out if x[0].IsSame(e)]
        if same:
            count[id(same[0])] = 2
            continue
        g = GProp_GProps()
        BRepGProp.LinearProperties_s(e, g)
        out.append((e, g.Mass()))
    return [x for x in out if count.get(id(x)) != 2 or not BRep_Tool.IsClosed_s(x[0], face)]


def face_motion(spec, fi, face, body):
    """FaceMotion of the face a plane spec resolved to (`fi` its face_info, `face` / `body` the TopoDS_Face and
    its body), or None (nothing moved, the face changed size, or the spec is not a 3D spec).

    A 3D spec is a tagged face spec that also records, when picked: `per` = the face's perimeter (sum of its
    edge lengths), `xe` = {ft: [face tag, neighbour tag], m: midpoint, len, d?: direction} of one boundary edge
    and optionally `a` = the face area. Same perimeter (and area) now = the face was moved / rotated rigidly
    (the part was moved, or the face slid with a resized neighbour): whatever sits on it moves along. A face
    that changed size keeps the older behaviour: the plane follows the face, in-plane positions stay at their
    model coordinates (where a face sketch's origin is the projected model origin)."""
    if not isinstance(spec, dict) or not spec.get("tag") or face is None or body is None or not fi:
        return None
    xe = spec.get("xe")
    if not isinstance(xe, dict) or spec.get("per") in (None, ""):
        return None
    try:
        per0 = float(spec["per"])
    except (TypeError, ValueError):
        return None
    m0, n0, n1 = _vec(xe.get("m")), _unit(spec.get("normal")), _unit(fi.get("n"))
    ft = [t for t in (xe.get("ft") or []) if isinstance(t, str) and t]
    if m0 is None or n0 is None or n1 is None or len(ft) != 2:
        return None
    w = getattr(face, "wrapped", face)
    edges = _boundary_edges(w)
    per1 = sum(L for _e, L in edges)
    if abs(per1 - per0) > FOLLOW_PER_TOL + 1e-7 * per0:
        return None
    if spec.get("a") not in (None, "") and fi.get("a"):
        a0, a1 = float(spec["a"]), float(fi["a"])
        if abs(a1 - a0) > FOLLOW_AREA_REL * max(a0, a1):
            return None
    nb = {naming.family(t) for t in ft} - {naming.family(spec["tag"])}
    tags = naming.body_tags(body)
    if len(nb) != 1 or tags is None:
        return None
    faces = naming.faces_of(body["shape"])
    efi = naming.edge_face_index(body["shape"])
    len0 = float(xe["len"]) if xe.get("len") not in (None, "") else None
    R0 = _rot_between(n0, n1)
    c0, c1 = _vec(spec.get("point")), _vec(fi.get("p"))
    best = None
    for e, L in edges:
        ids = efi.get(hash(e), ())
        if not any(k < len(faces) and k < len(tags) and not faces[k].IsSame(w)
                   and nb & {naming.family(t) for t in tags[k]} for k in ids):
            continue
        c = BRepAdaptor_Curve(e)
        pm, tg = gp_Pnt(), gp_Vec()
        c.D1((c.FirstParameter() + c.LastParameter()) / 2, pm, tg)
        m1 = np.array([pm.X(), pm.Y(), pm.Z()])
        t1 = _flat(np.array([tg.X(), tg.Y(), tg.Z()]), n1)
        key = (abs(L - len0) if len0 is not None else 0.0, float(np.linalg.norm(m1 - m0)))
        if best is None or key < best[0]:
            best = (key, m1, t1)
    if best is None:
        return None
    _k, m1, t1 = best
    # turn about the new normal: the recorded edge direction (sign fixed by the centroid side), else the
    # direction from the centroid to the edge midpoint
    r0 = _flat(R0 @ (m0 - c0), n1) if c0 is not None else None
    r1 = _flat(m1 - c1, n1) if c1 is not None else None
    d0 = _unit(xe.get("d"))
    ang = 0.0
    if d0 is not None and t1 is not None:
        u = _flat(R0 @ d0, n1)
        if u is not None:
            ang = math.atan2(float(n1 @ np.cross(u, t1)), float(u @ t1))
            if r0 is not None and r1 is not None:
                alt = ang + math.pi
                if float(_axis_rot(n1, alt) @ r0 @ r1) > float(_axis_rot(n1, ang) @ r0 @ r1):
                    ang = alt
    elif r0 is not None and r1 is not None:
        ang = math.atan2(float(n1 @ np.cross(r0, r1)), float(r0 @ r1))
    R = _axis_rot(n1, ang) @ R0
    if float(np.linalg.norm(m1 - m0)) < FOLLOW_EPS and float(np.abs(R - np.eye(3)).max()) < FOLLOW_EPS:
        return None
    return FaceMotion(m0, m1, R)


def _reattach_face_plane(state, spec, key="plane"):
    """Find the planar face a {"ref": "face", "point", "normal", "q"?, "body"?} plane spec refers to (same
    normal, nearest to q / point, within the reference tolerance). There is no silent fallback to the
    stored plane: a face that cannot be found fails the feature with "Face reference lost".
    Stage 3D: a tagged spec that records the picked face's perimeter / boundary edge (`per`, `xe`) follows a
    face that was moved / rotated (face_motion): the plane it described then is carried along, origin and xDir."""
    n = _unit(spec.get("normal"))
    p = _vec(spec.get("point"))
    if n is None or (p is None and _vec(spec.get("q")) is None):
        raise FeatureError("Bad face plane reference (needs point and normal)")
    item = {"p": spec.get("point"), "q": spec.get("q"), "n": n, "t": "plane", "body": spec.get("body")}
    if spec.get("tag"):
        item["tag"] = spec["tag"]
    inf = {}
    ent, why = _match_face_item(item, state.bodies, {}, inf)
    if inf.get("refound"):
        _report_refound(state, key, 0)
    if ent is not None and ent["fi"]["t"] != "plane":
        ent, why = None, "lost"
    if ent is None:
        # a tangent plane on a curved face (e.g. a radial hole on a cylinder): follow the face
        tp = _tangent_plane(state, item, n) if why == "lost" else None
        if tp is not None:
            o, tn = tp
            xdir = spec.get("xDir")
            return Plane((o @ tn) * tn, xdir if xdir is not None else _default_xdir(tn), tn)
        raise ReferenceLost(_lost_msg("Face", [0], [why], 1), {key: [0]})
    fi = ent["fi"]
    fp = np.array(fi["p"])
    fn = np.array(fi["n"])
    xdir = spec.get("xDir")
    mot = face_motion(spec, fi, ent["f"], ent["b"])
    if mot is not None:
        n0 = _unit(spec["normal"])
        o0 = float(_vec(spec["point"]) @ n0) * n0
        x0 = np.asarray(xdir, float) if xdir is not None else _default_xdir(n0)
        o1 = mot.point(o0)
        return Plane(o1 + float((fp - o1) @ fn) * fn, mot.vec(x0), fn)
    d0 = fp @ fn  # plane: x·n = d0
    origin = d0 * fn  # projection of world origin onto plane
    return Plane(origin, xdir if xdir is not None else _default_xdir(fn), fn)


def _tangent_plane(state, item, n):
    """(point, normal) of the tangent plane at the point of a curved face nearest to the item's q / p,
    when that face is within tolerance and its normal there matches n (cos > 0.99); else None."""
    from OCP.BRepGProp import BRepGProp_Face
    from OCP.BRep import BRep_Tool
    from OCP.ShapeAnalysis import ShapeAnalysis_Surface
    from OCP.gp import gp_Vec
    pt = _vec(item.get("q"))
    legacy = pt is None
    if pt is None:
        pt = _vec(item.get("p"))
    best = None
    cache = {}
    for b in _item_bodies(state.bodies, item):
        ix = _index(cache, b)
        tol = _tol(ix.diag, legacy)
        for ent in ix.faces():
            if ent["fi"]["t"] == "plane" or _bbox_dist(pt, ent["box"]) > tol:
                continue
            d = _point_dist(pt, ent["f"].wrapped)
            if d > tol or (best is not None and d >= best[0]):
                continue
            face = ent["f"].wrapped
            try:
                sas = ShapeAnalysis_Surface(BRep_Tool.Surface_s(face))
                uv = sas.ValueOfUV(gp_Pnt(*map(float, pt)), 1e-6)
                p3, v = gp_Pnt(), gp_Vec()
                BRepGProp_Face(face).Normal(uv.X(), uv.Y(), p3, v)
            except Exception:  # noqa: BLE001
                continue
            if v.Magnitude() < 1e-12:
                continue
            fn = np.array([v.X(), v.Y(), v.Z()]) / v.Magnitude()
            if float(fn @ n) > 0.99:
                best = (d, np.array([p3.X(), p3.Y(), p3.Z()]), fn)
    return None if best is None else (best[1], best[2])


def _sketch_plane_from_feature(state, ctx, f):
    return resolve_plane(state, ctx, f.get("plane", "XY"))


def _axis_from_spec(state, ctx, spec, sketch_id=None):
    """Returns (origin cq.Vector, direction cq.Vector)."""
    if spec is None or spec == "":
        raise FeatureError("Select an axis")
    if isinstance(spec, str):
        up = spec.upper()
        if up in ("X", "Y", "Z"):
            if sketch_id and up in ("X", "Y"):
                pl = state.sketches[sketch_id]["plane"]
                d = pl.xDir if up == "X" else pl.yDir
                return cq.Vector(*pl.origin), cq.Vector(*d)
            return cq.Vector(0, 0, 0), ctx.vec(up)
        if spec in state.axes:
            return state.axes[spec]
        raise FeatureError(f"Unknown axis '{spec}'")
    if isinstance(spec, dict):
        # axis v2 field (dialogs/fields/axis2.js): explicit world vs sketch axes
        if "world" in spec:
            up = str(spec["world"]).upper()
            if up not in ("X", "Y", "Z"):
                raise FeatureError(f"Unknown world axis '{spec['world']}'")
            return cq.Vector(0, 0, 0), ctx.vec(up)
        if "sketch_axis" in spec:
            k = str(spec["sketch_axis"]).lower()
            if k not in ("u", "v"):
                raise FeatureError(f"Unknown sketch axis '{spec['sketch_axis']}' (use u or v)")
            sid = spec.get("sketch", sketch_id)
            if not sid or sid not in state.sketches:
                raise FeatureError("A sketch axis needs a sketch - pick a world or construction axis")
            pl = state.sketches[sid]["plane"]
            return cq.Vector(*pl.origin), cq.Vector(*(pl.xDir if k == "u" else pl.yDir))
        if "entity" in spec:
            sid = spec.get("sketch", sketch_id)
            sk = state.sketches[sid]
            pts = sk["data"]["points"]
            ent = next((e for e in sk["data"]["entities"] if e["id"] == spec["entity"]), None)
            if ent is None or ent["type"] != "line":
                raise FeatureError("Axis must be a sketch line")
            a = sk["plane"].to3d(*pts[ent["p1"]])
            b = sk["plane"].to3d(*pts[ent["p2"]])
            return a, (b - a).normalized()
        if "edge" in spec:
            edges = resolve_edges(state, [spec["edge"]], "axis")
            e = next(iter(edges.values()))[0]
            a, b = e.startPoint(), e.endPoint()
            if e.geomType() == "CIRCLE":
                c = e.Center()
                fi = BRepAdaptor_Curve(e.wrapped).Circle().Axis().Direction()
                return c, cq.Vector(fi.X(), fi.Y(), fi.Z())
            return a, (b - a).normalized()
        if "face" in spec:
            return _face_axis(state, spec["face"])
        if "axis" in spec:
            if spec["axis"] not in state.axes:
                raise FeatureError(f"Construction axis '{spec['axis']}' not found")
            return state.axes[spec["axis"]]
        return ctx.vec(spec.get("origin"), (0, 0, 0)), ctx.vec(spec.get("dir"), (0, 0, 1)).normalized()
    raise FeatureError("Bad axis spec")


def _face_axis(state, item, key="axis"):
    """Axis of a cylindrical / conical face picked by a face item {p, q, n, t, r, axis}."""
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cylinder, GeomAbs_Cone
    for _bid, faces in resolve_faces(state, {"items": [item]}, key).items():
        s = BRepAdaptor_Surface(faces[0].wrapped)
        if s.GetType() == GeomAbs_Cylinder:
            ax = s.Cylinder().Axis()
        elif s.GetType() == GeomAbs_Cone:
            ax = s.Cone().Axis()
        else:
            raise FeatureError("Pick a cylindrical or conical face for the axis")
        p, d = ax.Location(), ax.Direction()
        return cq.Vector(p.X(), p.Y(), p.Z()), cq.Vector(d.X(), d.Y(), d.Z())
    raise FeatureError("Axis face not found")
