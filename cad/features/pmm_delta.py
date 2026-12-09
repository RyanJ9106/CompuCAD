"""Delta tools for Pattern / Mirror (roadmap Stage 3 / 3B).

Pattern / Mirror take Features, Faces or Bodies. Features that build a tool body (extrude, hole,
revolve, ...) register it in `state.tools[fid]` and are patterned by copying that tool. Features that change
a body *in place* (fillet, chamfer, shell, draft, delete face, ...) have no tool; for them `record` (called by
rebuild() after every feature) keeps the body shapes before and after the feature, and `delta_parts` turns the
difference into tool parts:
    removed = before - after   -> applied as a cut  at every instance (a convex fillet / chamfer removes a sliver)
    added   = after - before   -> applied as a join at every instance (a concave fillet adds material)
Patterns and mirrors register their own instances (`parts`), so they are patternable as before.

Faces (`patternType: 'faces'`, `faces: {items}`): the selected faces of a body are removed with OCCT
defeaturing (the neighbours extend and close the gap, like Delete Face); the difference between the body and
the healed body is the "feature" those faces form (a boss = added material, a pocket / hole = removed
material), patterned the same way.

Delta parts are named from the faces they share with the body (`naming.inherit`), so a patterned fillet's
faces carry the fillet's names (`<fillet id>/blend(...)@<pattern>:<k>`).

`feature_of_tag(tag, features)` maps a face name to the feature that generated the face (canvas picking of
Features: an instance face of a pattern / mirror belongs to that pattern; the web UI has the same rule in
web/js/dialogs/fields/features.js).
"""
from __future__ import annotations

from collections import OrderedDict

import cadquery as cq
from OCP.BRepAlgoAPI import BRepAlgoAPI_Defeaturing

from ..core import naming
from ..core.ops import _solids, _volume
from ..core.state import FeatureError

# feature types whose body changes are not a "feature" that can be repeated elsewhere
NO_DELTA = {"sketch", "plane", "axis", "point", "move", "align", "scale", "remove", "combine", "split_body",
            "split_face", "import", "script"}
PATTERN_TYPES = {"pattern_rect", "pattern_circ", "pattern_path", "mirror"}


def _changed(before, after):
    return before is not after and not before.wrapped.IsSame(after.wrapped)


def record(prev, work, f):
    """rebuild(): remember the bodies a tool-less feature changed (before / after shapes and face names)."""
    try:
        if f.get("type") in NO_DELTA:
            return
        fid = f.get("id")
        ent = work.tools.get(fid)
        if ent and (ent.get("shape") is not None or ent.get("parts")):
            return
        pb = {b["id"]: b for b in prev.bodies}
        rows = []
        for b in work.bodies:
            if b.get("shape") is None:
                continue
            b0 = pb.get(b["id"])
            if b0 is None:
                rows.append((b["id"], None, None, b["shape"], naming.body_tags(b)))
            elif b0.get("shape") is not None and _changed(b0["shape"], b["shape"]):
                rows.append((b["id"], b0["shape"], naming.body_tags(b0), b["shape"], naming.body_tags(b)))
        if not rows:
            return
        base = dict(ent) if ent else {"shape": None, "op": None, "targets": None}
        base["delta"] = {"rows": rows}
        work.tools[fid] = base
    except Exception:  # noqa: BLE001  (recording a delta must never fail a feature)
        return


def _min_vol(*shapes):
    return max(1e-6, 1e-7 * max([_volume(s) for s in shapes if s is not None] + [0.0]))


def _diff(a, b, eps):
    """Solids of a - b bigger than eps (None when there are none)."""
    try:
        sol = [s for s in _solids(a.cut(b)) if _volume(s) > eps]
    except Exception:  # noqa: BLE001
        return None
    if not sol:
        return None
    return sol[0] if len(sol) == 1 else cq.Compound.makeCompound(sol)


def _name(part, sources, fid, ftype):
    if part is not None:
        naming.inherit(part, [(s, t) for s, t in sources if s is not None and t is not None], fid, ftype)
    return part


def body_delta(bid, before, btags, after, atags, fid, ftype=""):
    """[(shape, op, [bid])] that turn `before` into `after` (cut the removed, join the added material)."""
    eps = _min_vol(before, after)
    srcs = [(after, atags), (before, btags)]
    out = []
    rem = _diff(before, after, eps)
    if rem is not None:
        out.append((_name(rem, srcs, fid, ftype), "cut", [bid]))
    add = _diff(after, before, eps)
    if add is not None:
        out.append((_name(add, srcs, fid, ftype), "join", [bid]))
    return out


def delta_parts(state, fid, ent, ftype=""):
    """Tool parts [(shape, op, targets | None)] of a tool-less feature from its recorded delta (memoised)."""
    d = ent["delta"]
    if "parts" not in d:
        parts = []
        for bid, before, btags, after, atags in d["rows"]:
            if before is None:
                parts.append((after, "new", None))
            else:
                parts += body_delta(bid, before, btags, after, atags, fid, ftype)
        d["parts"] = parts
    have = {b["id"] for b in state.bodies}
    return [(s, op, [t for t in (tg or []) if t in have] or None) for s, op, tg in d["parts"]]


