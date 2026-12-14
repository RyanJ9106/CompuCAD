"""Parametric feature-history rebuild engine (the 'timeline').

A project is a JSON document (see PROJECT_FORMAT.md). `rebuild(project)` replays each
feature in order on top of OpenCascade via CadQuery and returns a `State` plus a
status for every feature. Results are cached per cumulative feature hash so editing
the last feature (or previewing a new one) only recomputes from that point on.

Layout: the shared kernel lives in `cad/core/` (state, boolean ops, references, profiles,
analysis) and every tool family has its own module in `cad/features/` exporting
`HANDLERS = {feature type: handler}`. This module only merges those into `HANDLERS` and runs
`rebuild()`. It re-exports the names that used to be defined here, so
`from cad.model import rebuild, body_stats, resolve_edges, State, ...` keeps working.
"""
from __future__ import annotations

import hashlib
import json
import re
import math  # noqa: F401  (re-export: model.py used to import these at module level)
import traceback
from collections import OrderedDict

import cadquery as cq  # noqa: F401
import numpy as np  # noqa: F401
from OCP.BRepAdaptor import BRepAdaptor_Curve  # noqa: F401
from OCP.BRepExtrema import BRepExtrema_DistShapeShape  # noqa: F401

from .params import resolve_parameters

# --------------------------------------------------------------------------- re-exports
# (public API used by cadctl.py, cad/service.py, cad/server.py, tests and audit scripts)
from .assembly import linked as _linked  # Stage 5C
from .core import assembly, naming
from .core.analysis import MATERIALS, _com, body_stats, interference  # noqa: F401
from .core.geom import _extrude_face  # noqa: F401
from .core.ops import (  # noqa: F401
    _bbox_overlap, _checked_boolean, _clean_result, _fuse_all, _single, _touches, _validate_result, apply_operation,
    enforce_body_invariants,
)
from .core.profiles import _faces_from_profiles, _profile_faces_with_normals  # noqa: F401
from .core.refs import (  # noqa: F401
    _axis_from_spec, _candidate_bodies, _default_xdir, _edge_mid, _face_axis, _reattach_face_plane,
    _sketch_plane_from_feature, resolve_edges, resolve_faces, resolve_plane,
)
from .core.state import (  # noqa: F401
    Ctx, FeatureError, State, _model_size, _solids, feature_label, friendly_error, require_positive, require_selection,
)
from .features import (
    construct, extrude, fillet_chamfer, hole, loft, misc, pattern_mirror_move, press_pull_delete, primitives,
    revolve, rib, shell_draft, sketch, split_scale_combine, sweep, thread_coil,
)
from .features import split_face, thicken  # 2F
from .assembly import joints  # 5A: joint_origin timeline feature
from .features.construct import f_axis, f_plane  # noqa: F401
from .features.extrude import _cut_beyond_plane, f_extrude  # noqa: F401
from .features.fillet_chamfer import f_chamfer, f_fillet  # noqa: F401
from .features.hole import HOLE_TABLE, f_hole  # noqa: F401
from .features.loft import f_loft  # noqa: F401
from .features.misc import f_import, f_remove, f_script, f_text  # noqa: F401
from .features.pattern_mirror_move import (  # noqa: F401
    _apply_transform, _pattern, _transforms_circ, _transforms_rect, f_mirror, f_move, f_pattern_circ, f_pattern_rect,
)
from .features.press_pull_delete import f_delete_face, f_press_pull  # noqa: F401
from .features.pmm_delta import record as _record_delta  # 3B: fillet / chamfer / ... deltas for patterns
from .features.primitives import f_primitive  # noqa: F401
from .features.revolve import f_revolve  # noqa: F401
from .features.rib import f_rib  # noqa: F401
from .features.shell_draft import f_draft, f_shell  # noqa: F401
from .features.sketch import f_sketch  # noqa: F401
from .features.split_scale_combine import f_combine, f_scale, f_split_body  # noqa: F401
from .features.sweep import f_sweep  # noqa: F401
from .features.thread_coil import _orient_z, _thread_teeth, f_coil, f_thread  # noqa: F401
from .params import evaluate  # noqa: F401
from .sketchgeo import NAMED_PLANES, Plane, compute_regions, select_regions, sketch_edges  # noqa: F401
from .solver import solve_sketch  # noqa: F401
from .tessellate import face_info  # noqa: F401

# --------------------------------------------------------------------------- data

NON_GEOMETRIC_KEYS = {"name", "visible", "color", "collapsed", "comment"}

_CACHE: "OrderedDict[str, tuple]" = OrderedDict()
_CACHE_MAX = 300

# --------------------------------------------------------------------------- registry

_FEATURE_MODULES = (
    sketch, extrude, revolve, sweep, loft, rib, hole, thread_coil, fillet_chamfer, shell_draft,
    split_scale_combine, press_pull_delete, pattern_mirror_move, construct, primitives, misc,
    split_face, thicken, joints,
)


def _build_handlers():
    out = {}
    for mod in _FEATURE_MODULES:
        for ftype, fn in mod.HANDLERS.items():
            if ftype in out and out[ftype] is not fn:
                raise RuntimeError(f"Feature type '{ftype}' registered twice ({mod.__name__})")
            out[ftype] = fn
    return out


HANDLERS = _build_handlers()


# --------------------------------------------------------------------------- rebuild

_IDENT = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")


