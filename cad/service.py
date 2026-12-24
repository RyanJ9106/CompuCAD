"""High-level operations shared by the web server and the CLI."""
from __future__ import annotations

import functools
import json
import math
import os
import tempfile
import threading
import time
from collections import OrderedDict
from pathlib import Path

import cadquery as cq
import numpy as np
from OCP.BRepMesh import BRepMesh_IncrementalMesh
from OCP.TopAbs import TopAbs_FACE
from OCP.TopExp import TopExp
from OCP.TopoDS import TopoDS
from OCP.TopTools import TopTools_IndexedMapOfShape

from .model import MATERIALS, body_stats, rebuild
from .sketchgeo import Plane, compute_regions
from .solver import check_constraints, solve_sketch
from .core import assembly, naming
from .tessellate import b64, face_triangles, mesh_face_simple, mesh_shape
from .params import resolve_parameters

ROOT = Path(__file__).resolve().parent.parent
PROJECTS = ROOT / "projects"
EXPORTS = ROOT / "exports"

_MESH_CACHE: "OrderedDict[str, dict]" = OrderedDict()
_REGION_CACHE: "OrderedDict[str, list]" = OrderedDict()

# OCCT / CadQuery (and pyparsing used by CadQuery selectors) are not thread-safe, and the
# web server handles requests on a thread pool: serialise all geometry work.
GEOM_LOCK = threading.RLock()


def locked(fn):
    @functools.wraps(fn)
    def wrapper(*a, **k):
        with GEOM_LOCK:
            return fn(*a, **k)
    return wrapper


DEFAULT_COLORS = ["#8fa9c4", "#c49a6c", "#7fb38f", "#b884b8", "#c4c06c", "#6cbcc4", "#c47a7a", "#9a9a9a"]


def new_project(name="Untitled"):
    return {
        "format": "cadproj", "version": 1, "name": name, "units": "mm",
        "material": "PLA",
        "parameters": {},
        "features": [],
        "bodies": {},
        "rollback": None,
    }


def load_project(path) -> dict:
    with open(path, "r", encoding="utf-8") as fh:
        data = json.load(fh)
    for k, v in new_project().items():
        data.setdefault(k, v)
    return data