# --------------------------------------------------------------------------- faces

def _defeature(shape, faces):
    df = BRepAlgoAPI_Defeaturing()
    df.SetShape(shape.wrapped)
    for fc in faces:
        df.AddFaceToRemove(fc.wrapped)
    df.SetRunParallel(False)
    df.SetToFillHistory(False)
    try:
        df.Build()
        if not df.IsDone() or df.Shape().IsNull():
            return None
        return cq.Shape.cast(df.Shape())
    except Exception:  # noqa: BLE001
        return None


_FACES_MEMO: "OrderedDict" = OrderedDict()   # (body shape, faces) -> parts: a drag re-runs the pattern often


def faces_parts(state, sel, fid, what="pattern"):
    """Tool parts of selected faces {body id: [faces]}: the material the faces enclose against the healed body."""
    out = []
    for bid, faces in sel.items():
        b = state.body(bid)
        key = (hash(b["shape"].wrapped), tuple(hash(fc.wrapped) for fc in faces), fid, what)
        hit = _FACES_MEMO.get(key)
        if hit is not None and hit[0].wrapped.IsSame(b["shape"].wrapped) and \
                all(x.wrapped.IsSame(y.wrapped) for x, y in zip(hit[1], faces)):
            _FACES_MEMO.move_to_end(key)
            parts = hit[2]
        else:
            parts = _body_faces_parts(state, bid, faces, fid, what)
            _FACES_MEMO[key] = (b["shape"], list(faces), parts)
            while len(_FACES_MEMO) > 32:
                _FACES_MEMO.popitem(last=False)
        out += parts
    return out


def _body_faces_parts(state, bid, faces, fid, what):
    hint = (f"select every face of the feature (e.g. a boss side and its top, or a hole wall and its floor) – "
            f"the faces around them must be able to close the gap")
    b = state.body(bid)
    shape = b["shape"]
    healed = _defeature(shape, faces)
    sol = _solids(healed) if healed is not None else []
    if len(sol) != 1:
        raise FeatureError(f"The selected faces of {b['name']} cannot be separated from the body: {hint}")
    healed = sol[0]
    hf = healed.Faces()
    if any(any(fc.isSame(h) for h in hf) for fc in faces):
        raise FeatureError(f"The selected faces of {b['name']} cannot be separated from the body: {hint}")
    # every face the user did not select must survive the healing (trimmed / extended is fine): otherwise
    # the faces were only part of a feature (e.g. a boss top without its sides) and healing removed more
    scale = shape.BoundingBox().DiagonalLength
    hd = [naming.descriptor(h.wrapped) for h in hf]

    def kept(fc):
        """fc (or a trimmed / extended piece of it) is in the healed body, facing the same way (a boss side
        that became the wall of a hole faces the other way: the boss turned inside out)."""
        d = naming.descriptor(fc.wrapped)
        n0 = p = None
        for h, dh in zip(hf, hd):
            if not naming._same_desc(d, dh, scale):
                continue
            try:
                if p is None:
                    p = fc.Center()
                    n0 = fc.normalAt(p)
                if n0.dot(h.normalAt(p)) > 0:
                    return True
            except Exception:  # noqa: BLE001  (no normal there: the same surface is enough)
                return True
        return False

    gone = [fc for fc in shape.Faces() if not any(fc.isSame(s) for s in faces) and not kept(fc)]
    if gone:
        k = len(gone)
        raise FeatureError(f"The selected faces of {b['name']} are only part of a feature: separating them would "
                           f"also remove {k} face{'s' if k > 1 else ''} you did not select – {hint}")
    b0, b1 = shape.BoundingBox(), healed.BoundingBox()
    tol = max(1e-3, 1e-4 * b0.DiagonalLength)
    if (b1.xmin < b0.xmin - tol or b1.ymin < b0.ymin - tol or b1.zmin < b0.zmin - tol
            or b1.xmax > b0.xmax + tol or b1.ymax > b0.ymax + tol or b1.zmax > b0.zmax + tol):
        raise FeatureError(f"The selected faces of {b['name']} do not form a closed feature: {hint}")
    parts = body_delta(bid, healed, None, shape, naming.body_tags(b), fid, "pattern")
    if not parts:
        raise FeatureError(f"The selected faces of {b['name']} enclose no material to {what}")
    return parts


# --------------------------------------------------------------------------- provenance

def feature_of_tag(tag, features):
    """Id of the feature that generated a face named `tag` (None when unknown). A face copied by a pattern /
    mirror instance (`...@<pattern>:<k>`, or a re-run `<fid>@<pattern>:<k>/...`) belongs to that pattern."""
    if not tag:
        return None
    by_id = {g.get("id"): g for g in features or []}
    flat, depth = [], 0   # neighbour families inside (...) name other features: leave them out
    for ch in tag:
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif depth == 0:
            flat.append(ch)
    best = None
    for piece in "".join(flat).replace("/", "@").split("@")[1:]:
        if ":" in piece:
            pid = piece.split(":", 1)[0]
            if pid in by_id and by_id[pid].get("type") in PATTERN_TYPES:
                best = pid
    if best:
        return best
    r = naming.root(tag)
    return r if r in by_id else None
