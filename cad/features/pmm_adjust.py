"""Pattern compute type "Adjust" (roadmap Stage 2 / 2G): re-run a patterned feature at every instance.

Adjust re-solves each instance's extents and terminations: an extrude "to face" instance stops on
that face wherever it lands, a rib grows until it meets the body at its own position, a hole "through all"
goes through at its own position. We get the same by moving the feature's *placement* (its sketch, placement
face, points, axis) with the instance transform while its *terminations* (to-face / to-object / start-object
references) stay where they are, and running the feature's handler again on a scratch copy of the state. The
resulting tool body (state.tools[...]) is the instance; the pattern applies it like an Identical copy (so
skipped / no-effect instances and the original feature's target bodies behave the same in both modes).

Only feature types whose geometry depends on the surrounding model are re-run (ADJUSTABLE); for the others
(primitives, earlier patterns, ...) Adjust and Identical give the same body, so the tool is copied.
"""
from __future__ import annotations

import copy

from OCP.gp import gp_Pnt, gp_Vec

from ..core.refs import resolve_plane
from ..core.state import FeatureError
from ..sketchgeo import Plane

ADJUSTABLE = {"extrude", "revolve", "hole", "sweep", "loft", "rib"}
# references a re-run must NOT move: terminations stay where they are (that is the point of Adjust)
_KEEP = {"toFace", "toObject", "to", "toPlane", "startObject", "startFace", "targets", "target", "bodies",
         "profiles", "points", "entities", "sections_order"}
_POINT_KEYS = {"p", "q", "m", "point", "origin", "position", "c", "a", "b"}
_DIR_KEYS = {"n", "normal", "dir", "xDir", "direction", "f1", "f2", "axis", "yDir"}


def _pt(trsf, v):
    p = gp_Pnt(float(v[0]), float(v[1]), float(v[2]))
    p.Transform(trsf)
    return [p.X(), p.Y(), p.Z()]


def _dir(trsf, v):
    d = gp_Vec(float(v[0]), float(v[1]), float(v[2]))
    d.Transform(trsf)
    return [d.X(), d.Y(), d.Z()]


def _is_vec3(v):
    return isinstance(v, list) and len(v) == 3 and all(isinstance(c, (int, float)) for c in v)


def _plane_dict(pl: Plane, trsf):
    return {"origin": _pt(trsf, pl.origin), "xDir": _dir(trsf, pl.xDir), "normal": _dir(trsf, pl.normal)}


def _transform_sketch(sk, trsf):
    from .pattern_mirror_move import _apply_transform
    pl = sk["plane"]
    npl = Plane(_pt(trsf, pl.origin), _dir(trsf, pl.xDir), _dir(trsf, pl.normal))
    regions = []
    for r in sk.get("regions") or []:
        r2 = dict(r)
        for k in ("face", "outer"):
            if r.get(k) is not None:
                r2[k] = _apply_transform(r[k], trsf)
        if r.get("sample3") is not None:
            s3 = r["sample3"]
            s3 = s3.toTuple() if hasattr(s3, "toTuple") else s3
            r2["sample3"] = tuple(_pt(trsf, s3))
        r2["plane"] = npl
        regions.append(r2)
    return {**sk, "plane": npl, "regions": regions}


def adjusted_feature(state, ctx, src, trsf, tag):
    """A copy of feature dict `src` placed by `trsf`. Transformed sketches are added to state.sketches under
    new ids (`<sketch>@<tag>`); returns the copy (its id is `<src id>@<tag>`)."""
    fc = copy.deepcopy(src)
    fc["id"] = f"{src['id']}@{tag}"

    def sketch_id(sid):
        if not isinstance(sid, str) or sid not in state.sketches:
            return sid
        nid = f"{sid}@{tag}"
        if nid not in state.sketches:
            state.sketches[nid] = _transform_sketch(state.sketches[sid], trsf)
        return nid

    def plane_spec(v):
        if isinstance(v, dict) and v.get("ref") == "face":
            return walk(v, None)
        try:
            return _plane_dict(resolve_plane(state, ctx, v), trsf)
        except FeatureError:
            return v

    def axis_spec(v):
        if isinstance(v, str) and v.upper() == "Z" or isinstance(v, dict) and "world" in v:
            w = (v if isinstance(v, str) else str(v["world"])).upper()
            d = {"X": [1, 0, 0], "Y": [0, 1, 0], "Z": [0, 0, 1]}.get(w)
            if d:
                return {"origin": _pt(trsf, [0, 0, 0]), "dir": _dir(trsf, d)}
        return walk(v, None)

    def walk(v, key):
        if isinstance(v, dict):
            out = {}
            for k, x in v.items():
                if k in _KEEP:
                    out[k] = x
                elif k == "sketch":
                    out[k] = sketch_id(x)
                elif k in ("plane", "face") and not (isinstance(x, dict) and "items" in x):
                    out[k] = plane_spec(x) if x not in (None, "") else x
                elif k == "axis" and not _is_vec3(x):
                    out[k] = axis_spec(x)
                else:
                    out[k] = walk(x, k)
            return out
        if isinstance(v, list):
            if key in _POINT_KEYS and len(v) == 3:
                return _pt(trsf, [ctx.ev(c) for c in v])
            if key in _DIR_KEYS and len(v) == 3:
                return _dir(trsf, [ctx.ev(c) for c in v])
            if key == "points3d":
                return [_pt(trsf, [ctx.ev(c) for c in p]) for p in v]
            return [walk(x, None) for x in v]
        return v

    return walk(fc, None)


def adjusted_tool(state, ctx, src, trsf, tag):
    """Re-run feature `src` placed by `trsf` on a scratch copy of `state`; returns its tool shape."""
    from ..model import HANDLERS
    scratch = state.copy()
    scratch.warnings = []
    fc = adjusted_feature(scratch, ctx, src, trsf, tag)
    scratch.feature = fc
    HANDLERS[src["type"]](scratch, ctx, fc)
    t = scratch.tools.get(fc["id"])
    if not t or t.get("shape") is None:
        raise FeatureError("the feature made no tool body there")
    return t["shape"]


def source_feature(state, fid):
    """The feature dict of an earlier feature (rebuild() lists the timeline on the state)."""
    for f in getattr(state, "feature_list", None) or []:
        if f.get("id") == fid:
            return f
    return None

