"""Split body, scale and combine."""
from __future__ import annotations

import math

import cadquery as cq
import numpy as np

from ..core.ops import _common_volume, _fuse_all, _is_valid, _single, _touches, _volume, apply_operation
from ..core.refs import resolve_plane
from ..core.state import FeatureError, _model_size, _solids, require_selection

# keep values: plane tools use above / below (side of the plane normal), body tools outside / inside the tool
_KEEP_BODY = {"all": "all", "both": "all", "above": "outside", "outside": "outside", "below": "inside", "inside": "inside"}
_KEEP_PLANE = {"all": "all", "both": "all", "above": "above", "below": "below"}


def _centroid(shape):
    try:
        return np.array(cq.Shape.centerOfMass(shape).toTuple())
    except Exception:  # noqa: BLE001
        return np.array(shape.Center().toTuple())


def _split_tool(state, ctx, f):
    """-> (tool shape, plane | None, tool body id | None, kind). kind: 'plane' | 'body' | 'sheet' (a face or
    sketch-curve surface; sides are measured against its normal at the closest point)."""
    from .split_face import extended_face, prism_sheet, resolve_object, sketch_tool_edges
    kind = (f.get("toolType") or ("body" if f.get("toolBody") else "sketch" if f.get("sketch") and not f.get("tool")
                                  else "object" if f.get("tool") else "plane")).lower()
    L = _model_size(state)
    extend = f.get("extendTool", True) is not False
    if kind == "body":
        if not f.get("toolBody"):
            raise FeatureError("Select a tool body to split with")
        tb = state.body(f["toolBody"])
        return tb["shape"], None, tb["id"], "body"
    if kind == "sketch":
        edges, spl = sketch_tool_edges(state, f, extend, L)
        return prism_sheet(edges, cq.Vector(*spl.normal), L), None, None, "sheet"
    if kind in ("object", "face"):
        obj = resolve_object(state, ctx, f.get("tool"))
        if obj[0] == "plane":
            pl = obj[1]
            return cq.Face.makePlane(L * 4, L * 4, cq.Vector(*pl.origin), cq.Vector(*pl.normal)), pl, None, "plane"
        if obj[0] == "body":
            return obj[1]["shape"], None, obj[1]["id"], "body"
        fc = obj[1]
        return (extended_face(fc, L) if extend else fc), None, obj[2], "sheet"
    if kind != "plane":
        raise FeatureError(f"Unknown splitting tool type '{kind}' (use plane, object, sketch or body)")
    if f.get("plane") in (None, "", {}):
        raise FeatureError("Select a splitting plane")
    pl = resolve_plane(state, ctx, f["plane"])
    return cq.Face.makePlane(L * 4, L * 4, cq.Vector(*pl.origin), cq.Vector(*pl.normal)), pl, None, "plane"


