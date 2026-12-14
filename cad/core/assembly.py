"""Components (Stage 5.0): which component every body belongs to, and where each component is placed.

Project format (all optional; a file without `components` is one implicit root component with an identity
placement and behaves exactly as before):

    "components": {"c1": {"name": "Lid", "bodies": ["ex1"], "grounded": false,
                          "position": {"t": [x, y, z], "r": [rx, ry, rz]},   # deg about X, Y, Z in turn
                          "color": "#7aa", "visible": true}},
    "activeComponent": "c1",
    features: {..., "component": "c1"}

Rules
- Every component is modelled in its own frame: the timeline builds bodies exactly as without components.
  The placement (a 4x4 matrix, `placements()`) is applied afterwards to display, picking, interference and
  export, never to the model geometry. References stored in features are therefore in the frame of the
  component they point at (the client converts picks with `toComponentFrame`, web/js/selection.js).
- Body -> component (`comp_of`): the component whose `bodies` list names the body wins; else the component
  recorded on the body during the rebuild (`body["comp"]`): bodies made by a feature join that feature's
  component, split pieces `<id>.k` inherit their parent's. Anything else is in the root component (ROOT).
- A feature's component (`feature_component`): its `component` key, else the component of the geometry it
  references (faces / edges matched by core/refs.py, sketches / planes / axes / points of earlier features),
  else the single component of the bodies it changed. A join / cut / intersect without `targets` only
  touches bodies of that component (`scope`).
- v1 rule: a feature may use the geometry of one component only. When its references span two components and
  one of them is placed (not identity), the feature errors "reference is in another component".

Joints (Stage 5A) hook in at `placements(..., solver=...)`: a solver returns {cid: 4x4} for the components it
drives; the captured `position` is used for the rest.
"""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np

ROOT = ""   # id of the implicit root component (never stored in a file)

_CUR = {"state": None}   # the state of the feature being rebuilt (note_body records references on it)


# --------------------------------------------------------------------------- project access

def components_of(project) -> dict:
    """{cid: component dict} of a project ({} = no components: the implicit root only)."""
    comps = project.get("components") if isinstance(project, dict) else None
    return {str(k): v for k, v in comps.items() if isinstance(v, dict)} if isinstance(comps, dict) else {}


def explicit_members(comps) -> dict:
    """{body id: cid} from the components' `bodies` lists (the first component listing a body wins)."""
    out = {}
    for cid, c in comps.items():
        for bid in c.get("bodies") or []:
            out.setdefault(str(bid), cid)
    return out


# --------------------------------------------------------------------------- matrices

def _num(v, values=None):
    if isinstance(v, (int, float)):
        return float(v)
    if v is None or v == "":
        return 0.0
    from ..params import evaluate
    return float(evaluate(v, values or {}))


def rot_xyz(r) -> np.ndarray:
    """3x3 rotation for angles [rx, ry, rz] (deg) applied about world X, then Y, then Z (= Rz @ Ry @ Rx)."""
    ax, ay, az = (math.radians(float(a)) for a in r)
    cx, sx, cy, sy, cz, sz = math.cos(ax), math.sin(ax), math.cos(ay), math.sin(ay), math.cos(az), math.sin(az)
    Rx = np.array([[1, 0, 0], [0, cx, -sx], [0, sx, cx]])
    Ry = np.array([[cy, 0, sy], [0, 1, 0], [-sy, 0, cy]])
    Rz = np.array([[cz, -sz, 0], [sz, cz, 0], [0, 0, 1]])
    return Rz @ Ry @ Rx


def position_matrix(pos, values=None) -> np.ndarray:
    """4x4 placement of a component `position` {t, r}: rotate about the component's own origin, then translate."""
    M = np.eye(4)
    if not isinstance(pos, dict):
        return M
    t = pos.get("t") or [0, 0, 0]
    r = pos.get("r") or [0, 0, 0]
    M[:3, :3] = rot_xyz([_num(a, values) for a in r])
    M[:3, 3] = [_num(a, values) for a in t]
    return M


def is_identity(M, tol=1e-9) -> bool:
    return M is None or bool(np.allclose(np.asarray(M, float), np.eye(4), atol=tol))


def invert(M) -> np.ndarray:
    """Inverse of a rigid placement."""
    M = np.asarray(M, float)
    R, t = M[:3, :3], M[:3, 3]
    out = np.eye(4)
    out[:3, :3] = R.T
    out[:3, 3] = -R.T @ t
    return out