def save_project(path, project, before=None):
    """Write the project file in one step. `before(mtime)` is called with the new file's time just before it appears under
    its name, so the file watcher can tell our own save from a change made by someone else."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=path.parent, suffix=".tmp")
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        json.dump(project, fh, indent=1)
    if before:
        before(os.stat(tmp).st_mtime)
    os.replace(tmp, path)


def _mesh_for(body):
    key = body["key"]
    if key in _MESH_CACHE:
        _MESH_CACHE.move_to_end(key)
        return _MESH_CACHE[key]
    m = mesh_shape(body["shape"], tags=naming.primary_tags(body))
    _MESH_CACHE[key] = m
    if len(_MESH_CACHE) > 200:
        _MESH_CACHE.popitem(last=False)
    return m


def _region_payload(regions):
    out = []
    for r in regions:
        try:
            m = mesh_face_simple(r["face"], max(r["face"].BoundingBox().DiagonalLength / 300, 0.01))
        except Exception:  # noqa: BLE001
            m = None
        out.append({"sample": r["sample"], "area": r["area"], "centroid": r["centroid"], "depth": r["depth"], "mesh": m})
    return out


_SKETCH_PAYLOAD: "OrderedDict[int, tuple]" = OrderedDict()  # id(sketch state) -> (sketch state, payload)


def _sketch_payload_cached(sk):
    """`_sketch_payload` memoised per sketch state object. A sketch whose feature hash is unchanged comes
    out of the rebuild cache as the very same dict, so its regions are not re-tessellated on every
    rebuild (that was ~5-45 ms per payload on sketch-heavy parts). The entry keeps the state alive, so
    its id cannot be reused by another object while cached."""
    k = id(sk)
    hit = _SKETCH_PAYLOAD.get(k)
    if hit is not None and hit[0] is sk:
        _SKETCH_PAYLOAD.move_to_end(k)
        return hit[1]
    out = _sketch_payload(sk)
    _SKETCH_PAYLOAD[k] = (sk, out)
    while len(_SKETCH_PAYLOAD) > 200:
        _SKETCH_PAYLOAD.popitem(last=False)
    return out


def _sketch_payload(sk):
    solved = sk["solved"]
    return {
        "plane": sk["plane"].to_dict(),
        "points": solved.get("points"),
        "entities": solved.get("entities"),
        "ok": solved.get("ok"), "error": solved.get("error"), "dof": solved.get("dof"),
        "pointConstrained": solved.get("pointConstrained", {}),
        "entityConstrained": solved.get("entityConstrained", {}),
        "conflicts": solved.get("conflicts", []),
        "regions": _region_payload(sk["regions"]),
        # Stage 4D: re-projected positions of linked projected / intersect entities (sketcher applies them on entry)
        "linked": sk.get("linked"),
    }


_STATS: "OrderedDict" = OrderedDict()  # body key -> stats (volume/COM/validity are slow on big bodies)

# --------------------------------------------------------------------------- timing log (2I)
# Every build_payload() reports where its time went (`payload["timing"]`, milliseconds) and appends it to
# TIMINGS, a ring of the last few hundred calls; `timing_summary()` gives p50/p95/max over them, split into
# preview and plain rebuilds. Set FORGE_TIMING_LOG=<file> to also append one JSON line per call to a file.
TIMINGS: "list[dict]" = []
_TIMINGS_MAX = 500


class _Timer:
    def __init__(self):
        self.t0 = self.t = time.perf_counter()
        self.parts: dict = {}

    def lap(self, name):
        now = time.perf_counter()
        self.parts[name] = self.parts.get(name, 0.0) + (now - self.t) * 1000.0
        self.t = now

    def done(self, **extra) -> dict:
        out = {k: round(v, 1) for k, v in self.parts.items()}
        out["total"] = round((time.perf_counter() - self.t0) * 1000.0, 1)
        rec = {**out, **{k: v for k, v in extra.items() if v is not None}}
        TIMINGS.append(rec)
        del TIMINGS[:-_TIMINGS_MAX]
        log = os.environ.get("FORGE_TIMING_LOG")
        if log:
            try:
                with open(log, "a", encoding="utf-8") as fh:
                    fh.write(json.dumps({"t": round(time.time(), 3), **rec}) + "\n")
            except OSError:
                pass
        return out


def _pct(vals, q):
    vals = sorted(vals)
    if not vals:
        return None
    k = min(len(vals) - 1, max(0, int(math.ceil(q / 100.0 * len(vals))) - 1))
    return round(vals[k], 1)


def timing_summary(records=None) -> dict:
    """p50 / p95 / max of `total` over the timing log (or `records`), for previews and plain rebuilds."""
    recs = TIMINGS if records is None else records
    out = {}
    for kind, sel in (("preview", [r for r in recs if r.get("preview")]), ("rebuild", [r for r in recs if not r.get("preview")])):
        tot = [r["total"] for r in sel]
        out[kind] = {"n": len(tot), "p50": _pct(tot, 50), "p95": _pct(tot, 95), "max": max(tot) if tot else None}
    return out


@locked
def build_payload(project: dict, have=None, upto=None, preview=None) -> dict:
    """Rebuild and package everything the viewer needs. `upto` limits the displayed (pickable) state.
    `preview=<feature id>` adds `payload["preview"]` for a feature being edited in a dialog (see
    `_preview_payload`); when `upto` excludes that feature, its real status is still reported."""
    have = set(have or [])
    tm = _Timer()
    state, statuses, values, perrs = rebuild(project, upto=upto)
    tm.lap("rebuild")
    pv = None
    if preview:
        try:
            pv = _preview_payload(project, preview, statuses, have, tm)
        except Exception as exc:  # noqa: BLE001  (a preview problem must never break the rebuild)
            pv = {"id": preview, "error": f"{exc.__class__.__name__}: {exc}"}
        tm.lap("preview")
    density = MATERIALS.get(project.get("material", "PLA"), 1.24)
    appearance = project.get("bodies", {})
    bodies = []
    sent_keys = set()   # instances share a body key: the mesh goes out once per payload (the client caches it by key)
    for i, b in enumerate(state.bodies):
        ap = appearance.get(b["id"], {})
        if b.get("origId"):   # Stage 5C instance: colour / name follow the original's appearance until set on the instance
            ap = {**{k: v for k, v in appearance.get(b["origId"], {}).items() if k in ("color", "name")}, **ap}
        entry = {
            "id": b["id"], "name": ap.get("name", b["name"]),
            "color": ap.get("color", b.get("color") or DEFAULT_COLORS[i % len(DEFAULT_COLORS)]),
            "visible": ap.get("visible", True), "key": b["key"],
        }
        skey = (b["key"], density)
        if skey in _STATS:
            _STATS.move_to_end(skey)
            entry["stats"] = _STATS[skey]
        elif preview:
            # a dialog preview (often one step of a handle drag): volume / area / COM are not shown while a
            # dialog is open, so skip them (~20-90 ms per changed body); the rebuild after OK / Cancel fills them in
            entry["stats"] = None
            entry["statsDeferred"] = True
        else:
            try:
                entry["stats"] = body_stats(b["shape"], density)
                _STATS[skey] = entry["stats"]
                if len(_STATS) > 500:
                    _STATS.popitem(last=False)
            except Exception as exc:  # noqa: BLE001
                entry["stats"] = {"error": str(exc)}
            tm.lap("stats")
        if b["key"] not in have and b["key"] not in sent_keys:
            entry["mesh"] = _mesh_for(b)
            sent_keys.add(b["key"])
            tm.lap("mesh")
        else:
            entry["mesh"] = None
        bodies.append(entry)
    sketches = {}
    for fid, sk in state.sketches.items():
        try:
            sketches[fid] = _sketch_payload_cached(sk)
        except Exception as exc:  # noqa: BLE001
            sketches[fid] = {"error": str(exc)}
    planes, axes, points = _construction_payload(state)
    tm.lap("sketches")
    out = {
        "params": values, "paramErrors": perrs, "features": statuses,
        "bodies": bodies, "sketches": sketches, "planes": planes, "axes": axes, "points": points,
        "materials": MATERIALS,
    }
    jo = getattr(state, "joint_origins", None)
    if jo:   # Stage 5A joint_origin features: {fid: {frame}} in their component's frame
        out["jointOrigins"] = jo
    asm = _assembly_payload(project, state, values)
    if asm:
        out.update(asm)
        if pv and pv.get("id"):
            _preview_components(project, pv, asm)
    if preview:
        out["preview"] = pv
    out["timing"] = tm.done(preview=preview)
    return out


# --------------------------------------------------------------------------- components (Stage 5.0)
def _assembly_payload(project, state, values):
    """Payload keys for a project with components ({} without, so old payloads are unchanged):
      components        [{id, name, bodies, grounded, visible, color}] (file order; the root is implicit)
      placements        {cid: 16 floats row-major}: component frame -> assembly (the viewer applies them;
                        meshes / faces / edges stay in each body's own frame)
      bodyComponent     {body id: cid} for bodies outside the root
      featureComponent  {feature id: cid} for features whose geometry (sketch, plane ...) sits in a component
      activeComponent   cid or None"""
    comps = assembly.components_of(project)
    if not comps:
        return {}
    bmap = assembly.body_components(project, state)
    try:
        mats = assembly.placements(project, values, state)
    except Exception:  # noqa: BLE001  (a bad position expression: draw it unplaced)
        mats = {cid: np.eye(4) for cid in comps}
    out_c = []
    cstat = getattr(state, "comp_status", {}) or {}
    for cid, c in comps.items():
        ent = {"id": cid, "name": c.get("name") or cid, "bodies": [b["id"] for b in state.bodies if bmap.get(b["id"]) == cid],
               "grounded": bool(c.get("grounded")), "visible": c.get("visible", True) is not False}
        if c.get("color"):
            ent["color"] = c["color"]
        if isinstance(c.get("source"), dict) and c["source"].get("file"):   # Stage 5C: linked / instance (read-only geometry)
            ent["source"] = c["source"]["file"]
        if c.get("instanceOf"):
            ent["instanceOf"] = c["instanceOf"]
        if cid in cstat:
            ent["status"], ent["message"] = cstat[cid]["status"], cstat[cid]["message"]
        out_c.append(ent)
    fcomp = {fid: c for fid, c in (getattr(state, "feat_comp", {}) or {}).items() if c in comps}
    act = project.get("activeComponent")
    out = {"components": out_c, "placements": {cid: assembly.flat(M) for cid, M in mats.items()},
           "bodyComponent": bmap, "featureComponent": fcomp, "activeComponent": act if act in comps else None}
    out.update(_joints_payload(project, state, values))
    return out


def _joints_payload(project, state, values):
    """Stage 5A (cad/assembly/joints.py): `joints` [{id, name, type, status, message?, a, b, dof, frame (world joint
    frame, 16 floats), child / pre / post / inv / moves (client-side motion: child = pre . motion(q)^(+-1) . post)}],
    `rigidGroups` [{id, name, components, status, message?}]. Empty without joints."""
    from .assembly import joints
    if not joints.has_joints(project):
        return {}
    try:
        rep = joints.report(project, values, state)
    except Exception as exc:  # noqa: BLE001  (never break the payload)
        return {"joints": [{"id": j.get("id"), "status": "error", "message": f"Joint solver failed: {exc}"}
                           for j in project.get("joints") or [] if isinstance(j, dict)]}
    out = {"joints": rep["joints"], "rigidGroups": rep["rigidGroups"]}
    if rep.get("motionLinks"):
        out["motionLinks"] = rep["motionLinks"]
    return out


def _preview_components(project, pv, asm):
    """Preview of a feature in a component: the tool and result bodies are drawn with its placement."""
    fid = pv["id"]
    c = asm["featureComponent"].get(fid)
    if c is None:
        f = next((g for g in project.get("features", []) if g.get("id") == fid), None)
        c = (f or {}).get("component")
    if c in asm["placements"]:
        pv["component"] = c
    for b in pv.get("bodies") or []:
        bc = asm["bodyComponent"].get(b.get("id"))
        if bc is not None:
            b["component"] = bc


def placed_bodies(project, state, values=None):
    """[(body, shape in assembly coordinates)] for every body of `state` (placements applied)."""
    comps = assembly.components_of(project)
    if not comps:
        return [(b, b["shape"]) for b in state.bodies]
    bmap = assembly.body_components(project, state)
    mats = assembly.placements(project, values or {}, state)
    return [(b, assembly.placed_shape(b["shape"], mats.get(bmap.get(b["id"])))) for b in state.bodies]


def _component_hidden(project, state):
    """Ids of bodies whose component is hidden."""
    comps = assembly.components_of(project)
    if not comps:
        return set()
    bmap = assembly.body_components(project, state)
    return {bid for bid, c in bmap.items() if comps.get(c, {}).get("visible", True) is False}


# --------------------------------------------------------------------------- construction geometry (2H)
def _construction_payload(state):
    """planes {fid: {origin, xDir, yDir, normal, center?, size?}}, axes {fid: {origin, dir, a?, b?}},
    points {fid: [x, y, z]}. center / size = the drawn rectangle and a / b = the drawn segment, sized to the
    reference geometry (cad/features/construct.py)."""
    disp = getattr(state, "cdisplay", {}) or {}
    planes = {fid: {**pl.to_dict(), **disp.get(fid, {})} for fid, pl in state.planes.items()}
    axes = {fid: {"origin": [o.x, o.y, o.z], "dir": [d.x, d.y, d.z], **disp.get(fid, {})}
            for fid, (o, d) in state.axes.items()}
    points = {fid: [float(x) for x in p] for fid, p in (getattr(state, "points", {}) or {}).items()}
    return planes, axes, points


# --------------------------------------------------------------------------- feature preview
_TOOL_MESH: "OrderedDict[int, tuple]" = OrderedDict()  # id(tool shape) -> (shape, mesh); shape kept so ids stay unique


def _triangles(shape, tol, ang):
    """(float32 positions (n, 3), uint32 indices) of `shape`'s triangulation: what cq's Shape.tessellate
    returns, without its per-vertex Vector objects and shape-map iteration (3-5x faster on preview tools)."""
    w = shape.wrapped
    BRepMesh_IncrementalMesh(w, tol, False, ang, True)
    fmap = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(w, TopAbs_FACE, fmap)
    pos, idx, off = [], [], 0
    for i in range(1, fmap.Extent() + 1):
        ft = face_triangles(TopoDS.Face_s(fmap.FindKey(i)))   # cached per face + triangulation
        if ft is None:
            continue
        pts, t = ft
        pos.append(pts)
        idx.append(t + off)
        off += len(pts)
    P = np.concatenate(pos).astype(np.float32) if pos else np.zeros((0, 3), np.float32)
    I = np.concatenate(idx).astype(np.uint32).reshape(-1) if idx else np.zeros(0, np.uint32)
    return P, I


def _mesh_only(shape) -> dict:
    """Triangles only (no face/edge descriptors): preview geometry the viewer never picks."""
    for k, (shp, m) in _TOOL_MESH.items():
        if shp is shape:
            _TOOL_MESH.move_to_end(k)
            return m
    from .core.ops import optimal_box
    bb = optimal_box(shape)   # = shape.BoundingBox(), skipping curved faces that cannot widen it
    tol = min(max(bb.DiagonalLength / 600.0, 0.01), 0.5)
    pos, idx = _triangles(shape, tol, 0.3)
    m = {"pos": b64(pos), "idx": b64(idx)}
    _TOOL_MESH[id(shape)] = (shape, m)
    while len(_TOOL_MESH) > 20:
        _TOOL_MESH.popitem(last=False)
    return m


def _preview_payload(project: dict, fid: str, statuses: list, have: set, tm=None) -> dict | None:
    """Preview of feature `fid` (the one open in a dialog).

    The displayed (pickable) bodies are whatever `upto` produced. While a selection field is active the
    client excludes the edited feature, so picks land on the geometry *before* it ('before' mode); the
    result is then only shown here, as non-pickable preview meshes. Rebuilds just before and just after
    the feature (both normally cached) and returns:
      mode      'before' (displayed bodies exclude the feature) | 'after' (they already include it)
      status    the feature's real status; in 'before' mode it is also patched into `statuses`
                (which would otherwise say 'rolledback'), so the timeline and dialog show it
      op        the tool body's operation (new/join/cut/intersect), or None for modify features
                (fillet, shell, ...) that have no tool body
      tool      mesh-only triangles {pos, idx} of the tool body (extrude, revolve, hole, ...), or None
      handles   (optional) the tool entry's JSON `handles` frame for the dialog's drag handles (revolve)
      bodies    'before' mode: result bodies the feature created or changed, [{id, name, color, key,
                mesh|None}]: key = "pv:<body key>", mesh = triangles only ({pos, idx}, None when the client
                already has that key). Sent for modify features
                and cut/intersect; for new/join the tool body already shows the added material.
      modified  'before' mode: ids of displayed bodies the feature changes or consumes (drawn ghosted)
    """
    feats = project.get("features", [])
    i = next((k for k, f in enumerate(feats) if f.get("id") == fid), None)
    if i is None:
        return None
    empty = {"id": fid, "mode": "after", "op": None, "tool": None, "bodies": [], "modified": []}
    rb = project.get("rollback")
    if rb is not None and rb <= i:
        return {**empty, "status": "rolledback"}
    before, _s, _v, _e = rebuild(project, upto=i)
    after, st_after, _v, _e = rebuild(project, upto=i + 1)
    if tm:
        tm.lap("pv_rebuild")
    fst = dict(st_after[i])
    mode = "before" if statuses[i].get("status") == "rolledback" else "after"
    if mode == "before":
        statuses[i] = fst
    tool = after.tools.get(fid) if fst.get("status") in ("ok", "warning") else None
    op = tool.get("op") if tool else None
    tmesh = None
    if tool is not None and tool.get("shape") is not None:
        try:
            tmesh = _mesh_only(tool["shape"])
        except Exception:  # noqa: BLE001  (no tool mesh is better than no preview)
            tmesh = None
        if tm:
            tm.lap("pv_tool")
    out = {**empty, "mode": mode, "status": fst.get("status"), "op": op, "tool": tmesh}
    if tool is not None and tool.get("handles"):
        from .features.pattern_mirror_move import resolve_ghost
        out["handles"] = resolve_ghost(tool["handles"])  # JSON frame for the dialog's drag handles (e.g. revolve axis + ref)
    if mode != "before" or fst.get("status") not in ("ok", "warning"):
        return out
    before_keys = {b["key"] for b in before.bodies}
    after_by_id = {b["id"]: b for b in after.bodies}
    out["modified"] = [b["id"] for b in before.bodies
                       if b["id"] not in after_by_id or after_by_id[b["id"]]["key"] != b["key"]]
    if tmesh is not None and op in ("new", "join"):
        out["modified"] = []  # the original stays as it is; the tool shows what is added
        return out
    appearance = project.get("bodies", {})
    for k, b in enumerate(after.bodies):
        if b["key"] in before_keys:
            continue
        ap = appearance.get(b["id"], {})
        # triangles only (3-5x cheaper than the pickable mesh with face / edge descriptors): preview bodies are
        # never picked. Own key namespace, so the client never shows this mesh as a real (pickable) body.
        pkey = "pv:" + b["key"]
        out["bodies"].append({"id": b["id"], "name": ap.get("name", b["name"]),
                              "color": ap.get("color", DEFAULT_COLORS[k % len(DEFAULT_COLORS)]), "key": pkey,
                              "mesh": None if pkey in have else _mesh_only(b["shape"])})
    if tm:
        tm.lap("pv_bodies")
    return out


@locked
def interference_payload(project: dict) -> dict:
    """Overlapping bodies. Without components: body pairs as modelled. With components (Stage 5B): one row per pair of
    placed COMPONENTS (total volume, the body pairs, the intersection meshes in assembly coordinates)."""
    from .model import interference
    state, _st, values, _e = rebuild(project)
    names = {b["id"]: (project.get("bodies", {}).get(b["id"], {}).get("name") or b["name"]) for b in state.bodies}
    if not assembly.components_of(project):
        res = interference(state, placed=None)
        for r in res:
            r["aName"], r["bName"] = names.get(r["a"]), names.get(r["b"])
        return {"pairs": res, "bodies": len(state.bodies)}
    from .core import analysis
    mats = assembly.placements(project, values, state)
    comps = assembly.components_of(project)
    cname = lambda c: (comps.get(c) or {}).get("name") or c or "Root"   # noqa: E731
    bodies = {b["id"]: b for b in state.bodies}
    bmap = assembly.body_components(project, state)
    grouped: dict = {}
    for r in analysis.component_pairs(project, state, mats):
        g = grouped.setdefault((r["a"], r["b"]), {"id": f"{r['a']}|{r['b']}", "a": r["a"], "b": r["b"], "aName": cname(r["a"]),
                                                  "bName": cname(r["b"]), "volume": 0.0, "bodies": [], "meshes": [], "center": None})
        g["bodies"].append({"a": r["bodyA"], "b": r["bodyB"], "aName": names.get(r["bodyA"]), "bName": names.get(r["bodyB"]),
                            "volume": r["volume"], "center": r["center"]})
        if r["volume"] > 0:
            g["volume"] += r["volume"]
            if g["center"] is None:
                g["center"] = r["center"]
            a, b = bodies[r["bodyA"]], bodies[r["bodyB"]]
            Ma, Mb = mats.get(bmap.get(a["id"], assembly.ROOT)), mats.get(bmap.get(b["id"], assembly.ROOT))
            Ma = np.eye(4) if Ma is None else np.asarray(Ma, float)
            Mb = np.eye(4) if Mb is None else np.asarray(Mb, float)
            ov = analysis.pair_overlap(a, b, assembly.invert(Ma) @ Mb, want_shape=True)
            if ov.get("shape") is not None:
                g["meshes"].append(_mesh_only(assembly.placed_shape(ov["shape"], Ma)))
        else:
            g["volume"] = -1.0 if g["volume"] == 0 else g["volume"]
    return {"pairs": list(grouped.values()), "bodies": len(state.bodies), "components": True}


@locked
def motion_collide(project: dict, spec: dict) -> dict:
    """Collision stop (Stage 5B, cad/assembly/motion.py): see motion.collide."""
    from .assembly import motion
    state, _st, values, _e = rebuild(project)
    return motion.collide(project, state, values, spec)


_REGION_MS: dict = {}  # sketch id -> how long its last region (profile) computation took


@locked
def solve_payload(feature: dict, parameters: dict, plane: dict | None, drag=None, check=None) -> dict:
    """Solve a sketch for the sketcher (/api/solve): solver result + regions (profiles).

    During a drag the regions are only computed when they were cheap last time (< 20 ms for this sketch);
    otherwise `regions` is [] with `regionsDeferred: true` and the release solve (no drag) brings them back.
    check: constraint ids to test before keeping them -> `check: {id: ok|redundant|conflict}` (solver.check_constraints)."""
    values, _ = resolve_parameters(parameters or {})
    if check:
        return {"check": check_constraints(feature, values, list(check))}
    res = solve_sketch(feature, values, drag=drag)
    if plane and res.get("points") is not None:
        sid = feature.get("id")
        if drag and _REGION_MS.get(sid, 0.0) > 20.0:
            res["regions"] = []
            res["regionsDeferred"] = True
            return res
        t0 = time.perf_counter()
        try:
            pl = Plane.from_dict(plane)
            regions = compute_regions({"points": res["points"], "entities": res["entities"]}, pl)
            res["regions"] = _region_payload(regions)
        except Exception as exc:  # noqa: BLE001
            res["regions"] = []
            res["regionError"] = str(exc)
        if len(_REGION_MS) > 64:
            _REGION_MS.clear()
        _REGION_MS[sid] = (time.perf_counter() - t0) * 1000
    return res


@locked
def sketch_project_payload(project: dict, sketch_id: str, sources: list) -> dict:
    """Stage 4D (sketcher Project / Intersect): 2D curves of `sources` (link refs, see features/sketch_link.py)
    on sketch `sketch_id`'s plane, resolved against the model *before* that sketch."""
    from .core.refs import _sketch_plane_from_feature
    from .core.state import Ctx, FeatureError
    from .features.sketch_link import project_sources
    feats = project.get("features", [])
    idx = next((i for i, f in enumerate(feats) if f.get("id") == sketch_id), None)
    if idx is None:
        raise ValueError(f"Sketch '{sketch_id}' not found")
    state, _st, values, _e = rebuild(project, upto=idx)
    try:
        plane = _sketch_plane_from_feature(state, Ctx(values), feats[idx])
    except FeatureError as exc:
        return {"error": str(exc), "results": []}
    return {"plane": plane.to_dict(), "results": project_sources(state, Ctx(values), plane, sources or [])}


def _write_3mf(shape, p, tolerance, angular):
    """The 3MF cadquery's exporter writes (same meshes, same XML text and zip entries), with the meshes read through
    numpy (`printing._tessellate`) and the vertex / triangle elements written as one formatted string each instead
    of one ElementTree element per node (seconds -> a fraction on a big part)."""
    import xml.etree.ElementTree as ET
    from datetime import datetime
    from zipfile import ZIP_DEFLATED, ZipFile

    from cadquery.occ_impl.exporters.threemf import SCHEMAS, ThreeMFWriter

    from .printing import _tessellate
    shapes = list(shape) if isinstance(shape, cq.Compound) else [shape]
    meshes = []
    for sh in shapes:
        V, T = _tessellate(sh, tolerance, angular)
        if len(V) and len(T):
            meshes.append((V, T))
    model = ET.Element("model", {"xml:lang": "en-US", "xmlns": SCHEMAS.CORE}, unit="millimeter")
    ET.SubElement(model, "metadata", name="Application").text = "CadQuery 3MF Exporter"
    ET.SubElement(model, "metadata", name="CreationDate").text = datetime.now().isoformat()
    resources = ET.SubElement(model, "resources")
    for i in range(len(meshes)):
        obj = ET.SubElement(resources, "object", id=str(i), name=f"CadQuery Shape {i}", type="model")
        ET.SubElement(obj, "mesh").text = f"@@MESH{i}@@"
    comp = ET.SubElement(resources, "object", id=str(len(meshes)), name="CadQuery Component", type="model")
    comps = ET.SubElement(comp, "components")
    for i in range(len(meshes)):
        ET.SubElement(comps, "component", objectid=str(i))
    build = ET.SubElement(model, "build")
    ET.SubElement(build, "item", objectid=str(len(meshes)))
    text = ET.tostring(model, xml_declaration=True, encoding="utf-8")
    for i, (V, T) in enumerate(meshes):
        body = ("<vertices>" + ('<vertex x="%r" y="%r" z="%r" />' * len(V)) % tuple(V.ravel().tolist()) + "</vertices>"
                + "<triangles>" + ('<triangle v1="%d" v2="%d" v3="%d" />' * len(T)) % tuple(T.ravel().tolist())
                + "</triangles>")
        text = text.replace(f"<mesh>@@MESH{i}@@</mesh>".encode(), f"<mesh>{body}</mesh>".encode(), 1)
    with ZipFile(str(p), "w", ZIP_DEFLATED, compresslevel=1) as zf:   # fast deflate: same content, ~5x quicker
        zf.writestr("_rels/.rels", ThreeMFWriter._write_relationships(None))
        zf.writestr("[Content_Types].xml", ThreeMFWriter._write_content_types(None))
        zf.writestr("3D/3dmodel.model", text)


def _write_shape(shape, fmt, p, tolerance, angular):
    if fmt == "stl":
        cq.exporters.export(shape, str(p), exportType="STL", tolerance=tolerance, angularTolerance=angular)
    elif fmt in ("step", "stp"):
        cq.exporters.export(shape, str(p), exportType="STEP")
    elif fmt == "3mf":
        _write_3mf(shape, p, tolerance, angular)
    elif fmt == "brep":
        shape.exportBrep(str(p))
    else:
        raise ValueError(f"Unsupported format {fmt}")


def _safe_name(s):
    return "".join(c if (c.isalnum() or c in " -_.") else "_" for c in str(s)).strip() or "part"


@locked
def export_bodies(project: dict, fmt: str, out_path, body_ids=None, tolerance=0.01, angular=0.1, separate=False,
                  split=None):
    """Export bodies to STL / STEP / 3MF / BREP. Returns list of written paths.

    Components (Stage 5D): STEP of a project with components is a structured assembly (one child per component with
    its placement and colour, bodies as named parts). STL / 3MF / BREP default to one file of the placed assembly;
    `split="component"` writes one file per component (`<stem>_<component>.<ext>`, parts in the component's own
    frame, ready to print), `separate` one file per body (placed). Occurrences come from cad/occurrences.py."""
    from . import occurrences as occ_mod
    state, statuses, values, _ = rebuild(project)
    occs = occ_mod.occurrences(project, state, values, only=body_ids)
    if not occs:
        raise ValueError("No bodies to export")
    fmt = fmt.lower().lstrip(".")
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    has_comps = bool(assembly.components_of(project))
    written = []
    if has_comps and fmt in ("step", "stp") and not separate and split != "component":
        asm = occ_mod.build_cq_assembly(occs, project.get("name") or "Assembly")
        asm.export(str(out_path), exportType="STEP")
        return [str(out_path)]
    if has_comps and split == "component":
        groups, names = {}, {}
        for o in occs:
            groups.setdefault(o["cid"], []).append(o["shape"])
            names[o["cid"]] = o["comp"] or "Root"
        for cid, shapes in groups.items():
            p = out_path.with_name(f"{out_path.stem}_{_safe_name(names[cid])}{out_path.suffix}")
            _write_shape(shapes[0] if len(shapes) == 1 else cq.Compound.makeCompound(shapes), fmt, p, tolerance, angular)
            written.append(str(p))
        return written
    shapes = {o["id"]: occ_mod.placed(o) for o in occs}   # Stage 5.0: placed components
    groups = [[o] for o in occs] if separate else [occs]
    for g in groups:
        p = out_path
        if separate:
            p = out_path.with_name(f"{out_path.stem}_{g[0]['name']}{out_path.suffix}")
        shape = shapes[g[0]["id"]] if len(g) == 1 else cq.Compound.makeCompound([shapes[o["id"]] for o in g])
        _write_shape(shape, fmt, p, tolerance, angular)
        written.append(str(p))
    return written


# ------------------------------------------------------------------ 3D printing (cad/printing.py)

@locked
def print_layout(project: dict) -> dict:
    from . import printing
    state, _st, _v, _e = rebuild(project)
    return printing.layout(project, state)


@locked
def print_fins(project: dict) -> dict:
    """Break-away fins of the print (cad/fins.py): what `fins.summary` says, the layout with room for them and their meshes in plate
    coordinates [{id, pos, idx}] (base64 float32 / uint32)."""
    from . import fins, printing
    from .tessellate import b64
    import numpy as np
    state, _st, _v, _e = rebuild(project)
    pl = fins.plan(project, state, _fin_layers(project, state))
    lay = printing.layout(project, state, None, pl)
    if pl is None:
        return {"on": False, "fins": 0, "side": 0, "grams": 0.0, "text": "", "parts": [], "layout": lay, "meshes": []}
    at = fins.placed(pl, lay)
    return {"on": True, **fins.summary(pl, _density(project)), "layout": lay,
            "meshes": [{"id": k, "pos": b64((pl["items"][k]["V"] + d).astype(np.float32)), "idx": b64(pl["items"][k]["F"].astype(np.uint32))}
                       for k, d in at.items()]}


def _density(project):
    from .sim.materials import MATERIALS
    return (MATERIALS.get(project.get("material") or "PLA") or MATERIALS["PLA"])["density"]


def _fin_layers(project, state):
    """The layer heights the automatic print settings will use (they decide where a fin ends); None without them."""
    pb = project.get("print") or {}
    if not pb.get("autoSettings") or not (pb.get("fins") or {}).get("on"):
        return None
    from .slicing import SliceError, settings as ss
    try:
        return ss.layer_heights(ss.resolve(project, state))
    except SliceError:
        return None


@locked
def print_orient(project: dict, mode: str, bodies=None, normal=None, axis=None, angle=90.0) -> dict:
    """New print rotations {id: rot[9]} for `bodies` (default: every visible body). mode auto | flat (normal, one body) |
    rotate (axis X/Y/Z, angle, about the print axes) | reset."""
    from . import printing
    import numpy as np
    state, _st, _v, _e = rebuild(project)
    pr = printing.printer_of(project)
    sel = printing._bodies(project, state, bodies)
    if not sel:
        raise ValueError("No visible bodies")
    out, info = {}, {}
    # print in place: a part of a group turns the whole group (its rotation is stored on the group's key body)
    groups = {m: g for g in printing.inplace_groups(project, state) for m in g["members"]} if printing.inplace_joints(project) else {}
    done = set()
    for b in sel:
        g = groups.get(b["id"])
        if g is not None:
            if g["id"] in done:
                continue
            done.add(g["id"])
            rk = g["key"]
            R = printing.rot_of(project, rk)
            if mode == "auto":
                R, m = printing.orient_group(project, state, g, pr)
                info[b["id"]] = m
            elif mode == "flat":
                if normal is None:
                    raise ValueError("Pick a face to lay flat")
                n = g["rel"][b["id"]][:3, :3] @ np.asarray(normal, float)
                R = printing.lay_flat_mesh(printing.group_points(project, state, g), n)
            elif mode == "rotate":
                R = printing.rot_axis(str(axis or "Z").upper(), float(angle)) @ R
            elif mode == "reset":
                R = np.eye(3)
            else:
                raise ValueError(f"Unknown orient mode {mode}")
            out[rk] = printing.clean_rot(R)
            continue
        rk = b.get("origId") or b["id"]   # 5C: an instance is oriented through its original
        R = printing.rot_of(project, rk)
        if mode == "auto":
            R, m = printing.auto_orient(b["shape"], pr)
            info[b["id"]] = m
        elif mode == "flat":
            if normal is None:
                raise ValueError("Pick a face to lay flat")
            R = printing.lay_flat(b["shape"], normal, pr)
        elif mode == "rotate":
            R = printing.rot_axis(str(axis or "Z").upper(), float(angle)) @ R
        elif mode == "reset":
            R = np.eye(3)
        else:
            raise ValueError(f"Unknown orient mode {mode}")
        out[rk] = printing.clean_rot(R)
    return {"rot": out, "info": info}


@locked
def print_check(project: dict, bodies=None) -> dict:
    from . import printing
    state, _st, _v, _e = rebuild(project)
    return printing.check(project, state, bodies)


@locked
def print_3mf(project: dict, out_path, bodies=None) -> dict:
    from . import printing
    state, _st, _v, _e = rebuild(project)
    note = None
    if (project.get("print") or {}).get("autoSettings"):      # Stage 9: presets and settings inside the file
        from .slicing import SliceError, bambu3mf
        try:
            job = _slicing_job(project, state, bodies)
            return {"path": bambu3mf.write(out_path, job["files"]), "layout": job["layout"],
                    "auto": {"used": True, "message": "", "notes": job["notes"], "base": job["base"], "changed": job["changed"]}}
        except SliceError as exc:
            note = {"used": False, "message": f"Saved without automatic print settings: {exc}", "notes": []}
    path, lay = printing.print_3mf(project, state, out_path, bodies)
    return {"path": path, "layout": lay} if note is None else {"path": path, "layout": lay, "auto": note}


# ------------------------------------------------------------------ automatic print settings (Stage 9, cad/slicing/)
def _slicing_job(project, state, bodies=None) -> dict:
    """The 3MF project file of a print with its settings (files, info for the echo check, slicer program, content key).
    The PRINT tab's slicer must be Bambu Studio (or auto with it installed)."""
    from . import printing
    from .slicing import SliceError, bambu3mf, settings as ss
    want = printing.printer_of(project).get("slicer") or "auto"
    if want not in ("auto", "bambu"):
        raise SliceError("they are only available for Bambu Studio (Print setup > Slicer)")
    r = ss.resolve(project, state)
    items, lay = bambu3mf.print_items(project, state, bodies, layers=ss.layer_heights(r))
    files, info = bambu3mf.build(items, lay, r)
    b = r.base
    return {"files": files, "info": info, "layout": lay, "key": bambu3mf.content_key(files, b.version), "exe": b.store.inst["exe"],
            "version": b.version, "notes": r.notes + [f"{i['key']}: {i['message']}" for i in r.invalid],
            "base": {"machine": b.machine, "process": b.process, "filament": b.filament, "plateType": b.plateType},
            "changed": len(r.plate) + sum(len(d) for d in r.bodies.values()), "resolved": r}


def slicing_presets(project: dict | None = None) -> dict:
    """Presets that fit the project's printer, the resolved base and this computer's preferences."""
    from .slicing import SliceError, prefs, presets
    try:
        return presets.listing(project or {})
    except SliceError as exc:
        return {"available": False, "message": str(exc), "prefs": prefs.load()}


@locked
def slicing_settings(project: dict) -> dict:
    """The settings payload (contract: cad/slicing/__init__.py)."""
    from .slicing import settings as ss
    state, _st, _v, _e = rebuild(project)
    return ss.payload(project, state)


def slice_start(project: dict, bodies=None, limit=None, wait=False, peek=False) -> dict:
    """Background test slice of the print with its automatic settings (whether or not they are switched on): {id, status, ...}
    (+ `result` when cached / wait). GEOM_LOCK is only held while the file is prepared, never during the slice."""
    from .slicing import SliceError, slicer
    with GEOM_LOCK:
        state, _st, _v, _e = rebuild(project)
        job = _slicing_job(project, state, bodies)
    if not job["exe"]:
        raise SliceError("Bambu Studio was not found on this computer")
    st = slicer.public(slicer.start(job, limit, wait, peek))
    st.update(base=job["base"], notes=job["notes"], changed=job["changed"])
    return st


def slice_status(job_id: str) -> dict:
    from .slicing import slicer
    return slicer.status(job_id)


def slice_cancel(job_id: str) -> dict:
    from .slicing import slicer
    return slicer.cancel(job_id)


def compare_start(project: dict, sim=None, level=None, limit=None, wait=False) -> dict:
    """Compare print settings in the background (cad/slicing/compare.py): {id, status, progress, message, rows, ...}.
    The project passed in is never changed."""
    from .slicing import compare
    return compare.start(project, sim, level, limit, wait)


def compare_status(job_id: str) -> dict:
    from .slicing import compare
    return compare.status(job_id)


def compare_cancel(job_id: str) -> dict:
    from .slicing import compare
    return compare.cancel(job_id)


def list_projects():
    PROJECTS.mkdir(exist_ok=True)
    out = []
    for p in sorted(PROJECTS.glob("**/*.cadproj.json")):
        out.append({"path": str(p.relative_to(ROOT)).replace("\\", "/"), "name": p.name[:-len(".cadproj.json")],
                    "mtime": p.stat().st_mtime})
    return out


# --------------------------------------------------------------------------- linked components / BOM (Stage 5C)
@locked
def bom_payload(project: dict) -> dict:
    """Bill of materials of the project (cad/assembly/linked.py `bom`) with its CSV text."""
    from .assembly import linked
    data = linked.bom(project)
    data["csv"] = linked.bom_csv(data)
    return data


@locked
def break_link_payload(project: dict, cid: str) -> dict:
    from .assembly import linked
    return {"project": linked.break_link(project, cid)}


def source_params(file: str) -> dict:
    """{name: expression} of a project file's parameters (the Linked Parameters dialog)."""
    from .assembly import linked
    _raw, data = linked._read_project(linked.resolve_path(file))
    out = {}
    for k, v in (data.get("parameters") or {}).items():
        out[k] = v.get("expr") if isinstance(v, dict) else str(v)
    return {"parameters": out, "name": data.get("name")}


# --------------------------------------------------------------------------- parts library (Stage 5E)
def library_list() -> dict:
    from .assembly import presets
    return {"presets": presets.list_presets()}


def _preset_call(fn, *a, **k):
    from .assembly import presets
    try:
        return fn(*a, **k)
    except presets.PresetError as exc:
        return {"error": str(exc), "presetError": True}


@locked
def library_defaults(project: dict, preset: str, drop: dict, params=None) -> dict:
    from .assembly import presets
    return _preset_call(presets.defaults, project, preset, dict(drop or {}, params=params or {}))


@locked
def library_expand(project: dict, preset: str, drop: dict, params=None, opts=None) -> dict:
    from .assembly import presets
    return _preset_call(presets.expand, project, preset, drop, params, opts)


@locked
def library_preview(project: dict, preset: str, drop: dict, params=None, opts=None, have=None) -> dict:
    from .assembly import presets
    out = _preset_call(presets.preview, project, preset, drop, params, opts)
    for b in out.get("bodies") or []:   # the client already has this preview mesh
        if have and b.get("key") in set(have):
            b["mesh"] = None
    return out


@locked
def library_remove(project: dict, group: str) -> dict:
    from .assembly import presets
    return _preset_call(presets.remove_group, project, group)


@locked
def library_save(project: dict, name=None, anchor=None, exposed=None, category=None, description=None) -> dict:
    from .assembly import presets
    return _preset_call(presets.save_to_library, project, name, anchor, exposed, category, description)


def library_size(preset: str, size: str, hole=None) -> dict:
    from .assembly import presets
    return _preset_call(presets.size_values, preset, size, hole)


def export_dxf2d(project: dict, face=None, sketch=None) -> tuple:
    """(bytes, file name) of a flat DXF (6D, cad/drawing/dxf2d.py): the outline of a planar face (`face` = face item with
    tag / p / n ..., re-found like any reference) or the curves of a sketch feature id (`sketch`), 1:1 in mm."""
    from .core import refs
    from .core.state import FeatureError
    from .drawing import dxf2d
    with GEOM_LOCK:
        state, _st, _values, _e = rebuild(project)
        base = project.get("name") or "model"
        if face is not None:
            try:
                found = refs.resolve_faces(state, {"items": [face]})
            except FeatureError as exc:
                raise ValueError(str(exc)) from exc
            f = next(iter(found.values()))[0]
            data = dxf2d.face_to_dxf(f)
            tag = str(face.get("tag") or "face").replace("/", "-")
            nm = f"{base} - {tag}"
        elif sketch:
            sk = state.sketches.get(sketch)
            if sk is None:
                raise ValueError(f"Sketch '{sketch}' not found")
            data = dxf2d.sketch_to_dxf(sk["data"], sk["plane"])
            nm = f"{base} - {sketch}"
        else:
            raise ValueError("Give a face or a sketch")
    nm = _safe_name(nm).encode("ascii", "ignore").decode() or "export"
    return data, f"{nm}.dxf"


# ------------------------------------------------------------------ 2D drawings (Stage 6, cad/drawing/)
def drawing_new(project: dict, size="A3", orientation="landscape", view="front", projection="first", name=None,
                component=None) -> dict:
    """A new drawing dict (not added to the project: the client adds it, one undo step). The scale is the largest
    standard scale at which the first view and room for its projected views fit the sheet. `component` (6C): a drawing of
    that component alone in its own frame (unplaced), with front / right / top views and its name and material in the title."""
    from .drawing import hlr, model as dm
    source = {}
    comp_title = None
    if component:
        comps = project.get("components") or {}
        if component not in comps:
            raise ValueError(f"Component '{component}' not found")
        source = {"components": [component], "unplaced": True}
    with GEOM_LOCK:
        state, _st, values, _e = rebuild(project)
        bbox = hlr.source_bbox(project, state, values, source)
        if component:
            from .drawing import asm
            row = next((r for r in asm.parts(project, state, values)["rows"] if r["key"] == component), None)
            comp_title = {"title": comps[component].get("name") or component, "material": row["material"] if row else ""}
    d = dm.new_drawing(project, size, orientation, view, bbox, projection, name)
    if component:
        dm.make_component_drawing(d, source, comp_title, projection, bbox)
    return {"drawing": d}


def drawing_quick(project: dict, size=None, orientation=None, projection="first", name=None, direction=None) -> dict:
    """Quick Drawing (6D, cad/drawing/auto.py): a complete drawing dict (not added to the project): front / right / top +
    isometric view on the smallest ISO sheet that fits at a standard scale, overall dimensions, hole callouts, centre marks,
    title block. {drawing, report: {warnings, views, ms}}."""
    import time as _t
    from .drawing import auto, hlr, model as dm
    t0 = _t.perf_counter()
    with GEOM_LOCK:
        state, _st, values, _e = rebuild(project)
        bbox = hlr.source_bbox(project, state, values, {})
    d = auto.plan(project, bbox, size, orientation, projection or "first", name, direction)
    tmp = dict(project)
    tmp["drawings"] = list(dm.drawings_of(project)) + [d]
    ctx = {}
    vres = drawing_views(tmp, d["id"], "s1", _ctx=ctx)["views"]
    bad = {vid: r["error"] for vid, r in vres.items() if r.get("error")}
    if bad:
        raise dm.DrawingError("A view failed: " + "; ".join(f"{k}: {v}" for k, v in bad.items()))
    s = d["sheets"][0]
    anns, warns = auto.annotate(tmp, d, s, vres, ctx.get("statuses"), ctx.get("values"))
    s["annotations"] = anns
    return {"drawing": d, "report": {"warnings": warns, "views": len(s["views"]),
                                      "annotations": len(anns), "ms": round((_t.perf_counter() - t0) * 1000)}}


def drawing_sheet(project: dict, drawing=None, sheet=None) -> dict:
    """Sheet frame + title block render items (no rebuild)."""
    from .drawing import model as dm, sheet as dsheet
    d, s = dm.find(project, drawing, sheet)
    return dsheet.frame_items(project, d, s)


def drawing_views(project: dict, drawing=None, sheet=None, views=None, limit=None, _ctx=None) -> dict:
    """Projected lines in sheet mm for the views `views` (ids; default all) of a sheet:
    {views: {vid: {visible, hidden, tangent, thread, bbox, at, scale, approx, ms, cached, caption?} | {error}}}.
    GEOM_LOCK is held for the rebuild (cache hits) and writing the shapes out; the projection runs without it."""
    from .drawing import hlr, model as dm, sheet as dsheet
    d, s = dm.find(project, drawing, sheet)
    vmap = dm.views_by_id(s)
    ids = [v for v in (views or list(vmap)) if v in vmap]
    jobs, out = {}, {}
    with GEOM_LOCK:
        state, statuses, values, _e = rebuild(project)
        if _ctx is not None:   # 6B annotations: hole data of the same rebuild (6C: the state for the parts list)
            _ctx.update(statuses=statuses, values=values, state=state)
        for vid in ids:
            try:
                jobs[vid] = hlr.prepare(project, state, values, statuses, d, s, vmap[vid])
            except Exception as exc:  # noqa: BLE001
                out[vid] = {"error": str(exc)}
    base = next((v for v in s.get("views") or [] if (v.get("kind") or "base") == "base"), None)
    base_scale = dm.scale_of(base, vmap) if base else 1.0
    for vid, job in jobs.items():
        v = vmap[vid]
        try:
            res = hlr.run(job, limit)
            r = hlr.to_sheet(res, job, v, vmap, dm.style_of(v, vmap))
            cap = dsheet.view_caption(v, vmap, r, base_scale) if v.get("kind") not in ("section", "detail") else None   # 6A: their title says it
            if cap:
                r["caption"] = cap
            out[vid] = r
        except Exception as exc:  # noqa: BLE001
            out[vid] = {"error": f"{exc.__class__.__name__}: {exc}"}
    return {"views": out}


def drawing_annotations(project: dict, drawing=None, sheet=None, extra=None, vres=None, asm=False) -> dict:
    """Annotations of a sheet laid out on its views (6B, cad/drawing/annotate.py): {annotations: {id: {status, value,
    text, items, bbox, anchors, ...}}, auto: [centre marks / lines], views: {vid: {at, scale, c2}}}. `extra` = annotations
    not in the project yet (the dimension tool's preview). Views come from the cache; nothing is rebuilt."""
    from .drawing import annotate, model as dm
    d, s = dm.find(project, drawing, sheet)
    ctx = {}
    if vres is None:
        vres = drawing_views(project, d.get("id"), s.get("id"), _ctx=ctx)["views"]
    else:
        with GEOM_LOCK:
            _state, statuses, values, _e = rebuild(project)
        ctx = {"statuses": statuses, "values": values, "state": _state}
    out = annotate.resolve(project, d, s, vres, ctx.get("statuses"), ctx.get("values"), extra)
    from .drawing import asm as dasm   # 6C: parts list + balloons (same result shape, merged)
    with GEOM_LOCK:
        a6 = dasm.resolve(project, d, s, vres, ctx.get("state"), ctx.get("values"), extra, asm)
    out["annotations"].update(a6["annotations"])
    out["asm"] = a6["asm"]
    out["views"] = {vid: {"at": r.get("at"), "scale": r.get("scale"), "c2": r.get("c2")} for vid, r in vres.items()
                    if r and not r.get("error")}
    return out


def drawing_balloons(project: dict, drawing=None, sheet=None, view=None) -> dict:
    """Auto-balloon (6C): new balloons for every component drawn in `view` that has none there yet."""
    from .drawing import asm as dasm, model as dm
    d, s = dm.find(project, drawing, sheet)
    ctx = {}
    vres = drawing_views(project, d.get("id"), s.get("id"), [view] if view else None, _ctx=ctx)["views"]
    obstacles = []     # 8D: dimensions, callouts, notes, the parts list and earlier balloons stay clear of the new ones
    if s.get("annotations"):
        try:
            obstacles = [r["bbox"] for r in drawing_annotations(project, d.get("id"), s.get("id"), asm=True)["annotations"].values() if r.get("bbox")]
        except Exception:  # noqa: BLE001
            obstacles = []
    with GEOM_LOCK:
        info = dasm.auto_balloons(project, d, s, view, vres, ctx["state"], ctx["values"], obstacles)
        parts = dasm.parts(project, ctx["state"], ctx["values"])
    return {"balloons": info, "items": parts["items"]}


def _sheet_render(project, d, s, scale="paper"):
    """(render items, w, h, dxf factor) of one sheet."""
    from .drawing import export as dexp, model as dm
    frame = drawing_sheet(project, d.get("id"), s.get("id"))
    res = drawing_views(project, d.get("id"), s.get("id"))["views"]
    items = dexp.render_list(frame, res)
    if s.get("annotations") or s.get("views"):   # 6B: dimensions, centre marks, callouts, notes
        from .drawing import annotate
        items += annotate.render_items(drawing_annotations(project, d.get("id"), s.get("id"), vres=res))
    factor = 1.0
    if scale == "model":
        vmap = dm.views_by_id(s)
        base = next((v for v in s.get("views") or [] if (v.get("kind") or "base") == "base"), None)
        factor = 1.0 / (dm.scale_of(base, vmap) if base else 1.0)
    return items, frame["w"], frame["h"], factor


def _render_one(dexp, fmt, items, w, h, factor, title, dpi):
    if fmt == "pdf":
        return dexp.to_pdf(items, w, h, title)
    if fmt == "png":
        return dexp.to_png(items, w, h, dpi)
    if fmt == "svg":
        return dexp.to_svg(items, w, h)
    if fmt == "dxf":
        return dexp.to_dxf(items, w, h, factor)
    raise ValueError(f"Unsupported drawing format {fmt}")


def drawing_export(project: dict, fmt: str, drawing=None, sheet=None, scale="paper", dpi=150) -> tuple:
    """(bytes, file name) of one sheet as pdf | dxf | svg | png. 6D: `sheet="all"` = every sheet of the drawing: one
    multi-page PDF (page k = sheet k at its own size), or a zip with one file per sheet for the other formats."""
    from .drawing import export as dexp, model as dm, sheets as dsh
    d, s = dm.find(project, drawing, None if sheet == "all" else sheet)
    fmt = (fmt or "pdf").lower().lstrip(".")
    if fmt not in ("pdf", "dxf", "svg", "png"):
        raise ValueError(f"Unsupported drawing format {fmt}")
    nm = _safe_name(f"{project.get('name') or 'drawing'} - {d.get('name') or d.get('id')}")
    nm = nm.encode("ascii", "ignore").decode() or "drawing"   # HTTP header safe
    if sheet == "all":
        pages = [(sh, *_sheet_render(project, d, sh, scale)) for sh in d.get("sheets") or []]
        if fmt == "pdf":
            return dexp.to_pdf_pages([(it, w, h) for _sh, it, w, h, _f in pages], d.get("name") or "Drawing"), f"{nm}.pdf"
        import io, zipfile
        buf = io.BytesIO()
        with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
            for k, (sh, it, w, h, f) in enumerate(pages):
                part = (_safe_name(dsh.sheet_name(d, sh)).encode("ascii", "ignore").decode() or f"sheet{k + 1}")
                z.writestr(f"{nm} - {k + 1} {part}.{fmt}", _render_one(dexp, fmt, it, w, h, f, d.get("name") or "Drawing", dpi))
        return buf.getvalue(), f"{nm}.zip"
    items, w, h, factor = _sheet_render(project, d, s, scale)
    if len(d.get("sheets") or []) > 1:
        nm += f" - {s.get('id')}"
    return _render_one(dexp, fmt, items, w, h, factor, d.get("name") or "Drawing", dpi), f"{nm}.{fmt}"


def drawing_sheet_op(project: dict, drawing: str, op: str, args: dict | None = None) -> dict:
    """6D sheet edits (cad/drawing/sheets.py) on a drawing: op add | delete | rename | move | resize | transfer.
    Returns {drawing: the edited drawing dict, result}. The project passed in is not changed."""
    import copy
    from .drawing import model as dm, sheets as dsh
    a = args or {}
    d, _s = dm.find(project, drawing, None)
    d = copy.deepcopy(d)
    out = None
    if op == "add":
        out = {"sheet": dsh.add_sheet(d, a.get("size"), a.get("orientation"), a.get("name"), a.get("index"))["id"]}
    elif op == "delete":
        dsh.delete_sheet(d, a["sheet"])
    elif op == "rename":
        dsh.rename_sheet(d, a["sheet"], a.get("name"))
    elif op == "move":
        dsh.move_sheet(d, a["sheet"], a.get("index", 0))
    elif op == "resize":
        tmp = dict(project)
        tmp["drawings"] = [d if x.get("id") == d.get("id") else x for x in dm.drawings_of(project)]
        res = drawing_views(tmp, d["id"], a["sheet"])["views"]
        bb = {vid: r["bbox"] for vid, r in res.items() if r and r.get("bbox")}
        out = {"moved": dsh.resize_sheet(d, a["sheet"], a.get("size"), a.get("orientation"), bb)}
    elif op == "transfer":
        to, new = a["to"], None
        if to == "new":      # a new sheet like the source sheet
            src = dsh.sheet_of(d, a["sheet"])
            new = dsh.add_sheet(d, src.get("size"), src.get("orientation"))["id"]
            to = new
        out = dsh.transfer_view(d, a["sheet"], to, a["view"], bool(a.get("copy")))
        if new:
            out["sheet"] = new
    else:
        raise ValueError(f"Unknown sheet operation '{op}'")
    return {"drawing": d, "result": out}


# ------------------------------------------------------------------ strength check (Stage 7, cad/sim/)
def sim_job(project: dict, sim=None, level=None, size=None, orient=False) -> dict:
    """Solver job of a load case (`sim` = id / name of a `simulations` entry, or the entry itself): the model is
    rebuilt (cache hits) and the faces resolved under GEOM_LOCK; meshing / solving happen later in the worker."""
    from .sim import check_deps, loads as sl
    check_deps()
    s = sim if isinstance(sim, dict) else sl.find(project, sim)
    with GEOM_LOCK:
        state, _statuses, values, _e = rebuild(project)
        return sl.prepare(project, s, state, values, level, size, orient)


def sim_run(project: dict, sim=None, level=None, size=None, limit=None, wait=False, peek=False) -> dict:
    """Start a load case: {id, status, progress, message, ...} (+ result when cached / wait). `peek`: cached result
    or {status: "none"}, never a run."""
    from .sim import worker
    job = sim_job(project, sim, level, size)
    rec = worker.start(job, limit, wait, peek)
    if rec["id"] is None:
        return {k: v for k, v in rec.items() if k != "t0"}
    return worker.status(rec["id"])


def sim_orient(project: dict, sim=None, level=None, size=None, limit=None, wait=False) -> dict:
    """"Try orientations" (7B): the load case run for the PRINT tab's candidate orientations of its body. Same job protocol as
    sim_run; the result is {orient: True, options: [{rot, layer, sf, maxLoad, deflection, mode, fits, support, current, rank}...
    best first], best, current, printKey} (writing `options[i].rot` to `print.bodies[printKey].rot` applies one)."""
    from .sim import worker
    job = sim_job(project, sim, level, size, orient=True)
    rec = worker.start(job, limit, wait)
    return worker.status(rec["id"])


def sim_sweep(project: dict, sim=None, param=None, vfrom=None, vto=None, steps=6, level=None, size=None, limit=None, wait=False,
              confirm=True, metric="sf", target=None) -> dict:
    """Parameter sweep (7C): the load case run for `steps` values of project parameter `param` between `vfrom` and `vto`
    (one job: progress per step, Cancel; the project passed in is never changed, every step uses a copy). The status record
    carries `points` as they finish; the result is {sweep: True, points, threshold, text, ...} (cad/sim/sweep.py)."""
    import copy
    from .sim import SimError, check_deps, loads as sl, sweep as sw, worker
    check_deps()
    s = sim if isinstance(sim, dict) else sl.find(project, sim)
    params = project.get("parameters") or {}
    if param not in params:
        raise SimError(f"Unknown parameter '{param}' (have: {', '.join(params) or 'none'})")
    vals = sw.values_of(vfrom, vto, steps)

    def make_job(v):
        q = copy.deepcopy(project)
        q["parameters"][param] = dict(q["parameters"][param], expr=f"{v:.10g}")
        return sim_job(q, s, level or "draft", size)
    spec = {"sim": s.get("id"), "param": param, "values": vals, "confirm": bool(confirm), "level": level or "draft",
            "metric": metric or "sf", "target": target}
    rec = worker.start_sweep(spec, make_job, limit, wait)
    return worker.status(rec["id"])


def sim_report(project: dict, sim=None, level=None, size=None, field=None, limit=None) -> tuple:
    """(PDF bytes, file name) of the one-page report of a load case: runs it (a cached result is used as it is)."""
    from .sim import SimError, loads as sl, report, worker
    s = sim if isinstance(sim, dict) else sl.find(project, sim)
    job = sim_job(project, s, level, size)
    rec = worker.start(job, limit, wait=True)
    st = worker.status(rec["id"])
    if st["status"] != "done":
        raise SimError(st.get("error") or st.get("message") or "The check did not finish")
    pdf = report.build_pdf(project, s, st["result"], field=field)
    nm = (_safe_name(f"{project.get('name') or 'part'} - {s.get('name') or s.get('id')} strength").encode("ascii", "ignore").decode()
          or "strength check")
    return pdf, f"{nm}.pdf"


def sim_materials(project: dict | None = None) -> dict:
    """Material table for the load case dialog: typical values + the project's overrides (`project["materials"]`)."""
    from .sim import materials
    return {"materials": materials.public_table(project), "infillPatterns": sorted(materials.INFILL_EXPONENT)}


def sim_status(job_id: str, full=True) -> dict:
    from .sim import worker
    return worker.status(job_id, full)


def sim_cancel(job_id: str) -> dict:
    from .sim import worker
    return worker.cancel(job_id)