def _feature_hash(prev, f, values=None):
    """Cache key of feature f after the chain `prev`: its geometric keys plus the values of the parameters its
    expressions name (a script sees them all), so adding or editing a parameter only re-runs the features that
    use it (and those after them)."""
    g = {k: v for k, v in f.items() if k not in NON_GEOMETRIC_KEYS and not k.startswith("_")}
    txt = json.dumps(g, sort_keys=True, default=str)
    if values:
        if f.get("type") == "script":
            used = dict(values)
        else:
            used = {k: values[k] for k in set(_IDENT.findall(txt)) if k in values}
        if used:
            txt += json.dumps(used, sort_keys=True, default=str)
    return hashlib.sha1((prev + txt).encode()).hexdigest()


def _name_faces(before, work, f):
    """Stage 3 face naming: tag the faces of every body this feature created or changed (core/naming.py).
    A naming failure never fails the feature: the faces get plain index names instead."""
    try:
        naming.propagate(before.bodies, work, f)
    except Exception:  # noqa: BLE001
        work.naming_error = traceback.format_exc(limit=-4)
        fid = str(f.get("id") or "f")
        for b in work.bodies:
            if naming.body_tags(b) is None and b.get("shape") is not None:
                naming.set_body_tags(b, [(f"{fid}/f{i + 1}",) for i in range(len(naming.faces_of(b["shape"])))])
    work.naming_src = []


def rebuild(project: dict, upto: int | None = None):
    """Replay the feature list. Returns (state, feature_statuses, param_values, param_errors)."""
    values, perrs = resolve_parameters(project.get("parameters", {}))
    ctx = Ctx(values)
    state = State()
    h = "rebuild-2"   # parameter values enter per feature (_feature_hash)
    feats = project.get("features", [])
    rollback = project.get("rollback")
    if upto is not None:
        rollback = upto if rollback is None else min(rollback, upto)
    statuses = []
    asm = assembly.begin(project, values)   # Stage 5.0 components (None without: nothing changes)
    # the per-feature component bookkeeping runs on an empty context without components (all root: same results,
    # same cached states, so a first component added later reuses the cache up to the first feature it affects)
    actx = asm if asm is not None else assembly.Assembly.empty()
    for i, f in enumerate(feats):
        fid = f.get("id") or f"f{i}"
        f.setdefault("id", fid)
        if rollback is not None and i >= rollback:
            statuses.append({"id": fid, "status": "rolledback"})
            continue
        if f.get("suppressed"):
            statuses.append({"id": fid, "status": "suppressed"})
            continue
        h = _feature_hash(h, f, values)
        salt = actx.feature_salt(state, f)
        if salt:
            h = hashlib.sha1((h + salt).encode()).hexdigest()
        if h in _CACHE:
            _CACHE.move_to_end(h)
            cached_state, st = _CACHE[h]
            state = cached_state.copy()
            statuses.append(dict(st))
            continue
        work = state.copy()
        work.cur_hash = h
        handler = HANDLERS.get(f.get("type"))
        st = {"id": fid, "status": "ok"}
        cacheable = True
        work.feature = f
        work.feature_list = feats  # earlier feature dicts (pattern "Adjust" re-runs a patterned feature)
        naming.begin_feature(work)
        assembly.begin_feature(work, actx, f)
        try:
            if handler is None:
                raise FeatureError(f"Unknown feature type '{f.get('type')}'")
            handler(work, ctx, f)
            # F1 invariant: every body this feature created / changed holds one valid solid with volume > 0
            enforce_body_invariants(work, feature_label(f.get("type")))
            assembly.end_feature(actx, state, work, f)
            _name_faces(state, work, f)
            _record_delta(state, work, f)
            work.feature = None
            state = work
            if work.warnings:
                st["status"] = "warning"
                st["message"] = "; ".join(dict.fromkeys(str(w) for w in work.warnings))
                work.warnings = []
            if getattr(work, "lost", None):  # lost reference items (core/refs.py)
                st["lost"] = work.lost
                del work.lost
            if getattr(work, "refound", None):  # references found by face name after their geometry moved
                st["refound"] = work.refound
                n = sum(len(v) for v in work.refound.values())
                st["info"] = (f"{n} reference{'s' if n > 1 else ''} followed {'their faces' if n > 1 else 'its face'} "
                              f"by name after the geometry moved")
                del work.refound
            if getattr(work, "status_info", None):  # extra status keys a handler reports (e.g. participants)
                st.update(work.status_info)
                del work.status_info
            if getattr(work, "participants", None) is not None:  # bodies the feature worked on (F5 participants box)
                st["participants"] = list(work.participants)
                del work.participants
        except Exception as exc:  # noqa: BLE001
            raw = str(exc) or exc.__class__.__name__
            if isinstance(exc, FeatureError):
                msg = raw
            elif f.get("type") == "script":
                msg = f"Script failed: {exc.__class__.__name__}: {raw.strip().splitlines()[0] if raw.strip() else ''}"
            else:
                msg = friendly_error(f.get("type"), exc)
            st = {"id": fid, "status": "error", "message": msg}
            if getattr(exc, "lost", None):
                st["lost"] = exc.lost
            if getattr(exc, "badEdges", None):  # failing edges / corners (fillet, chamfer): drawn red
                st["badEdges"] = exc.badEdges
            if not isinstance(exc, (FeatureError,)):
                # the raw error text and the innermost frames, for the details view / bug reports
                st["trace"] = traceback.format_exc(limit=-6)
                cacheable = f.get("type") != "script" and "Selector" not in raw and "pyparsing" not in raw and "callback" not in raw
        naming.end_feature()
        assembly.end()
        statuses.append(st)
        if cacheable:
            _CACHE[h] = (state.copy(), st)
        if len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
    if asm is not None and _linked.derived(asm.comps):   # Stage 5C: linked components + instances (after the timeline)
        _linked.finish(project, state, values, asm)
    return state, statuses, values, perrs