def apply_point(M, p):
    return (np.asarray(M, float) @ np.r_[np.asarray(p, float), 1.0])[:3]


def apply_dir(M, d):
    return np.asarray(M, float)[:3, :3] @ np.asarray(d, float)


def flat(M) -> list:
    """16 floats, row-major (the payload / client format)."""
    return [float(round(x, 12)) for x in np.asarray(M, float).reshape(-1)]


def to_location(M):
    import cadquery as cq
    from OCP.gp import gp_Trsf
    M = np.asarray(M, float)
    tr = gp_Trsf()
    tr.SetValues(*[float(M[i, j]) for i in range(3) for j in range(4)])
    return cq.Location(tr)


def placed_shape(shape, M):
    """`shape` moved by placement M (the model geometry itself never moves)."""
    if is_identity(M):
        return shape
    return shape.moved(to_location(M))


def placements(project, values=None, state=None, solver=None) -> dict:
    """{cid: 4x4 np.ndarray} for every component of the project (the root is always identity and not listed).

    Today a component sits at its captured `position`. `solver(project, values, state)` (Stage 5A joints) may
    return {cid: 4x4} for the components it drives; those replace the captured position."""
    comps = components_of(project)
    out = {cid: position_matrix(c.get("position"), values) for cid, c in comps.items()}
    if solver is None and state is not None and comps and (project.get("joints") or project.get("rigidGroups")):
        from ..assembly import joints as _joints   # Stage 5A
        solver = _joints.solver
    if solver is not None:
        for cid, M in (solver(project, values, state) or {}).items():
            if cid in out:
                out[cid] = np.asarray(M, float)
    return out


# --------------------------------------------------------------------------- body / feature membership

def comp_of(asm, b) -> str:
    """Component id of a state body dict (ROOT when none)."""
    if asm is None or b is None:
        return ROOT
    bid = b.get("id")
    cid = asm.members.get(bid)
    if cid is not None:
        return cid
    cid = b.get("comp")
    return cid if cid in asm.comps else ROOT


def body_components(project, state) -> dict:
    """{body id: cid} for every body of `state` that is not in the root component."""
    comps = components_of(project)
    if not comps:
        return {}
    asm = Assembly(project, {})
    out = {}
    for b in state.bodies:
        c = comp_of(asm, b)
        if c:
            out[b["id"]] = c
    return out


class Assembly:
    """Per-rebuild component context (None when the project has no components: nothing changes)."""

    def __init__(self, project, values):
        self.comps = components_of(project)
        self.members = explicit_members(self.comps)
        try:
            mats = placements(project, values)
        except Exception:  # noqa: BLE001  (a bad position expression: treat as placed, never crash the rebuild)
            mats = {cid: None for cid in self.comps}
        self.placed = {cid for cid, M in mats.items() if M is None or not is_identity(M)}
        if project.get("joints") or project.get("rigidGroups"):   # Stage 5A: components joints may move
            from ..assembly import joints as _joints
            self.placed |= _joints.driven_components(project)

    @classmethod
    def empty(cls):
        """The context of a project without components (everything in the root): rebuild() keeps the same
        per-feature bookkeeping (state.feat_comp) as with components, so cached states fit both."""
        a = cls.__new__(cls)
        a.comps, a.members, a.placed = {}, {}, set()
        return a

    def salt(self) -> str:
        """Whole-project form of feature_salt (kept for callers outside rebuild)."""
        data = {"m": {cid: sorted(str(b) for b in (c.get("bodies") or [])) for cid, c in self.comps.items()},
                "p": sorted(self.placed)}
        return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def feature_salt(self, state, f) -> str:
        """Part of the rebuild cache hash of feature `f` run on `state`: what of the components can change its
        result: the component of every body that exists before it (scoping, the components of new / split bodies,
        joint origins), its own component, and which of the components involved are placed (the cross-component
        rule). Exact positions do not count (moving a placed component never rebuilds), and neither do
        components of bodies made later: inserting a component (a hinge preset moving the lid into its own) only
        re-runs the features from the first one that sees a changed body. "" when everything is in the root
        (the same hash as a project without components)."""
        if not self.comps:
            return ""
        bodies = {b["id"]: c for b in state.bodies for c in [comp_of(self, b)] if c}
        own = _explicit(self, f)
        used = set(bodies.values()) | {c for c in (getattr(state, "feat_comp", {}) or {}).values() if c}
        if own:
            used.add(own)
        if not bodies and not own and not (used & self.placed):
            return ""
        data = {"b": bodies, "o": own, "p": sorted(used & self.placed)}
        return hashlib.sha1(json.dumps(data, sort_keys=True).encode()).hexdigest()

    def name(self, cid):
        return (self.comps.get(cid) or {}).get("name") or (cid or "Root")