def _sheet_side(sheet, p):
    """Signed distance of point p (np array) from the tool sheet, + on the side its face normal points to."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_MakeVertex
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    from OCP.gp import gp_Pnt
    v = BRepBuilderAPI_MakeVertex(gp_Pnt(*map(float, p))).Vertex()
    best = None
    for fc in sheet.Faces():
        d = BRepExtrema_DistShapeShape(v, fc.wrapped)
        if not d.IsDone() or d.NbSolution() == 0:
            continue
        if best is None or d.Value() < best[0]:
            q = d.PointOnShape2(1)
            best = (d.Value(), fc, cq.Vector(q.X(), q.Y(), q.Z()))
    if best is None:
        return 0.0
    dist, fc, q = best
    try:
        n = fc.normalAt(q)
    except Exception:  # noqa: BLE001
        return 0.0
    return float((cq.Vector(*map(float, p)) - q).dot(n))


def f_split_body(state, ctx, f):
    """Split bodies with a splitting tool and keep all pieces or one side.

    Tools: `plane` (plane spec / planar face; toolType 'plane'), `tool` (F5 object: plane, face - planar or
    curved - or body; toolType 'object'), `sketch` + `entities` (sketch curves swept along the sketch normal;
    toolType 'sketch') or `toolBody` (toolType 'body'). extendTool (default true): a face is grown along its
    surface and sketch lines are lengthened so the tool crosses the whole body ("Extend splitting tool").
    keep: all | above | below (plane / face / sketch: side of the tool normal) | outside | inside (body tool;
    above = outside). Piece ids are deterministic: the largest kept piece keeps the body's id, the others become
    `<featureId>`, `<featureId>.2`, ... by size (ties: along the tool normal / outside the tool first, then by
    centroid). The tool (a body) is kept.
    """
    from OCP.BRepAlgoAPI import BRepAlgoAPI_Splitter
    from OCP.TopTools import TopTools_ListOfShape
    tool, pl, tool_id, tkind = _split_tool(state, ctx, f)
    keep_in = (f.get("keep") or "all").lower()
    by_body = tkind == "body"
    keep = (_KEEP_BODY if by_body else _KEEP_PLANE).get(keep_in)
    if keep is None:
        raise FeatureError(f"Keep '{keep_in}' does not apply to a {'tool body' if by_body else 'splitting surface'}"
                           f" (use {'all, outside or inside' if by_body else 'all, above or below'})")
    explicit = bool(f.get("bodies"))
    ids = [bid for bid in (f.get("bodies") or [b["id"] for b in state.bodies]) if bid != tool_id]
    if explicit and not ids:
        raise FeatureError("A body cannot split itself – select another splitting tool")
    if not ids:
        raise FeatureError("There are no bodies to split")
    n_split, missed = 0, []
    for bid in ids:
        b = state.body(bid)
        sp = BRepAlgoAPI_Splitter()
        a = TopTools_ListOfShape()
        a.Append(b["shape"].wrapped)
        t = TopTools_ListOfShape()
        t.Append(tool.wrapped)
        sp.SetArguments(a)
        sp.SetTools(t)
        sp.Build()
        if not sp.IsDone():
            raise FeatureError(f"Split failed on {b['name']}: the geometry kernel could not cut it")
        pieces = cq.Shape.cast(sp.Shape()).Solids()
        if len(pieces) < 2:
            missed.append(b["name"])
            continue
        n_split += 1
        v_all = [_volume(p) for p in pieces]
        if by_body:
            inside = [_common_volume(p, tool) > 0.5 * v for p, v in zip(pieces, v_all)]
            order = sorted(range(len(pieces)), key=lambda i: (-round(v_all[i], 6), inside[i],
                                                              *np.round(_centroid(pieces[i]), 6)))
            side = {i: ("inside" if inside[i] else "outside") for i in order}
        else:
            if pl is not None:
                nrm = np.array(pl.normal)
                dist = [float((_centroid(p) - np.array(pl.origin)) @ nrm) for p in pieces]
            else:
                # a curved piece's centroid can lie outside it (and beyond the tool): measure from a point inside
                dist = [_sheet_side(tool, _inner_point(p)) for p in pieces]
            order = sorted(range(len(pieces)), key=lambda i: (-round(v_all[i], 6), round(dist[i], 6),
                                                              *np.round(_centroid(pieces[i]), 6)))
            side = {i: ("above" if dist[i] > 0 else "below") for i in order}
        kept = [pieces[i] for i in order if keep == "all" or side[i] == keep]
        if not kept:
            raise FeatureError(f"Nothing of {b['name']} is left on the kept side")
        state.set_shape(b, kept[0])
        for p in kept[1:]:
            state.new_body(p, f["id"])
    if not n_split:
        state.warnings.append("The split tool does not cross any selected body"
                              + ("" if f.get("extendTool", True) is not False or tkind in ("plane", "body")
                                 else " – turn on Extend splitting tool"))
    elif missed and explicit:
        state.warnings.append(f"The split tool does not cross {', '.join(missed)}")


def _inner_point(solid):
    """The centroid when it lies inside the solid, else a point inside it (BRepClass3d)."""
    c = _centroid(solid)
    try:
        if solid.isInside(cq.Vector(*map(float, c)), 1e-6):
            return c
        # walk from the centroid towards each face centre until inside
        for fc in solid.Faces():
            q = np.array(fc.Center().toTuple())
            for k in (0.5, 0.75, 0.9, 0.97):
                pt = c + (q - c) * k
                if solid.isInside(cq.Vector(*map(float, pt)), 1e-6):
                    return pt
    except Exception:  # noqa: BLE001
        pass
    return c


def f_scale(state, ctx, f):
    """Scale bodies about `origin`: uniform `factor`, or `nonUniform` with `factors` [x, y, z] (all > 0)."""
    from OCP.BRepBuilderAPI import BRepBuilderAPI_GTransform, BRepBuilderAPI_Transform
    from OCP.gp import gp_GTrsf, gp_Mat, gp_Pnt, gp_Trsf, gp_XYZ
    ids = require_selection(f, "bodies", msg="Select the bodies to scale")
    o = ctx.vec(f.get("origin"), (0, 0, 0))
    if f.get("nonUniform"):
        fs = f.get("factors") or [1, 1, 1]
        if not isinstance(fs, (list, tuple)) or len(fs) != 3:
            raise FeatureError("Non-uniform scale needs three factors (X, Y, Z)")
        facs = [ctx.ev(v, 1) for v in fs]
    else:
        facs = [ctx.ev(f.get("factor"), 1)] * 3
    if any(not math.isfinite(k) or k <= 0 for k in facs):
        raise FeatureError("Scale factors must be positive (use Mirror to flip a body)")
    sx, sy, sz = facs
    uniform = abs(sx - sy) <= 1e-12 and abs(sx - sz) <= 1e-12
    for bid in ids:
        b = state.body(bid)
        if uniform:
            t = gp_Trsf()
            t.SetScale(gp_Pnt(o.x, o.y, o.z), sx)
            res = cq.Shape.cast(BRepBuilderAPI_Transform(b["shape"].wrapped, t, True).Shape())
        else:
            g = gp_GTrsf()
            g.SetVectorialPart(gp_Mat(sx, 0, 0, 0, sy, 0, 0, 0, sz))
            g.SetTranslationPart(gp_XYZ(o.x * (1 - sx), o.y * (1 - sy), o.z * (1 - sz)))
            res = cq.Shape.cast(BRepBuilderAPI_GTransform(b["shape"].wrapped, g, True).Shape())
        res = _single(res)
        if res is None or not _is_valid(res):
            raise FeatureError(f"Scaling {b['name']} produced an invalid solid")
        if not uniform:
            # GTransform turns curved faces into BSpline approximations: report a visible volume error
            want = _volume(b["shape"]) * sx * sy * sz
            got = _volume(res)
            if want > 0 and abs(got - want) > 0.005 * want:
                state.warnings.append(f"Non-uniform scale of {b['name']}: the volume is off by "
                                      f"{100 * (got - want) / want:+.2f}% (curved faces were approximated)")
        if f.get("copy"):
            state.new_body(res, f["id"])
        else:
            state.set_shape(b, res)


def f_combine(state, ctx, f):
    """Combine a target body with tool bodies (join / cut / intersect). The result is built before the tools
    are removed (keepTools false), so a failure leaves every body as it was."""
    if not f.get("target"):
        raise FeatureError("Select a target body")
    target = state.body(f["target"])
    op = (f.get("operation") or "join").lower()
    if op not in ("join", "cut", "intersect"):
        raise FeatureError(f"Unknown combine operation '{op}' (use join, cut or intersect)")
    raw = f.get("tools") or []
    # the target listed as a tool too (an easy UI slip) is simply dropped from the tools
    tools, seen = [], set()
    for t in raw:
        if t in (target["id"], target["name"]):
            continue
        tb = state.body(t)
        if tb["id"] not in seen:
            seen.add(tb["id"])
            tools.append(tb)
    if not tools:
        raise FeatureError("Select at least one tool body")
    state.participants = [target["id"]] + [t["id"] for t in tools]
    if op == "join":
        # a tool that does not even touch the target would only be moved into a new body: leave it alone
        apart = [t for t in tools if not _touches(target["shape"], t["shape"])]
        if apart:
            state.warnings.append(f"Join: {', '.join(t['name'] for t in apart)} does not touch "
                                  f"{target['name']} – left as a separate body")
            tools = [t for t in tools if t not in apart]
        if not tools:
            # nothing to join: register the (untouched) tools so feature consumers still find a shape
            state.tools[f["id"]] = {"shape": _fuse_all([t["shape"] for t in apart]), "op": op,
                                    "targets": [target["id"]], "affected": []}
            return
    if op == "cut":
        # a cut whose tools do not intersect the target fails ("no intersection"); a tool that misses it
        # while others cut is left alone (never consumed for nothing)
        v_t = _volume(target["shape"])
        miss = [t for t in tools if _common_volume(target["shape"], t["shape"]) <= max(1e-9, 1e-7 * v_t)]
        if len(miss) == len(tools):
            raise FeatureError(f"Cut: the tool bod{'ies do' if len(tools) > 1 else 'y does'} not intersect "
                               f"{target['name']} – nothing to remove (move the tool into the target)")
        if miss:
            state.warnings.append(f"Cut: {', '.join(t['name'] for t in miss)} does not intersect "
                                  f"{target['name']} – left as a separate body")
            tools = [t for t in tools if t not in miss]
    tool = _fuse_all([t["shape"] for t in tools])
    state.tools[f["id"]] = {"shape": tool, "op": op, "targets": [target["id"]]}
    apply_operation(state, tool, op, [target["id"]], f["id"])
    if not f.get("keepTools"):
        drop = {id(t) for t in tools}
        state.bodies = [b for b in state.bodies if id(b) not in drop]
        ent = state.tools[f["id"]]
        prev = list(ent.get("affected") or [])
        state.tools[f["id"]] = {**ent, "affected": prev + [t["id"] for t in tools if t["id"] not in prev]}


HANDLERS = {"split_body": f_split_body, "scale": f_scale, "combine": f_combine}