def begin(project, values):
    """rebuild(): the assembly context, or None for a project without components."""
    return Assembly(project, values) if components_of(project) else None


def _refs_to_features(f):
    """Ids of earlier features a feature dict points at (sketches, construction planes / axes / points, picked
    features)."""
    out = []

    def walk(v, parent_key=None):
        if isinstance(v, dict):
            kind = v.get("ref") or v.get("kind")
            if kind in ("plane", "cpoint", "joint_origin") and isinstance(v.get("id"), str):
                out.append(v["id"])
            for k, x in v.items():
                if k in ("sketch", "axis") and isinstance(x, str):
                    out.append(x)
                elif k == "features" and isinstance(x, list):
                    out.extend(s for s in x if isinstance(s, str))
                else:
                    walk(x, k)
        elif isinstance(v, list):
            for x in v:
                walk(x, parent_key)

    walk({k: v for k, v in f.items() if k not in ("id", "name", "type", "component")})
    return out


def begin_feature(state, asm, f):
    """rebuild(): feature `f` starts on `state` (sets state.asm and the references noted so far)."""
    state.asm = asm
    state.asm_refs = []
    _CUR["state"] = state if asm is not None else None
    if asm is None:
        return
    fc = getattr(state, "feat_comp", {}) or {}
    for fid in _refs_to_features(f):
        if fid in fc:
            state.asm_refs.append(fc[fid])


def end():
    _CUR["state"] = None


def note_body(b):
    """core/refs.py: a reference of the running feature resolved on body `b`."""
    st = _CUR["state"]
    if st is None or not isinstance(b, dict) or b.get("id") is None:
        return
    asm = getattr(st, "asm", None)
    if asm is None:
        return
    st.asm_refs.append(comp_of(asm, b))


def _explicit(asm, f):
    c = f.get("component") if isinstance(f, dict) else None
    if c is None or c == "":
        return None
    return c if c in asm.comps else ROOT


def feature_component(state):
    """Component of the running feature: its `component`, else that of its references (None = unknown)."""
    asm = getattr(state, "asm", None)
    if asm is None:
        return None
    c = _explicit(asm, getattr(state, "feature", None))
    if c is not None:
        return c
    refs = getattr(state, "asm_refs", None) or []
    return refs[0] if refs else None


def scope(state, bodies):
    """Bodies a join / cut / intersect without `targets` may touch: those of the feature's component."""
    c = feature_component(state)
    if c is None:
        return bodies
    asm = state.asm
    return [b for b in bodies if comp_of(asm, b) == c]


def end_feature(asm, before, work, f):
    """rebuild(), after a feature's handler: the one-component rule, components of new bodies, and the
    feature's component (work.feat_comp) for the features that use its sketch / plane later."""
    if asm is None:
        return
    from .state import FeatureError
    own = _explicit(asm, f)
    refs = list(dict.fromkeys(getattr(work, "asm_refs", None) or []))
    used = list(dict.fromkeys(([own] if own is not None else []) + refs))
    if len(used) > 1 and any(c in asm.placed for c in used):
        mine = used[0]
        other = next((c for c in used[1:] if c in asm.placed), None) or next(c for c in used[1:])
        if other == mine:
            other = used[1]
        raise FeatureError(f"Reference is in another component ({asm.name(other)}): a feature can only use the "
                           f"geometry of its own component ({asm.name(mine)})")
    eff = own if own is not None else (refs[0] if refs else None)
    old = {b["id"]: b for b in before.bodies}
    if eff is None:
        changed = {comp_of(asm, old[b["id"]]) for b in work.bodies
                   if b["id"] in old and b.get("key") != old[b["id"]].get("key")}
        if len(changed) == 1:
            eff = changed.pop()
    for b in work.bodies:
        if b["id"] in old:
            continue
        parent = b["id"].rsplit(".", 1)[0] if "." in b["id"] and b["id"].rsplit(".", 1)[1].isdigit() else None
        c = comp_of(asm, old[parent]) if parent in old else eff
        if c:
            b["comp"] = c
        else:
            b.pop("comp", None)
    if eff is not None:
        work.feat_comp = {**(getattr(work, "feat_comp", {}) or {}), str(f.get("id")): eff}
