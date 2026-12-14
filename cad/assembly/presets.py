"""Parts library (Stage 5E): presets dropped onto the model.

Preset files live in `library/**/*.preset.json` (user presets saved from a project in `library/user/`, not in git).
Every file has a `preset` block:

    "preset": {"id": "hinge_pip", "name": "Print-in-place hinge", "category": "Hinges",
               "kind": "macro" | "part",
               "anchor": "edge" | "face" | "hole" | "point",       # what the preset is dropped on
               "macro": "hinge_pip",                              # kind macro: the generator in MACROS
               "description": "...",
               "params": [{"name": "od", "label": "Knuckle diameter", "default": "6", "unit": "mm",
                           "min": 2, "hint": "..."}],
               # kind part (the rest of the file is an ordinary project): the joint origin feature the part is
               # attached by and the project parameters the dialog exposes
               "origin": {"kind": "joint_origin", "id": "jo1"} | {"kind": "point", "p": [0,0,0], "z": [0,0,-1]},
               "sizeFrom": "hole"}                                # part sized from the hole it is dropped into

Two kinds:
- macro: expands to ordinary timeline features on the bodies it is dropped on (print-in-place hinge, heat-set
  insert boss, lid lip + groove, snap-fit clip + catch). Moving macros (the hinge) also add a joint with limits.
- part: a separate part inserted as a linked component (Stage 5C, `source.file` = the preset file, `parameters`
  = the dialog values), attached by a rigid joint (screw / nut / washer / dowel into a hole) or a revolute one.

Everything an insertion adds carries `"preset": <group id>` (features, joints, components) and its parameters are
named `<group id>_<name>`; the project records the insertion in `presets: {gid: {preset, name, params, ...}}`, so
`remove_group` can take the preset out again and the dialog can show what was inserted.

Drop anchors (`drop`), in the component frame of the picked body (the client converts with toComponentFrame):
    {"kind": "edge", "body": id, "item": edge item}      {"kind": "face", "body": id, "item": face item,
    "point": [x, y, z] (clicked point)}                 {"kind": "point", "point": [x, y, z]}
"""
from __future__ import annotations

import copy
import json
import math
import re
from pathlib import Path

import numpy as np
from OCP.BRepAdaptor import BRepAdaptor_Curve, BRepAdaptor_Surface
from OCP.BRepExtrema import BRepExtrema_DistShapeShape
from OCP.GeomAbs import GeomAbs_Circle, GeomAbs_Cylinder, GeomAbs_Line, GeomAbs_Plane
from OCP.TopAbs import TopAbs_EDGE
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape
from OCP.TopoDS import TopoDS

from ..core import assembly, naming, refs
from ..data import iso_metric

ROOT = Path(__file__).resolve().parents[2]
LIBRARY = ROOT / "library"
USER_DIR = LIBRARY / "user"


class PresetError(Exception):
    """A preset can't be placed here (message shown to the user)."""


# --------------------------------------------------------------------------- library files

def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(p)


def _files():
    if not LIBRARY.exists():
        return []
    return sorted(LIBRARY.rglob("*.preset.json"))


def _read(p: Path) -> dict:
    data = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(data, dict) or not isinstance(data.get("preset"), dict):
        raise PresetError(f"{p.name} is not a preset file")
    return data


def list_presets() -> list:
    """[{id, name, category, kind, anchor, description, params, file, user}] of every preset file."""
    out = []
    for p in _files():
        try:
            data = _read(p)
        except Exception:  # noqa: BLE001  (a broken file is left out, never breaks the panel)
            continue
        pr = data["preset"]
        if pr.get("hidden"):
            continue   # a part only another preset inserts (pin hinge leaf / pin)
        out.append({"id": pr.get("id") or p.name[:-len(".preset.json")], "name": pr.get("name") or p.stem,
                    "category": pr.get("category") or ("My parts" if USER_DIR in p.parents else "Parts"),
                    "kind": pr.get("kind") or "part", "anchor": pr.get("anchor") or "face",
                    "description": pr.get("description") or "", "params": pr.get("params") or [],
                    "file": _rel(p), "user": USER_DIR in p.parents, "icon": pr.get("icon")})
    order = {"Hinges": 0, "Fasteners": 1, "Fastening": 1, "Enclosures": 2}
    out.sort(key=lambda r: (r["user"], order.get(r["category"], 5), r["category"], r["name"]))
    return out


def load_preset(pid) -> tuple:
    """(file path, data) of the preset with id / file `pid`."""
    for p in _files():
        if _rel(p) == pid or p.name == pid:
            return p, _read(p)
    for p in _files():
        try:
            data = _read(p)
        except Exception:  # noqa: BLE001
            continue
        if (data["preset"].get("id") or p.name[:-len(".preset.json")]) == pid:
            return p, data
    raise PresetError(f"Unknown preset '{pid}'")


# --------------------------------------------------------------------------- small helpers

def _xyz(p):
    return np.array([p.X(), p.Y(), p.Z()], float)


def _unit(v):
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    return v / n if n > 1e-12 else None


def _g(x, nd=6):
    """Number -> short JSON number (rounded)."""
    x = round(float(x), nd)
    if abs(x) < 10 ** -nd:
        x = 0.0
    return int(x) if x == int(x) else x


def _vec(v):
    return [_g(x) for x in v]


def _fmt(x):
    s = f"{float(x):.6g}"
    return s


def _comp_name(project, cid):
    if cid == assembly.ROOT:
        return "Root"
    return (assembly.components_of(project).get(cid) or {}).get("name") or cid


def _body_name(project, state, bid):
    ap = (project.get("bodies") or {}).get(bid) or {}
    b = next((x for x in state.bodies if x["id"] == bid), None)
    return ap.get("name") or (b or {}).get("name") or bid


def _edges_of(shape):
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape.wrapped, TopAbs_EDGE, m)
    return [TopoDS.Edge_s(m.FindKey(i)) for i in range(1, m.Extent() + 1)]


def face_item(b, face) -> dict:
    """Face item (refs format, with its Stage 3 name) of an OCCT face of body b (component frame)."""
    from ..tessellate import face_info
    w = getattr(face, "wrapped", face)
    info = face_info(w)
    it = {"p": _vec(info["p"]), "n": _vec(info.get("n") or [0, 0, 0]), "t": info["t"], "a": _g(info["a"]), "body": b["id"]}
    tags = naming.face_tags(b, w)
    if tags:
        it["tag"] = tags[0]
    if info.get("r") is not None:
        it["r"] = _g(info["r"])
    if info.get("axis") is not None:
        it["axis"] = _vec(info["axis"])
    return it


def edge_item(b, edge) -> dict:
    """Edge item (refs format with `ft` face names) of an OCCT edge of body b (component frame)."""
    from ..tessellate import edge_info
    faces = naming.faces_of(b["shape"])
    idx = naming.edge_face_index(b["shape"]).get(hash(edge), [])
    adj = [faces[i] for i in idx if faces[i] is not None]
    info = edge_info(edge, adj or None)
    it = {"m": _vec(info["m"]), "t": info["t"], "len": _g(info["len"]), "body": b["id"]}
    for k in ("dir", "f1", "f2"):
        if info.get(k) is not None:
            it[k] = _vec(info[k])
    if info.get("r") is not None:
        it["r"] = _g(info["r"])
    if isinstance(info.get("convex"), bool):
        it["convex"] = info["convex"]
    tags = naming.body_tags(b)
    if tags is not None and len(idx) == 2:
        ft = [tags[i][0] if i < len(tags) and tags[i] else None for i in idx]
        if all(isinstance(x, str) and x for x in ft):
            it["ft"] = ft
    return it


def _match_edge(state, drop):
    it = drop.get("item") if isinstance(drop.get("item"), dict) else None
    bid = drop.get("body") or (it or {}).get("body")
    bodies = [b for b in state.bodies if b["id"] == bid] or list(state.bodies)
    if it is None:
        raise PresetError("Drop the preset on an edge")
    ent, _why = refs._match_edge_item(dict(it, body=bid) if bid else it, bodies, {})
    if ent is None:
        raise PresetError("The edge was not found: drop the preset on an edge of the model")
    e = getattr(ent["e"], "wrapped", ent["e"])
    b = next(x for x in state.bodies if any(g.IsSame(e) for g in _edges_of(x["shape"])))
    return b, next(g for g in _edges_of(b["shape"]) if g.IsSame(e))


def _match_face(state, drop):
    it = drop.get("item") if isinstance(drop.get("item"), dict) else None
    bid = drop.get("body") or (it or {}).get("body")
    bodies = [b for b in state.bodies if b["id"] == bid] or list(state.bodies)
    if it is None:
        raise PresetError("Drop the preset on a face")
    ent, _why = refs._match_face_item(dict(it, body=bid) if bid else it, bodies, {})
    if ent is None:
        raise PresetError("The face was not found: drop the preset on a face of the model")
    f = getattr(ent["f"], "wrapped", ent["f"])
    b = next(x for x in state.bodies if any(g.IsSame(f) for g in naming.faces_of(x["shape"])))
    return b, next(g for g in naming.faces_of(b["shape"]) if g.IsSame(f))


def _adjacent_faces(b, edge):
    faces = naming.faces_of(b["shape"])
    return [faces[i] for i in naming.edge_face_index(b["shape"]).get(hash(edge), [])]


def _plane_normal(b, face, p=None):
    s = BRepAdaptor_Surface(face)
    if s.GetType() != GeomAbs_Plane:
        return None
    return _unit(naming.outward_normal(face, p))


def _model(project):
    from .. import model
    return model.rebuild(project)


def _new_gid(project, prefix):
    used = set((project.get("presets") or {}).keys()) | {str(f.get("id")) for f in project.get("features", [])}
    used |= set((project.get("parameters") or {}).keys())
    k = 1
    while any(u == f"{prefix}{k}" or u.startswith(f"{prefix}{k}_") for u in used):
        k += 1
    return f"{prefix}{k}"


def _params_of(data, values=None):
    """{name: expr} of a preset's parameters: defaults overridden by `values`."""
    out = {}
    for p in data["preset"].get("params") or []:
        out[p["name"]] = str(p.get("default", "0"))
    for k, v in (values or {}).items():
        if k in out and v not in (None, ""):
            out[k] = str(v)
    return out


def _eval_params(exprs, project=None):
    """{name: number} of preset parameter expressions (they may use the project's parameters)."""
    from ..params import resolve_parameters
    base = {k: v for k, v in ((project or {}).get("parameters") or {}).items()}
    pr = dict(base)
    for k, v in exprs.items():
        pr["__p_" + k] = {"expr": re.sub(r"\b(" + "|".join(map(re.escape, exprs)) + r")\b", lambda m: "__p_" + m.group(1), v)} if exprs else {"expr": v}
    vals, errs = resolve_parameters(pr)
    out = {}
    for k in exprs:
        if ("__p_" + k) in errs:
            raise PresetError(f"Parameter {k}: {errs['__p_' + k]}")
        out[k] = float(vals["__p_" + k])
    return out


def _add_params(project, gid, exprs, comments=None):
    """Write the preset parameters as project parameters `<gid>_<name>` (expressions renamed)."""
    names = list(exprs)
    params = project.setdefault("parameters", {})
    for k, v in exprs.items():
        e = re.sub(r"\b(" + "|".join(map(re.escape, names)) + r")\b", lambda m: f"{gid}_{m.group(1)}", str(v)) if names else str(v)
        params[f"{gid}_{k}"] = {"expr": e, "comment": (comments or {}).get(k, "")}


def _component_of_body(project, state, bid):
    return assembly.body_components(project, state).get(bid, assembly.ROOT)


def _placement(project, values, state, cid):
    if cid == assembly.ROOT:
        return np.eye(4)
    return np.asarray(assembly.placements(project, values, state).get(cid, np.eye(4)), float)


def _ensure_own_component(project, state, bid, name, gid, grounded=False):
    """The component of body `bid`; when it is the root (or shared with `share`), a new component for it."""
    comps = project.setdefault("components", {})
    k = 1
    while f"c{k}" in comps:
        k += 1
    cid = f"c{k}"
    for c in comps.values():   # the body leaves any explicit list it was in
        if isinstance(c, dict) and bid in (c.get("bodies") or []):
            c["bodies"] = [x for x in c["bodies"] if x != bid]
    comps[cid] = {"name": name, "bodies": [bid], "grounded": grounded, "position": {"t": [0, 0, 0], "r": [0, 0, 0]}, "preset": gid}
    return cid


# --------------------------------------------------------------------------- print-in-place hinge

def _frame_world(M, o, x, y, z):
    F = np.eye(4)
    F[:3, 0], F[:3, 1], F[:3, 2], F[:3, 3] = x, y, z, o
    return M @ F


def _hinge_find(project, state, values, drop, swap=None, _again=True):
    """The base part (body + edge + faces) and the lid part across the edge. Returns a dict with everything the
    hinge needs, in each part's component frame and in assembly coordinates."""
    b, e = _match_edge(state, drop)
    c = BRepAdaptor_Curve(e)
    if c.GetType() != GeomAbs_Line:
        raise PresetError("A hinge goes on a straight edge")
    adj = _adjacent_faces(b, e)
    if len(adj) != 2:
        raise PresetError("Drop the hinge on an outside edge between two flat faces")
    m = _xyz(c.Value((c.FirstParameter() + c.LastParameter()) / 2))
    normals = [_plane_normal(b, f, m) for f in adj]
    if any(n is None for n in normals):
        raise PresetError("Drop the hinge on an edge between two flat faces")
    if abs(float(normals[0] @ normals[1])) > 0.05:
        raise PresetError("The two faces at the edge must be square to each other (a box edge)")
    cid_b = _component_of_body(project, state, b["id"])
    mats = assembly.placements(project, values, state)
    Pb = np.eye(4) if cid_b == assembly.ROOT else np.asarray(mats.get(cid_b, np.eye(4)), float)
    bmap = assembly.body_components(project, state)
    d_local = _unit(_xyz(c.Line().Direction()))
    # the base edge's span along its direction (world, relative to its midpoint): a lid edge must overlap most of
    # it (a lid lying beside the box along the edge direction is not the lid of this edge)
    wd0 = Pb[:3, :3] @ d_local
    wm0 = (Pb @ np.r_[m, 1])[:3]
    b_span = sorted(float(((Pb @ np.r_[_xyz(c.Value(t)), 1])[:3] - wm0) @ wd0) for t in (c.FirstParameter(), c.LastParameter()))
    best = None
    # try both faces as the "top" (the lid sits on it) / "out" (the hinge sits outside it)
    for ti in (0, 1):
        n_top, n_out = normals[ti], normals[1 - ti]
        wt, wo = Pb[:3, :3] @ n_top, Pb[:3, :3] @ n_out
        wm, wd = (Pb @ np.r_[m, 1])[:3], Pb[:3, :3] @ d_local
        for ob in state.bodies:
            if ob["id"] == b["id"]:
                continue
            cid_o = bmap.get(ob["id"], assembly.ROOT)
            Po = np.eye(4) if cid_o == assembly.ROOT else np.asarray(mats.get(cid_o, np.eye(4)), float)
            for oe in _edges_of(ob["shape"]):
                oc = BRepAdaptor_Curve(oe)
                if oc.GetType() != GeomAbs_Line:
                    continue
                od = Po[:3, :3] @ _unit(_xyz(oc.Line().Direction()))
                if abs(abs(float(od @ wd)) - 1) > 1e-4:
                    continue
                om_l = _xyz(oc.Value((oc.FirstParameter() + oc.LastParameter()) / 2))
                om = (Po @ np.r_[om_l, 1])[:3]
                rel = om - wm
                rel_perp = rel - float(rel @ wd) * wd
                up = float(rel_perp @ wt)
                side = float(rel_perp @ wo)
                if not (-1e-6 <= up <= 3.0 and abs(side) <= 0.5):
                    continue
                o_span = sorted(float(((Po @ np.r_[_xyz(oc.Value(t)), 1])[:3] - wm) @ wd)
                                for t in (oc.FirstParameter(), oc.LastParameter()))
                overlap = min(b_span[1], o_span[1]) - max(b_span[0], o_span[0])
                if overlap < max(1.0, 0.6 * min(b_span[1] - b_span[0], o_span[1] - o_span[0])):
                    continue
                oadj = _adjacent_faces(ob, oe)
                if len(oadj) != 2:
                    continue
                on = [_plane_normal(ob, f, om_l) for f in oadj]
                if any(n is None for n in on):
                    continue
                won = [Po[:3, :3] @ n for n in on]
                k_out = next((k for k in (0, 1) if float(won[k] @ wo) > 0.999), None)
                k_bot = next((k for k in (0, 1) if float(won[k] @ wt) < -0.999), None)
                if k_out is None or k_bot is None or k_out == k_bot:
                    continue
                score = up + abs(side) + 1e-3 * abs(float(rel @ wd))
                if best is None or score < best["score"]:
                    best = {"score": score, "ti": ti, "lid": ob, "ledge": oe, "lout": oadj[k_out], "lbot": oadj[k_bot],
                            "cid_l": cid_o, "Pl": Po, "lm": om_l, "gap": up}
    if best is None:
        raise PresetError("No lid found at this edge: place the second part closed on the first, its hinge side flush "
                          "with this edge (a gap of up to 3 mm is fine)")
    out = {"base": b, "bedge": e, "bout": adj[1 - best["ti"]], "btop": adj[best["ti"]], "bm": m, "cid_b": cid_b, "Pb": Pb,
           "lid": best["lid"], "ledge": best["ledge"], "lout": best["lout"], "lbot": best["lbot"], "lm": best["lm"],
           "cid_l": best["cid_l"], "Pl": best["Pl"], "gap": best["gap"]}
    # the base is the part below (its "top" face looks up); `swap` forces the other way round
    wt = Pb[:3, :3] @ normals[best["ti"]]
    want_swap = bool(swap) if swap is not None else float(wt[2]) < -0.1
    if want_swap and _again:
        lid = best["lid"]
        return _hinge_find(project, state, values, {"kind": "edge", "body": lid["id"], "item": edge_item(lid, best["ledge"])},
                           swap=False, _again=False)
    return out


def _hinge_defaults(project, state, values, drop, data):
    h = _hinge_find(project, state, values, drop, (drop or {}).get("swap"))
    L = min(float(BRepAdaptorLen(h["bedge"])), float(BRepAdaptorLen(h["ledge"])))
    out = _params_of(data)
    out["L"] = _fmt(math.floor(L * 10 + 1e-6) / 10)
    info = {"base": h["base"]["id"], "lid": h["lid"]["id"], "baseName": _body_name(project, state, h["base"]["id"]),
            "lidName": _body_name(project, state, h["lid"]["id"]), "edgeLength": _g(L, 4), "lidGap": _g(h["gap"], 4)}
    return out, info


def BRepAdaptorLen(edge):
    from OCP.BRepGProp import BRepGProp
    from OCP.GProp import GProp_GProps
    pr = GProp_GProps()
    BRepGProp.LinearProperties_s(edge, pr)
    return pr.Mass()


def _hinge_check(v, n):
    R, g, s, pin, L = v["od"] / 2, v["gap"], v["standoff"], v["pin"], v["L"]
    if n < 2:
        raise PresetError("A hinge needs at least 2 knuckles")
    if g < 0.1:
        raise PresetError("Clearance must be at least 0.1 mm")
    if s < 0.2:
        raise PresetError("Standoff must be at least 0.2 mm (keeps the lid knuckle off the wall)")
    if pin <= 0 or pin / 2 - g + g * math.sqrt(2) >= R - 0.4:
        raise PresetError(f"Pin diameter must be smaller than the knuckle diameter (max about {_g(2 * (R - 0.4 - g * 0.42), 2)} mm)")
    kl = (L - (n - 1) * g) / n
    if kl < 2 * 0.3 * pin + 1.0:
        raise PresetError(f"Knuckles too short ({kl:.2f} mm): use fewer knuckles or a longer hinge")
    if L <= 0:
        raise PresetError("Hinge length must be positive")


def _hinge_expand(project, state, values, drop, data, exprs, opts):
    h = _hinge_find(project, state, values, drop, opts.get("swap"))
    n = int(opts.get("knuckles") or (data["preset"].get("knuckles") or 5))
    gid = opts["gid"]
    nums = _eval_params(exprs, project)
    _hinge_check(nums, n)
    G = lambda k: f"{gid}_{k}"   # noqa: E731
    b, lid = h["base"], h["lid"]
    proj = project
    created = []
    # components: the base stays where it is (root or its own); the lid needs a component of its own
    cid_b, cid_l = h["cid_b"], h["cid_l"]
    if cid_l == cid_b:
        cid_l = _ensure_own_component(proj, state, lid["id"], _body_name(project, state, lid["id"]), gid)
        created.append(cid_l)
        h["Pl"] = h["Pb"].copy()
        proj["components"][cid_l]["position"] = _position_of(h["Pb"])
    comps = proj.get("components") or {}
    gr = lambda c: c == assembly.ROOT or bool((comps.get(c) or {}).get("grounded"))   # noqa: E731
    if gr(cid_l) and gr(cid_b):
        raise PresetError(f"Both parts are grounded ({_comp_name(proj, cid_b)}, {_comp_name(proj, cid_l)}): unground the lid")
    # derived parameters
    extra = {"R": "od/2", "w": "od/2 + gap + standoff", "kl": f"(L - {n - 1}*gap)/{n}", "ph": "pin*0.3",
             "rs": "pin/2 - gap + gap*sqrt(2)",
             # the cradle left under the lid knuckle ends cz inside the axis plane: at least the clearance from the lid
             # web (which reaches the axis plane) and where it is still 1 mm thick
             "cz": "max(gap, (sqrt(2*(R + gap)*(R + gap) - (R*sqrt(2) - 1)*(R*sqrt(2) - 1)) - (R*sqrt(2) - 1))/2)"}
    allx = {**exprs, **extra}
    _add_params(proj, gid, allx, {"L": "hinge length", "od": "knuckle diameter", "pin": "cone pin diameter",
                                  "gap": "print clearance", "standoff": "axis distance from the wall beyond the knuckle"})
    v = _eval_params(allx, project)
    R, g, w, kl, ph = v["R"], v["gap"], v["w"], v["kl"], v["ph"]
    # ---- frames: base X = top x out, Y = top normal (up), Z = out
    n_top = _plane_normal(b, h["btop"], h["bm"])
    n_out = _plane_normal(b, h["bout"], h["bm"])
    X = _unit(np.cross(n_top, n_out))
    Pb, Pl = h["Pb"], h["Pl"]
    Fb_axis = _frame_world(Pb, h["bm"] + w * n_out, X, n_top, n_out)   # world frame of the hinge axis
    # lid edge frame as joints.resolve_origin builds it (edge_mid, Z = out face normal, X = xRef)
    Rl = Pl[:3, :3]
    Xl = Rl.T @ (Pb[:3, :3] @ X)
    nlo = _plane_normal(lid, h["lout"], h["lm"])
    Yl = np.cross(nlo, Xl)
    Fl_edge = _frame_world(Pl, h["lm"], Xl, Yl, nlo)
    off = np.linalg.inv(Fl_edge) @ Fb_axis[:, 3]
    dx, dy, dz = off[0], off[1], off[2] - w
    wl = w + dz
    if wl < R + g + 0.2:
        raise PresetError("The lid's hinge side is not flush with the base: move it so both back faces line up")
    # ---- print open and flat (option `flat`, default on): the axis drops below the rim to half the closed height,
    # so at 180 deg the lid's outer face lands in the plane of the base's bottom (both lie on the bed, printed in
    # place). drop = (base depth below the rim - lid top above the rim) / 2, measured now (parameter <gid>_drop).
    lg = -dy                                   # lid bottom above the base rim (the closed gap)
    ext_b = _extent_along(b["shape"], np.eye(4), h["bm"], n_top)
    ext_l = _extent_along(lid["shape"], np.linalg.inv(Pb) @ Pl, h["bm"], n_top)
    depth, top_l = -ext_b[0], ext_l[1]         # base bottom below the rim, lid top above the rim
    flat = opts.get("flat", True) is not False
    drop = (depth - top_l) / 2 if flat else 0.0
    if flat and drop < -1e-3:
        flat, drop = False, 0.0                # a lid deeper than the base can't lie flat beside it (try Swap)
    drop = max(drop, 0.0)
    t_lid = max(top_l - lg, 0.5)
    ta = min(t_lid, 2 * R)                     # how much of the lid's back the hanging web holds on to
    hang = flat and drop + lg > g + 0.05       # the lid web hangs down beside the base wall to the lowered axis
    feats = []
    if flat:
        _add_params(proj, gid, {"drop": _fmt(_g(drop, 4))},
                    {"drop": "hinge axis below the rim: (box depth - lid top above the rim)/2 lays the open lid flat"})
    dropx = G("drop") if flat else None
    bitem, litem = edge_item(b, h["bedge"]), edge_item(lid, h["ledge"])
    jb, jl = f"{gid}_jb", f"{gid}_jl"
    feats.append({"id": jb, "type": "joint_origin", "name": f"{gid} axis (base)", "component": cid_b or None,
                  "origin": {"kind": "edge_mid", "edge": bitem, "face": face_item(b, h["bout"]), "xRef": _vec(X)},
                  "offset": [0, f"-{dropx}" if flat else 0, G("w")]})
    feats.append({"id": jl, "type": "joint_origin", "name": f"{gid} axis (lid)", "component": cid_l,
                  "origin": {"kind": "edge_mid", "edge": litem, "face": face_item(lid, h["lout"]), "xRef": _vec(Xl)},
                  "offset": [_g(dx), f"{_fmt(_g(dy))} - {dropx}" if flat else _g(dy),
                             f"{G('w')} + {_fmt(_g(dz))}" if abs(dz) > 1e-6 else G("w")]})
    # ---- base knuckles: teardrop profile (45 deg underside down to the wall), extruded over the whole length;
    # cut flat at the base's bottom when the teardrop would reach below it
    s2 = math.sqrt(2)
    yb = depth - drop                          # base bottom below the axis
    clip = flat and yb < R * s2 + w - 0.05
    bpts = {"c": [0, 0], "pB": [0, _g(-w)], "pK": [0, _g(-R)], "pT": [_g(-R / s2), _g(R / s2)],
            "pC": [_g(-R * s2 - w), _g(-w)]}
    bents = [{"id": "l1", "type": "line", "p1": "pB", "p2": "pK"},
             {"id": "a1", "type": "arc", "c": "c", "p1": "pK", "p2": "pT"},
             {"id": "l2", "type": "line", "p1": "pT", "p2": "pC"},
             {"id": "l3", "type": "line", "p1": "pC", "p2": "pB"},
             {"id": "l4", "type": "line", "p1": "c", "p2": "pT", "construction": True}]
    bcons = [{"type": "coincident", "a": "c", "b": "O"},
             {"type": "pointOnLine", "p": "pB", "e": "YAXIS"},
             {"type": "pointOnLine", "p": "pK", "e": "YAXIS"},
             {"type": "distance", "a": "O", "b": "pB", "value": G("w")},
             {"type": "radius", "e": "a1", "value": G("R")},
             {"type": "horizontal", "a": "pC", "b": "pB"},
             {"type": "perpendicular", "e1": "l4", "e2": "l2"},
             {"type": "angle", "e1": "l2", "e2": "XAXIS", "value": "45"}]
    if clip:
        bpts["pD"] = [_g(-yb), _g(-yb + R * s2)]
        bpts["pC"] = [_g(-yb), _g(-w)]
        bents[2] = {"id": "l2", "type": "line", "p1": "pT", "p2": "pD"}
        bents.insert(3, {"id": "l5", "type": "line", "p1": "pD", "p2": "pC"})
        bcons += [{"type": "hdistance", "a": "O", "b": "pD", "value": f"{_fmt(_g(depth, 4))} - {dropx}"},
                  {"type": "vertical", "a": "pC", "b": "pD"}]
    feats.append({"id": f"{gid}_sb", "type": "sketch", "name": f"{gid} base profile", "component": cid_b or None,
                  "plane": {"ref": "joint_origin", "id": jb, "normal": "x"},
                  "points": bpts, "entities": bents, "constraints": bcons, "profiles": "auto", "visible": False})
    # Every piece is a small tool body (operation new: no boolean on the part) and the part gets them in a few
    # combines at the end: base = ((B + knuckle) - clearance zones) + pins, lid = L + (knuckles - sockets). Same
    # solids as one boolean per piece, but a part with many faces is touched 3 times (base) / once (lid).
    feats.append({"id": f"{gid}_eb", "type": "extrude", "name": f"{gid} base knuckle", "component": cid_b or None,
                  "sketch": f"{gid}_sb", "profiles": "auto", "extent": "symmetric", "distance": G("L"), "halfLength": False,
                  "operation": "new", "flip": False})
    # lid zones: cut a clearance circle out of the base (leaves a cradle under the lid knuckle)
    # lid zones: cut the clearance (R + gap round the axis, and everything outside the plane cz inside the axis) out of
    # the base: leaves a cradle under the lid knuckle, at least 1 mm thick, clear of the lid web at every angle
    cz, Rg = v["cz"], R + g
    ybig = R * s2 + w + 1
    feats.append({"id": f"{gid}_sc", "type": "sketch", "name": f"{gid} clearance", "component": cid_b or None,
                  "plane": {"ref": "joint_origin", "id": jb, "normal": "x"},
                  "points": {"c": [0, 0], "P1": [_g(-math.sqrt(max(Rg * Rg - cz * cz, 0))), _g(-cz)], "T": [_g(Rg), 0],
                             "Q1": [_g(Rg), _g(Rg + 1)], "Q2": [_g(-ybig), _g(Rg + 1)], "Q3": [_g(-ybig), _g(-cz)]},
                  "entities": [{"id": "a1", "type": "arc", "c": "c", "p1": "P1", "p2": "T"},
                               {"id": "l1", "type": "line", "p1": "T", "p2": "Q1"},
                               {"id": "l2", "type": "line", "p1": "Q1", "p2": "Q2"},
                               {"id": "l3", "type": "line", "p1": "Q2", "p2": "Q3"},
                               {"id": "l4", "type": "line", "p1": "Q3", "p2": "P1"}],
                  "constraints": [{"type": "coincident", "a": "c", "b": "O"},
                                  {"type": "radius", "e": "a1", "value": f"{G('R')} + {G('gap')}"},
                                  {"type": "pointOnLine", "p": "T", "e": "XAXIS"},
                                  {"type": "vdistance", "a": "O", "b": "P1", "value": G("cz")},
                                  {"type": "vertical", "a": "T", "b": "Q1"},
                                  {"type": "vdistance", "a": "O", "b": "Q1", "value": f"{G('R')} + {G('gap')} + 1"},
                                  {"type": "horizontal", "a": "Q1", "b": "Q2"},
                                  {"type": "hdistance", "a": "O", "b": "Q2", "value": f"{G('R')}*sqrt(2) + {G('w')} + 1"},
                                  {"type": "vertical", "a": "Q2", "b": "Q3"},
                                  {"type": "horizontal", "a": "Q3", "b": "P1"}],
                  "profiles": "auto", "visible": False})
    zone = lambda k: f"-{G('L')}/2 + {k}*({G('kl')} + {G('gap')})"   # noqa: E731  start of knuckle zone k (frame X)
    for k in range(1, n, 2):
        feats.append({"id": f"{gid}_c{k}", "type": "extrude", "name": f"{gid} lid zone {k}", "component": cid_b or None,
                      "sketch": f"{gid}_sc", "profiles": "auto", "extent": "distance", "start": "offset",
                      "startOffset": f"{zone(k)} - {G('gap')}", "distance": f"{G('kl')} + 2*{G('gap')}",
                      "operation": "new", "flip": False})
    zones = [f"{gid}_c{k}" for k in range(1, n, 2)]
    # cone pins on the base knuckle ends (45 deg: prints without support)
    feats.append(_circle_sketch(f"{gid}_sp", f"{gid} pin", cid_b, jb, f"{G('pin')}/2", nums["pin"] / 2))
    for k in range(0, n, 2):
        if k + 1 < n:   # end of base zone k -> into lid zone k+1 (+X)
            feats.append(_cone(f"{gid}_p{k}e", f"{gid} pin {k}+", cid_b, f"{gid}_sp", f"{zone(k)} + {G('kl')}", False, G("ph"), "new", None))
        if k > 0:       # start of base zone k -> into lid zone k-1 (-X)
            feats.append(_cone(f"{gid}_p{k}s", f"{gid} pin {k}-", cid_b, f"{gid}_sp", zone(k), True, G("ph"), "new", None))
    pins = [f["id"] for f in feats if f["type"] == "extrude" and f["sketch"] == f"{gid}_sp"]
    feats += [_combine(f"{gid}_bj", f"{gid} join knuckle", cid_b, b["id"], [f"{gid}_eb"], "join"),
              _combine(f"{gid}_bc", f"{gid} cut lid zones", cid_b, b["id"], zones, "cut"),
              _combine(f"{gid}_bp", f"{gid} join pins", cid_b, b["id"], pins, "join")]
    # ---- lid knuckles, per lid zone. The web reaches the axis plane (not beyond: past it, it would sweep into the
    # base's cradle near 180 deg; the cradle stops cz short of that plane)
    wl_expr = f"{G('w')} + {_fmt(_g(dz))}" if abs(dz) > 1e-6 else G("w")
    q4 = math.sqrt(max(R * R - g * g, 0.0))
    # profile: circle R + web from the lid's back (held over ta of its height) to the axis plane; with the lowered
    # axis the web hangs down beside the base wall (gap from it) to the knuckle
    if hang:
        lb = drop + lg
        lb_x = f"{dropx} + {_fmt(_g(lg, 6))}"
        zw, zw_x = w - g, f"{G('w')} - {G('gap')}"
    else:
        lb, lb_x = lg, _fmt(_g(lg, 6))
        zw, zw_x = wl, wl_expr
    top = lb + ta
    top_x = f"{lb_x} + {_fmt(_g(ta, 6))}"
    lpts = {"c": [0, 0], "q4": [_g(g), _g(-q4)], "q1": [_g(g), _g(-zw)]}
    lents, lcons = [], [{"type": "coincident", "a": "c", "b": "O"},
                        {"type": "vertical", "a": "q4", "b": "q1"},
                        {"type": "hdistance", "a": "O", "b": "q1", "value": G("gap")},
                        {"type": "vdistance", "a": "O", "b": "q1", "value": zw_x}]
    chain = ["q4", "q1"]
    if hang:
        lpts.update(q5=[_g(lb), _g(-zw)], q6=[_g(lb), _g(-wl)])
        lcons += [{"type": "horizontal", "a": "q1", "b": "q5"}, {"type": "hdistance", "a": "O", "b": "q5", "value": lb_x},
                  {"type": "vertical", "a": "q5", "b": "q6"}, {"type": "vdistance", "a": "O", "b": "q6", "value": wl_expr}]
        chain += ["q5", "q6"]
    lpts["q7"] = [_g(top), _g(-wl)]
    lcons += [{"type": "horizontal", "a": chain[-1], "b": "q7"}, {"type": "hdistance", "a": "O", "b": "q7", "value": top_x}]
    chain.append("q7")
    if top >= R + 0.05:    # web up to the axis plane above the knuckle
        lpts.update(q8=[_g(top), 0], q3=[_g(R), 0])
        lcons += [{"type": "vertical", "a": "q7", "b": "q8"}, {"type": "pointOnLine", "p": "q8", "e": "XAXIS"},
                  {"type": "pointOnLine", "p": "q3", "e": "XAXIS"}, {"type": "radius", "e": "a1", "value": G("R")}]
        chain += ["q8", "q3"]
    else:                  # a thin lid: the web's top meets the knuckle circle
        lpts["q8"] = [_g(top), _g(-math.sqrt(max(R * R - top * top, 0)))]
        lcons += [{"type": "vertical", "a": "q7", "b": "q8"}, {"type": "radius", "e": "a1", "value": G("R")}]
        chain.append("q8")
    for k in range(len(chain) - 1):
        lents.append({"id": f"l{k + 1}", "type": "line", "p1": chain[k], "p2": chain[k + 1]})
    lents.append({"id": "a1", "type": "arc", "c": "c", "p1": chain[-1], "p2": "q4"})
    feats.append({"id": f"{gid}_sl", "type": "sketch", "name": f"{gid} lid profile", "component": cid_l,
                  "plane": {"ref": "joint_origin", "id": jl, "normal": "x"},
                  "points": lpts, "entities": lents, "constraints": lcons, "profiles": "auto", "visible": False})
    for k in range(1, n, 2):
        feats.append({"id": f"{gid}_l{k}", "type": "extrude", "name": f"{gid} lid knuckle {k}", "component": cid_l,
                      "sketch": f"{gid}_sl", "profiles": "auto", "extent": "distance", "start": "offset",
                      "startOffset": zone(k), "distance": G("kl"), "operation": "new", "flip": False})
    # cone sockets in the lid knuckles (the pin offset by the clearance normal to its 45 deg cone)
    feats.append(_circle_sketch(f"{gid}_ss", f"{gid} socket", cid_l, jl, G("rs"), v["rs"]))
    for k in range(1, n, 2):
        feats.append(_cone(f"{gid}_s{k}s", f"{gid} socket {k}+", cid_l, f"{gid}_ss", zone(k), False, G("ph"), "cut", f"{gid}_l{k}"))
        if k + 1 < n:
            feats.append(_cone(f"{gid}_s{k}e", f"{gid} socket {k}-", cid_l, f"{gid}_ss", f"{zone(k)} + {G('kl')}", True, G("ph"), "cut", f"{gid}_l{k}"))
    feats.append(_combine(f"{gid}_lj", f"{gid} join lid knuckles", cid_l, lid["id"], [f"{gid}_l{k}" for k in range(1, n, 2)], "join"))
    for f in feats:
        f["preset"] = gid
        if not f.get("component"):
            f.pop("component", None)
    # where to insert: after everything that made the two bodies (the end of the timeline, before a rollback bar)
    _insert_features(proj, feats)
    # the revolute joint (lid frame on the base frame; flip: both frames coincide at 0 = closed)
    joints = proj.setdefault("joints", [])
    jid = _new_joint_id(joints)
    joints.append({"id": jid, "name": f"Hinge {gid[1:] if gid[1:].isdigit() else gid}", "type": "revolute", "axis": "x",
                   "a": {"component": cid_l, "origin": {"kind": "joint_origin", "id": jl}},
                   "b": {"component": cid_b, "origin": {"kind": "joint_origin", "id": jb}},
                   "flip": True, "angle": "0", "offset": [0, 0, 0], "value": {"rot": "0"},
                   "limits": {"rot": {"min": "0", "max": "180", "rest": "0"}}, "preset": gid})
    if flat:
        joints[-1]["printPose"] = {"rot": "180"}   # PRINT tab: both parts laid out open and flat, printed in place
    return {"features": [f["id"] for f in feats], "joints": [jid], "components": created,
            "bodies": [b["id"], lid["id"]], "knuckles": n, "flat": flat}


def _extent_along(shape, M, o, d):
    """(min, max) of (p - o) . d over the shape's (tessellated) points, the shape moved by the 4x4 M first.
    Along an axis of the shape's own frame: from its (memoised, tight) bounding box, no tessellation."""
    M = np.asarray(M, float)
    dl = M[:3, :3].T @ np.asarray(d, float)
    k = int(np.argmax(np.abs(dl)))
    if abs(abs(dl[k]) - 1) < 1e-9:
        from ..core.ops import shape_bbox
        bb = shape_bbox(shape)
        lo, hi = [(bb.xmin, bb.xmax), (bb.ymin, bb.ymax), (bb.zmin, bb.zmax)][k]
        off = float((M[:3, 3] - np.asarray(o, float)) @ np.asarray(d, float))
        a, b_ = (lo, hi) if dl[k] > 0 else (-hi, -lo)
        return (a + off, b_ + off)
    vs, _t = assembly.placed_shape(shape, M).tessellate(0.05, 0.2)
    P = np.array([[v.x, v.y, v.z] for v in vs], float).reshape(-1, 3)
    s = (P - np.asarray(o, float)) @ np.asarray(d, float)
    return (float(s.min()), float(s.max())) if len(s) else (0.0, 0.0)


def _position_of(M):
    """{t, r} of a rigid 4x4 (r = deg about X, Y, Z in turn)."""
    R = M[:3, :3]
    ry = math.degrees(math.asin(max(-1.0, min(1.0, -R[2, 0]))))
    if abs(R[2, 0]) < 0.999999:
        rx = math.degrees(math.atan2(R[2, 1], R[2, 2]))
        rz = math.degrees(math.atan2(R[1, 0], R[0, 0]))
    else:
        rx = math.degrees(math.atan2(-R[1, 2], R[1, 1]))
        rz = 0.0
    return {"t": _vec(M[:3, 3]), "r": [_g(rx), _g(ry), _g(rz)]}


def _new_joint_id(joints):
    used = {j.get("id") for j in joints if isinstance(j, dict)}
    k = 1
    while f"j{k}" in used:
        k += 1
    return f"j{k}"


def _circle_sketch(fid, name, comp, jo, r_expr, r_num):
    return {"id": fid, "type": "sketch", "name": name, "component": comp or None,
            "plane": {"ref": "joint_origin", "id": jo, "normal": "x"},
            "points": {"c": [0, 0]}, "entities": [{"id": "c1", "type": "circle", "c": "c", "r": _g(r_num)}],
            "constraints": [{"type": "coincident", "a": "c", "b": "O"}, {"type": "radius", "e": "c1", "value": r_expr}],
            "profiles": "auto", "visible": False}


def _cone(fid, name, comp, sketch, start_expr, back, dist, op, body):
    """A 45 deg tapered extrude starting `start_expr` along the frame X: towards +X, or -X when `back`
    (operation new: a tool body of its own, body None)."""
    so = f"-({start_expr})" if back else start_expr
    f = {"id": fid, "type": "extrude", "name": name, "component": comp or None, "sketch": sketch, "profiles": "auto",
         "extent": "distance", "start": "offset", "startOffset": so, "distance": dist, "taper": "45",
         "operation": op, "flip": bool(back)}
    if body is not None:
        f["targets"] = [body]
    return f


def _combine(fid, name, comp, target, tools, op):
    """The tool bodies of a macro put into the part in one boolean (the preview leaves these out)."""
    return {"id": fid, "type": "combine", "name": name, "component": comp or None, "target": target, "tools": list(tools),
            "operation": op, "keepTools": False}


def _insert_features(project, feats):
    fl = project.setdefault("features", [])
    rb = project.get("rollback")
    if rb is not None and 0 <= rb < len(fl):
        fl[rb:rb] = feats
        project["rollback"] = rb + len(feats)
    else:
        fl.extend(feats)


# --------------------------------------------------------------------------- registry + public API

def _numeric(data, exprs):
    """The numeric parameters of `exprs` (choice / bool parameters are dialog options, not project parameters)."""
    kinds = {p["name"]: p.get("type") for p in data["preset"].get("params") or []}
    return {k: v for k, v in exprs.items() if kinds.get(k) not in ("choice", "bool")}


def _ctx(values):
    from ..core.state import Ctx
    return Ctx(values)


def _face_spec(b, face, p=None):
    """Face plane spec (sketch on a face) of a planar face of body b, with its name."""
    it = face_item(b, face)
    spec = {"ref": "face", "point": it["p"], "normal": it["n"]}
    if it.get("tag"):
        spec["tag"] = it["tag"]
    if p is not None:
        spec["q"] = _vec(p)
    if b.get("id"):
        spec["body"] = b["id"]
    return spec


def _f5_face(b, face):
    it = face_item(b, face)
    return {"kind": "face", **{k: it[k] for k in ("p", "n", "t", "tag", "body") if k in it}}


# --------------------------------------------------------------------------- heat-set insert boss

INSERT_LEN = {"M2": 4.0, "M2.5": 5.7, "M3": 5.7, "M4": 8.1, "M5": 9.5}


def _insert_row(size):
    key = iso_metric.normalize_size(size or "M3")
    if key not in INSERT_LEN:
        raise PresetError(f"Heat-set inserts: use one of {', '.join(INSERT_LEN)}")
    return key, float(iso_metric.ISO_METRIC[key]["insert"]), INSERT_LEN[key]


def _boss_defaults(project, state, values, drop, data):
    b, f = _match_face(state, drop)
    if _plane_normal(b, f) is None:
        raise PresetError("Drop the boss on a flat face")
    out = _params_of(data, drop.get("params"))
    key, d, ln = _insert_row(out.get("size"))
    out["size"] = key
    out["d"] = _fmt(d)
    out["depth"] = _fmt(round(ln + 1.0, 2))
    if "h" not in (drop.get("params") or {}):
        out["h"] = _fmt(round(ln + 1.5, 2))
    return out, {"body": b["id"], "bodyName": _body_name(project, state, b["id"]), "insertLength": ln}


def _boss_expand(proj, state, values, drop, data, exprs, opts):
    gid = opts["gid"]
    b, f = _match_face(state, drop)
    p = np.asarray(drop.get("point") or naming._centroid(f), float)
    n = _plane_normal(b, f, p)
    if n is None:
        raise PresetError("Drop the boss on a flat face")
    num = _numeric(data, exprs)
    v = _eval_params(num, proj)
    if v["d"] <= 0 or v["wall"] < 0.8 or v["h"] <= 0 or v["depth"] <= 0:
        raise PresetError("Hole diameter, height and depth must be positive, wall at least 0.8 mm")
    _add_params(proj, gid, num, {"d": f"heat-set insert hole ({exprs.get('size')})", "wall": "boss wall around the insert",
                                 "h": "boss height", "depth": "insert hole depth"})
    G = lambda k: f"{gid}_{k}"   # noqa: E731
    cid = _component_of_body(proj, state, b["id"])
    spec = _face_spec(b, f, p)
    from ..core import refs as _refs
    pl = _refs.resolve_plane(state, _ctx(values), spec)
    u, w = pl.to2d(p)
    pts = {"c": [_g(u), _g(w)]}
    cons = [{"type": "hdistance", "a": "O", "b": "c", "value": _fmt(_g(abs(u)))},
            {"type": "vdistance", "a": "O", "b": "c", "value": _fmt(_g(abs(w)))}]
    feats = [
        {"id": f"{gid}_s1", "type": "sketch", "name": f"{gid} boss", "plane": spec, "points": dict(pts),
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": _g(v["d"] / 2 + v["wall"])}],
         "constraints": cons + [{"type": "diameter", "e": "c1", "value": f"{G('d')} + 2*{G('wall')}"}], "profiles": "auto", "visible": False},
        {"id": f"{gid}_e1", "type": "extrude", "name": f"{gid} boss", "sketch": f"{gid}_s1", "profiles": "auto",
         "extent": "distance", "distance": G("h"), "operation": "join", "targets": [b["id"]], "flip": False},
        {"id": f"{gid}_s2", "type": "sketch", "name": f"{gid} insert hole", "plane": dict(spec, offset=G("h")), "points": dict(pts),
         "entities": [{"id": "c1", "type": "circle", "c": "c", "r": _g(v["d"] / 2)}],
         "constraints": cons + [{"type": "diameter", "e": "c1", "value": G("d")}], "profiles": "auto", "visible": False},
        {"id": f"{gid}_e2", "type": "extrude", "name": f"{gid} insert hole", "sketch": f"{gid}_s2", "profiles": "auto",
         "extent": "distance", "distance": G("depth"), "operation": "cut", "targets": [b["id"]], "flip": True},
    ]
    for ft in feats:
        ft["preset"] = gid
        if cid:
            ft["component"] = cid
    _insert_features(proj, feats)
    return {"features": [x["id"] for x in feats], "joints": [], "components": [], "bodies": [b["id"]]}


# --------------------------------------------------------------------------- lid lip (+ groove)

def _wire_gap(face):
    """Wall thickness of a ring face: the smallest distance between its outer and inner boundary."""
    from OCP.BRepTools import BRepTools
    outer = BRepTools.OuterWire_s(face)
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_WIRE
    best = None
    ex = TopExp_Explorer(face, TopAbs_WIRE)
    while ex.More():
        w = ex.Current()
        if not w.IsSame(outer):
            d = min_distance(outer, w)
            best = d if best is None else min(best, d)
        ex.Next()
    return best


def _has_holes(face):
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_WIRE
    k = 0
    ex = TopExp_Explorer(face, TopAbs_WIRE)
    while ex.More():
        k += 1
        ex.Next()
    return k > 1


def _lip_find(project, state, values, drop):
    b, rim = _match_face(state, drop)
    n = _plane_normal(b, rim)
    if n is None:
        raise PresetError("Drop the lip on the rim of the box (the flat top of its walls)")
    wall = _wire_gap(rim)
    if wall is None:
        raise PresetError("Drop the lip on the rim of an open box (a flat face with an opening)")
    cid_b = _component_of_body(project, state, b["id"])
    mats = assembly.placements(project, values, state)
    bmap = assembly.body_components(project, state)
    P = lambda c: np.eye(4) if c == assembly.ROOT else np.asarray(mats.get(c, np.eye(4)), float)   # noqa: E731
    Pb = P(cid_b)
    wn = Pb[:3, :3] @ n
    wc = (Pb @ np.r_[np.asarray(naming._centroid(rim), float), 1])[:3]
    best = None
    for ob in state.bodies:
        if ob["id"] == b["id"]:
            continue
        Po = P(bmap.get(ob["id"], assembly.ROOT))
        for fo in naming.faces_of(ob["shape"]):
            no = _plane_normal(ob, fo)
            if no is None or float((Po[:3, :3] @ no) @ wn) > -0.999:
                continue
            co = (Po @ np.r_[np.asarray(naming._centroid(fo), float), 1])[:3]
            up = float((co - wc) @ wn)
            lat = np.linalg.norm((co - wc) - up * wn)
            if -1e-6 <= up <= 3.0 and lat < 0.25 * max(1.0, b["shape"].BoundingBox().DiagonalLength):
                score = up + 0.01 * lat
                if best is None or score < best[0]:
                    best = (score, ob, fo, up)
    if best is None:
        raise PresetError("No lid found over this rim: place the lid closed on the box (a gap of up to 3 mm is fine)")
    lid, bot = best[1], best[2]
    tops = [fo for fo in naming.faces_of(lid["shape"]) if (_plane_normal(lid, fo) is not None and float(_plane_normal(lid, fo) @ _plane_normal(lid, bot)) < -0.999)]
    top = max(tops, key=lambda fo: naming.area(fo)) if tops else None
    if top is None or _has_holes(top):
        raise PresetError("The lid needs a flat top face without openings")
    # the face of the box opposite the rim (its outline) for the groove
    opp = [fo for fo in naming.faces_of(b["shape"]) if (_plane_normal(b, fo) is not None and float(_plane_normal(b, fo) @ n) < -0.999)]
    bottom = max(opp, key=lambda fo: naming.area(fo)) if opp else None
    if bottom is not None and _has_holes(bottom):
        bottom = None
    return {"box": b, "rim": rim, "wall": wall, "lid": lid, "bot": bot, "top": top, "bottom": bottom, "gap": best[3],
            "cid_b": cid_b, "cid_l": bmap.get(lid["id"], assembly.ROOT)}


def _lip_defaults(project, state, values, drop, data):
    h = _lip_find(project, state, values, drop)
    out = _params_of(data, drop.get("params"))
    out["wall"] = _fmt(round(h["wall"], 3))
    if "groove" not in (drop.get("params") or {}):
        out["groove"] = "yes" if (h["wall"] >= 2.8 and h["bottom"] is not None) else "no"
    return out, {"box": h["box"]["id"], "lid": h["lid"]["id"], "wall": _g(h["wall"], 4), "lidGap": _g(h["gap"], 4),
                 "grooveOk": h["bottom"] is not None}


def _thin_cut(fid, name, comp, face_b, face, start_b, start, so, dist, t, op, body):
    f = {"id": fid, "type": "extrude", "name": name, "faces": {"items": [face_item(face_b, face)]}, "profiles": "none",
         "thin": True, "thickness": t, "wallLocation": "side1", "start": "object", "startObject": _f5_face(start_b, start),
         "startOffset": so, "extent": "distance", "distance": dist, "operation": op, "targets": [body], "flip": False}
    if comp:
        f["component"] = comp
    return f


def _lip_expand(proj, state, values, drop, data, exprs, opts):
    gid = opts["gid"]
    h = _lip_find(proj, state, values, drop)
    groove = str(exprs.get("groove", "no")).lower() in ("yes", "true", "1")
    if groove and h["bottom"] is None:
        raise PresetError("A groove needs a box with a flat outside face opposite the rim: use the plain lip")
    num = _numeric(data, exprs)
    v = _eval_params(num, proj)
    c, t, wall = v["c"], v["t"], v["wall"]
    if groove:
        a_expr, a = "(wall - t)/2", (wall - t) / 2
        if a - c < 0.4:
            raise PresetError(f"The wall ({wall:.2f} mm) is too thin for a groove with a {t:g} mm lip: use the plain lip or a thinner lip")
    else:
        a_expr, a = "wall + c", wall + c
    if t <= 0 or v["h"] <= 0 or c < 0:
        raise PresetError("Lip width and height must be positive")
    num = dict(num, a=a_expr)
    _add_params(proj, gid, num, {"wall": "box wall (measured)", "t": "lip width", "h": "lip height", "c": "clearance",
                                 "a": "lip distance from the outside"})
    G = lambda k: f"{gid}_{k}"   # noqa: E731
    lid, box = h["lid"], h["box"]
    feats = [
        _thin_cut(f"{gid}_l1", f"{gid} lip", h["cid_l"], lid, h["top"], lid, h["bot"], f"-{G('h')}", G("h"),
                  f"{G('a')} + {G('t')}", "join", lid["id"]),
        _thin_cut(f"{gid}_l2", f"{gid} lip (outside)", h["cid_l"], lid, h["top"], lid, h["bot"], f"-{G('h')}", G("h"),
                  G("a"), "cut", lid["id"]),
    ]
    if groove:
        feats += [
            _thin_cut(f"{gid}_g1", f"{gid} groove", h["cid_b"], box, h["bottom"], box, h["rim"], "0",
                      f"{G('h')} + {G('c')}", f"{G('a')} + {G('t')} + {G('c')}", "cut", box["id"]),
            _thin_cut(f"{gid}_g2", f"{gid} groove (outside)", h["cid_b"], box, h["bottom"], box, h["rim"], "0",
                      f"{G('h')} + {G('c')}", f"{G('a')} - {G('c')}", "join", box["id"]),
        ]
    for ft in feats:
        ft["preset"] = gid
    _insert_features(proj, feats)
    return {"features": [x["id"] for x in feats], "joints": [], "components": [], "bodies": [box["id"], lid["id"]], "groove": groove}


# --------------------------------------------------------------------------- snap-fit clip + catch

def _wall_at(b, m, n_top, n_out):
    """Wall thickness of body b under the outside edge point m (inwards from the outer face, just below the top)."""
    from OCP.BRepClass3d import BRepClass3d_SolidClassifier
    from OCP.TopAbs import TopAbs_IN
    from OCP.gp import gp_Pnt
    cls = BRepClass3d_SolidClassifier(b["shape"].wrapped)
    q = np.asarray(m, float) - 0.5 * np.asarray(n_top, float)
    s = 0.02
    while s < 40:
        p = q - s * np.asarray(n_out, float)
        cls.Perform(gp_Pnt(*map(float, p)), 1e-6)
        if cls.State() != TopAbs_IN:
            return s
        s += 0.02
    return None


def _clip_defaults(project, state, values, drop, data):
    h = _hinge_find(project, state, values, drop, (drop or {}).get("swap"))
    b = h["base"]
    n_top = _plane_normal(b, h["btop"], h["bm"])
    n_out = _plane_normal(b, h["bout"], h["bm"])
    T = _wall_at(b, h["bm"], n_top, n_out)
    if T is None or T > 20:
        raise PresetError("Drop the clip on the top outside edge of a box wall")
    out = _params_of(data, (drop or {}).get("params"))
    out["wall"] = _fmt(round(T, 2))
    info = {"base": b["id"], "lid": h["lid"]["id"], "baseName": _body_name(project, state, b["id"]),
            "lidName": _body_name(project, state, h["lid"]["id"]), "wall": _g(T, 3), "lidGap": _g(h["gap"], 4)}
    return out, info


def _clip_check(v):
    if v["c"] < 0.05:
        raise PresetError("Clearance must be at least 0.05 mm")
    if v.get("hc", 1) < 0.2:
        raise PresetError("The catch ledge must be at least 0.2 mm (it is what holds the lid shut)")
    if v["a"] < 0.8:
        raise PresetError("Arm thickness must be at least 0.8 mm")
    if v["hd"] <= 0 or v["hd"] > v["wall"] - 0.4:
        raise PresetError(f"Hook depth must be between 0 and {_g(v['wall'] - 0.4, 2)} mm (wall {_g(v['wall'], 3)} mm)")
    if v["b"] < 2:
        raise PresetError("Clip width must be at least 2 mm")
    if v["arm"] < v["hd"] + 2 * v["c"] + v["hf"] + 1.5:
        raise PresetError("The arm is too short for the hook (keep at least 1.5 mm of wall above the window)")


def _clip_expand(project, state, values, drop, data, exprs, opts):
    """Cantilever arm with a hook on the lid, inside the box wall; a window through the wall catches the hook.
    Section in the edge frame (sketch x = up, y = out, origin on the outside top edge of the wall):
    arm y in [-(wall + c + a), -(wall + c)] from 0.5 mm into the lid down to -arm; hook with a 45 deg lead-in
    reaching hd into the wall, a flat catch ledge hc wide at its tip and a 45 deg slope back to the arm (no overhang
    wider than hc when the lid prints upside down); window x in [-arm - c, -arm + hd + 2c + hf], through the wall,
    its top bevelled at 45 deg clear of the hook's slope."""
    h = _hinge_find(project, state, values, drop, opts.get("swap"))
    gid = opts["gid"]
    G = lambda k: f"{gid}_{k}"   # noqa: E731
    b, lid = h["base"], h["lid"]
    proj = project
    _add_params(proj, gid, exprs, {"b": "clip width", "a": "arm thickness", "arm": "arm length below the rim",
                                   "hd": "hook depth into the wall", "hf": "hook flat", "c": "clearance",
                                   "hc": "flat catch ledge at the hook tip (the rest slopes 45 deg)",
                                   "wall": "box wall (measured)"})
    v = _eval_params(exprs, project)
    _clip_check(v)
    n_top = _plane_normal(b, h["btop"], h["bm"])
    n_out = _plane_normal(b, h["bout"], h["bm"])
    X = _unit(np.cross(n_top, n_out))
    Pb, Pl = h["Pb"], h["Pl"]
    Fb = _frame_world(Pb, h["bm"], X, n_top, n_out)
    Rl = Pl[:3, :3]
    Xl = Rl.T @ (Pb[:3, :3] @ X)
    nlo = _plane_normal(lid, h["lout"], h["lm"])
    Fl_edge = _frame_world(Pl, h["lm"], Xl, np.cross(nlo, Xl), nlo)
    dx, dy, dz = (np.linalg.inv(Fl_edge) @ Fb[:, 3])[:3]
    cid_b, cid_l = h["cid_b"], h["cid_l"]
    jb, jl = f"{gid}_jb", f"{gid}_jl"
    feats = [{"id": jb, "type": "joint_origin", "name": f"{gid} frame (box)", "component": cid_b or None,
              "origin": {"kind": "edge_mid", "edge": edge_item(b, h["bedge"]), "face": face_item(b, h["bout"]), "xRef": _vec(X)},
              "offset": [0, 0, 0]},
             {"id": jl, "type": "joint_origin", "name": f"{gid} frame (lid)", "component": cid_l or None,
              "origin": {"kind": "edge_mid", "edge": edge_item(lid, h["ledge"]), "face": face_item(lid, h["lout"]), "xRef": _vec(Xl)},
              "offset": [_g(dx), _g(dy), _g(dz)]}]
    T, c, a, L, hd, hf = v["wall"], v["c"], v["a"], v["arm"], v["hd"], v["hf"]
    top = h["gap"] + 0.5
    # arm + hook (lid). The catch is flat only over its last `hc` at the tip (a positive latch); between the arm and
    # that ledge it slopes at 45 deg, so the lid printed upside down needs no support under the hook
    w = min(hd, v["hc"])
    xc = -L + hd + c + hf                 # catch height
    yk = -(T - hd) - w                    # inner end of the flat ledge
    P = {"P1": [top, -(T + c + a)], "P2": [-L, -(T + c + a)], "P3": [-L, -(T + c)], "P4": [-L + hd + c, -(T - hd)],
         "P5": [xc, -(T - hd)], "P6": [xc, yk], "P8": [xc + hd + c - w, -(T + c)], "P7": [top, -(T + c)]}
    ids = ["P1", "P2", "P3", "P4", "P5", "P6", "P8", "P7"]
    ents = [{"id": f"l{i + 1}", "type": "line", "p1": ids[i], "p2": ids[(i + 1) % len(ids)]} for i in range(len(ids))]
    feats.append({"id": f"{gid}_sa", "type": "sketch", "name": f"{gid} arm profile", "component": cid_l or None,
                  "plane": {"ref": "joint_origin", "id": jl, "normal": "x"},
                  "points": {k: [_g(x), _g(y)] for k, (x, y) in P.items()}, "entities": ents,
                  "constraints": [{"type": "horizontal", "e": "l1"}, {"type": "vertical", "e": "l2"},
                                  {"type": "angle", "e1": "l3", "e2": "XAXIS", "value": "45"},
                                  {"type": "horizontal", "e": "l4"}, {"type": "vertical", "e": "l5"},
                                  {"type": "angle", "e1": "l6", "e2": "XAXIS", "value": "45"},
                                  {"type": "horizontal", "e": "l7"}, {"type": "vertical", "e": "l8"},
                                  {"type": "hdistance", "a": "O", "b": "P2", "value": G("arm")},
                                  {"type": "vdistance", "a": "O", "b": "P2", "value": f"{G('wall')} + {G('c')} + {G('a')}"},
                                  {"type": "hdistance", "a": "O", "b": "P1", "value": _fmt(_g(top))},
                                  {"type": "vdistance", "a": "O", "b": "P3", "value": f"{G('wall')} + {G('c')}"},
                                  {"type": "vdistance", "a": "O", "b": "P4", "value": f"{G('wall')} - {G('hd')}"},
                                  {"type": "hdistance", "a": "O", "b": "P5", "value": f"{G('arm')} - {G('hd')} - {G('c')} - {G('hf')}"},
                                  {"type": "vdistance", "a": "O", "b": "P6", "value": f"{G('wall')} - {G('hd')} + min({G('hd')}, {G('hc')})"},
                                  {"type": "vdistance", "a": "O", "b": "P7", "value": f"{G('wall')} + {G('c')}"}],
                  "profiles": "auto", "visible": False})
    feats.append({"id": f"{gid}_ea", "type": "extrude", "name": f"{gid} arm", "component": cid_l or None,
                  "sketch": f"{gid}_sa", "profiles": "auto", "extent": "symmetric", "distance": G("b"), "halfLength": False,
                  "operation": "join", "targets": [lid["id"]], "flip": False})
    # window through the wall (box): flat top over the ledge, bevelled at 45 deg (c clear of the hook's slope) inside
    s2 = math.sqrt(2)
    xw = xc + c
    yb = yk + c * (s2 - 1)
    W = {"W1": [-L - c, -(T + 1)], "W2": [xc + yk + c * s2 + (T + 1), -(T + 1)], "W3": [xw, yb], "W4": [xw, 1], "W5": [-L - c, 1]}
    wids = ["W1", "W2", "W3", "W4", "W5"]
    feats.append({"id": f"{gid}_sw", "type": "sketch", "name": f"{gid} window", "component": cid_b or None,
                  "plane": {"ref": "joint_origin", "id": jb, "normal": "x"},
                  "points": {k: [_g(x), _g(y)] for k, (x, y) in W.items()},
                  "entities": [{"id": f"w{i + 1}", "type": "line", "p1": wids[i], "p2": wids[(i + 1) % len(wids)]} for i in range(len(wids))],
                  "constraints": [{"type": "horizontal", "e": "w1"}, {"type": "angle", "e1": "w2", "e2": "XAXIS", "value": "45"},
                                  {"type": "vertical", "e": "w3"}, {"type": "horizontal", "e": "w4"}, {"type": "vertical", "e": "w5"},
                                  {"type": "hdistance", "a": "O", "b": "W1", "value": f"{G('arm')} + {G('c')}"},
                                  {"type": "vdistance", "a": "O", "b": "W1", "value": f"{G('wall')} + 1"},
                                  {"type": "hdistance", "a": "O", "b": "W4", "value": f"{G('arm')} - {G('hd')} - 2*{G('c')} - {G('hf')}"},
                                  {"type": "vdistance", "a": "O", "b": "W4", "value": "1"},
                                  {"type": "vdistance", "a": "O", "b": "W3",
                                   "value": f"{G('wall')} - {G('hd')} + min({G('hd')}, {G('hc')}) - {G('c')}*(sqrt(2) - 1)"}],
                  "profiles": "auto", "visible": False})
    feats.append({"id": f"{gid}_ew", "type": "extrude", "name": f"{gid} window", "component": cid_b or None,
                  "sketch": f"{gid}_sw", "profiles": "auto", "extent": "symmetric", "distance": f"{G('b')} + 2*{G('c')}",
                  "halfLength": False, "operation": "cut", "targets": [b["id"]], "flip": False})
    for f in feats:
        f["preset"] = gid
        if not f.get("component"):
            f.pop("component", None)
    _insert_features(proj, feats)
    return {"features": [f["id"] for f in feats], "joints": [], "components": [], "bodies": [b["id"], lid["id"]]}


# --------------------------------------------------------------------------- pin hinge (two leaves + a pin, as parts)

PIN_LEAF = LIBRARY / "hinges" / "pin_hinge_leaf.preset.json"
PIN_PIN = LIBRARY / "hinges" / "pin_hinge_pin.preset.json"


def _pin_find(project, state, values, drop, swap=None):
    """The base / lid pair at the edge like the print-in-place hinge; on a part without a lid, the edge's faces alone
    (lid None): the leaf goes on the more upright face."""
    try:
        return _hinge_find(project, state, values, drop, swap)
    except PresetError as exc:
        if "No lid found" not in str(exc):
            raise
    b, e = _match_edge(state, drop)
    c = BRepAdaptor_Curve(e)
    if c.GetType() != GeomAbs_Line:
        raise PresetError("A hinge goes on a straight edge")
    adj = _adjacent_faces(b, e)
    m = _xyz(c.Value((c.FirstParameter() + c.LastParameter()) / 2))
    normals = [_plane_normal(b, f, m) for f in adj] if len(adj) == 2 else []
    if len(normals) != 2 or any(n is None for n in normals):
        raise PresetError("Drop the hinge on an edge between two flat faces")
    if abs(float(normals[0] @ normals[1])) > 0.05:
        raise PresetError("The two faces at the edge must be square to each other (a box edge)")
    cid_b = _component_of_body(project, state, b["id"])
    Pb = _placement(project, values, state, cid_b)
    ti = 0 if (Pb[:3, :3] @ normals[0])[2] >= (Pb[:3, :3] @ normals[1])[2] else 1
    return {"base": b, "bedge": e, "bout": adj[1 - ti], "btop": adj[ti], "bm": m, "cid_b": cid_b, "Pb": Pb, "lid": None,
            "gap": 0.0}


def _pin_defaults(project, state, values, drop, data):
    h = _pin_find(project, state, values, drop, (drop or {}).get("swap"))
    L = float(BRepAdaptorLen(h["bedge"]))
    if h["lid"] is not None:
        L = min(L, float(BRepAdaptorLen(h["ledge"])))
    out = _params_of(data)
    out["L"] = _fmt(max(math.floor((L - 4) * 10 + 1e-6) / 10, 8))
    info = {"base": h["base"]["id"], "baseName": _body_name(project, state, h["base"]["id"]), "edgeLength": _g(L, 4)}
    if h["lid"] is not None:
        info.update(lid=h["lid"]["id"], lidName=_body_name(project, state, h["lid"]["id"]), lidGap=_g(h["gap"], 4))
    return out, info


def _pin_check(v, n):
    R = v["od"] / 2
    if n < 2:
        raise PresetError("A hinge needs at least 2 knuckles")
    if v["pin"] + 2 * v["clear"] > v["od"] - 1.6:
        raise PresetError(f"The pin hole leaves less than 0.8 mm of knuckle wall: pin at most {_g(v['od'] - 1.6 - 2 * v['clear'], 2)} mm")
    if v["t"] > R:
        raise PresetError(f"Leaves thicker than the knuckle radius ({_g(R, 2)} mm) can't fold to 180 degrees")
    if v["wl"] < R + v["gap"] + 2:
        raise PresetError(f"Leaf width must be at least {_g(R + v['gap'] + 2, 2)} mm (knuckle radius + gap + 2)")
    kl = (v["L"] - (n - 1) * v["gap"]) / n
    if kl < 2:
        raise PresetError(f"Knuckles too short ({kl:.2f} mm): use fewer knuckles or a longer hinge")


def _pin_expand(project, state, values, drop, data, exprs, opts):
    h = _pin_find(project, state, values, drop, opts.get("swap"))
    n = int(opts.get("knuckles") or 5)
    gid = opts["gid"]
    v = _eval_params(exprs, project)
    _pin_check(v, n)
    proj = project
    b, lid = h["base"], h["lid"]
    created = []
    cid_b, Pb = h["cid_b"], h["Pb"]
    R = v["od"] / 2
    standoff = 0.3
    a = R + standoff
    n_top = _plane_normal(b, h["btop"], h["bm"])
    n_out = _plane_normal(b, h["bout"], h["bm"])
    X = _unit(np.cross(n_top, n_out))
    lg = float(h.get("gap") or 0.0)
    comps = proj.setdefault("components", {})
    if lid is not None:
        cid_l = h["cid_l"]
        if cid_l == cid_b:
            cid_l = _ensure_own_component(proj, state, lid["id"], _body_name(project, state, lid["id"]), gid)
            created.append(cid_l)
            h["Pl"] = Pb.copy()
            comps[cid_l]["position"] = _position_of(Pb)
        gr = lambda c: c == assembly.ROOT or bool((comps.get(c) or {}).get("grounded"))   # noqa: E731
        if gr(cid_l) and gr(cid_b):
            raise PresetError(f"Both parts are grounded ({_comp_name(proj, cid_b)}, {_comp_name(proj, cid_l)}): unground the lid")
    # leaf / pin parameters (numbers: they are the linked parts' parameter overrides)
    common = {"L": _fmt(v["L"]), "n": str(n), "od": _fmt(v["od"]), "pin": _fmt(v["pin"]), "clear": _fmt(v["clear"]),
              "gap": _fmt(v["gap"]), "standoff": _fmt(standoff), "t": _fmt(v["t"]), "wl": _fmt(v["wl"]),
              "screw": _fmt(v["screw"])}

    def new_comp(name, file, params):
        k = 1
        while f"c{k}" in comps:
            k += 1
        cid = f"c{k}"
        used = {c.get("name") for c in comps.values() if isinstance(c, dict)}
        nm, j = name, 1
        while nm in used:
            j += 1
            nm = f"{name} ({j})"
        comps[cid] = {"name": nm, "source": {"file": _rel(file), "parameters": params}, "grounded": False,
                      "position": {"t": [0, 0, 0], "r": [0, 0, 0]}, "preset": gid}
        created.append(cid)
        return cid
    gtag = gid[1:] if gid[1:].isdigit() else gid
    cA = new_comp(f"Hinge {gtag} leaf A", PIN_LEAF, {**common, "side": "0"})
    cB = new_comp(f"Hinge {gtag} leaf B", PIN_LEAF, {**common, "side": "1"})
    cP = new_comp(f"Hinge {gtag} pin", PIN_PIN, {"d": _fmt(v["pin"]), "L": _fmt(v["L"]), "head": _fmt(v["od"])})
    joints = proj.setdefault("joints", [])

    def add_joint(j):
        j["id"] = _new_joint_id(joints)
        j["preset"] = gid
        joints.append(j)
        return j["id"]
    # a leaf's mounting frame: axis foot, z into the part it sits on, x = -leaf x (so the leaf's plate runs away from
    # the edge: down the base for leaf A, up the lid for leaf B)
    mount = {"kind": "point", "p": [0, 0, 0], "z": [0, 0, -1], "x": [-1, 0, 0]}
    bitem = edge_item(b, h["bedge"])
    # leaf A on the base's outer face, its axis foot half the lid gap above the edge
    jA = add_joint({"name": f"Hinge {gtag} leaf A", "type": "rigid",
                    "a": {"component": cA, "origin": dict(mount)},
                    "b": {"component": cid_b, "origin": {"kind": "edge_mid", "edge": bitem, "face": face_item(b, h["bout"]),
                                                          "xRef": _vec(X)}},
                    "flip": False, "angle": "0", "offset": [0, _g(lg / 2), 0]})
    # the hinge: leaf B turns about the axis (leaf A's x reversed: B's plate points the other way)
    jH = add_joint({"name": f"Hinge {gtag}", "type": "revolute", "axis": "x",
                    "a": {"component": cB, "origin": {"kind": "point", "p": [0, 0, _g(a)], "z": [0, 0, 1], "x": [1, 0, 0]}},
                    "b": {"component": cA, "origin": {"kind": "point", "p": [0, 0, _g(a)], "z": [0, 0, 1], "x": [-1, 0, 0]}},
                    "flip": True, "angle": "0", "offset": [0, 0, 0], "value": {"rot": "0"},
                    "limits": {"rot": {"min": "0", "max": "180", "rest": "0"}}})
    # the pin, head against leaf A's first knuckle, held by leaf A
    jP = add_joint({"name": f"Hinge {gtag} pin", "type": "rigid",
                    "a": {"component": cP, "origin": dict(mount)},
                    "b": {"component": cA, "origin": {"kind": "point", "p": [_g(-v["L"] / 2), 0, _g(a)], "z": [1, 0, 0], "x": [0, 1, 0]}},
                    "flip": False, "angle": "0", "offset": [0, 0, 0]})
    added_j = [jA, jH, jP]
    if lid is not None:
        # the lid hangs on leaf B: its edge frame (X reversed, so leaf B's plate points up the lid) at the lid edge's
        # place relative to the axis foot
        Pl = h["Pl"]
        Xw = Pb[:3, :3] @ X
        out_w, up_w = Pb[:3, :3] @ n_out, Pb[:3, :3] @ n_top
        foot = (Pb @ np.r_[h["bm"], 1])[:3] + up_w * (lg / 2)
        lm_w = (Pl @ np.r_[h["lm"], 1])[:3]
        Fb = np.column_stack([-Xw, up_w, -out_w])         # leaf B mount frame (x, y = z cross x, z) in world
        off = Fb.T @ (lm_w - foot)
        Xl = Pl[:3, :3].T @ (-Xw)
        litem = edge_item(lid, h["ledge"])
        jL = add_joint({"name": f"Hinge {gtag} lid", "type": "rigid",
                        "a": {"component": cid_l, "origin": {"kind": "edge_mid", "edge": litem, "face": face_item(lid, h["lout"]),
                                                              "xRef": _vec(Xl)}},
                        "b": {"component": cB, "origin": dict(mount)},
                        "flip": False, "angle": "0", "offset": _vec(off)})
        added_j.append(jL)
    # captured positions = where the joints put the new parts (no jump when the joints are solved)
    from .. import model
    from . import joints as _joints
    st2, _s, vals2, _e = model.rebuild(proj)
    mats, rep = _joints.solve(proj, vals2, st2)
    bad = [r for r in rep["joints"] if r.get("id") in added_j and r.get("status") == "error"]
    if bad:
        raise PresetError(bad[0].get("message") or "The hinge joints don't solve")
    for c in (cA, cB, cP):
        if c in mats:
            comps[c]["position"] = _position_of(np.asarray(mats[c], float))
    return {"features": [], "joints": added_j, "components": created,
            "bodies": [b["id"]] + ([lid["id"]] if lid is not None else []), "knuckles": n, "leaves": [cA, cB], "pin": cP}


MACROS = {
    "hinge_pip": {"defaults": _hinge_defaults, "expand": _hinge_expand, "prefix": "H"},
    "insert_boss": {"defaults": _boss_defaults, "expand": _boss_expand, "prefix": "B"},
    "lid_lip": {"defaults": _lip_defaults, "expand": _lip_expand, "prefix": "LL"},
    "snap_clip": {"defaults": _clip_defaults, "expand": _clip_expand, "prefix": "SC"},
    "pin_hinge": {"defaults": _pin_defaults, "expand": _pin_expand, "prefix": "PH"},
}


def _drop_state(project):
    state, statuses, values, perrs = _model(project)
    return state, values


def defaults(project, pid, drop) -> dict:
    """{params: {name: expr}, info: {...}} for a preset dropped at `drop` (raises PresetError when it can't go there)."""
    _p, data = load_preset(pid)
    pr = data["preset"]
    state, values = _drop_state(project)
    if pr.get("kind") == "macro":
        mac = MACROS.get(pr.get("macro"))
        if mac is None:
            raise PresetError(f"Unknown macro '{pr.get('macro')}'")
        params, info = mac["defaults"](project, state, values, drop or {}, data)
    else:
        params, info = _part_defaults(project, state, values, drop or {}, data)
    return {"params": params, "info": info, "preset": _summary(pid, data)}


def _summary(pid, data):
    pr = data["preset"]
    return {"id": pr.get("id") or pid, "name": pr.get("name"), "kind": pr.get("kind"), "anchor": pr.get("anchor"),
            "params": pr.get("params") or [], "options": pr.get("options") or []}


def expand(project, pid, drop, params=None, opts=None) -> dict:
    """The project with the preset inserted: {project, group, added}. The input project is not changed."""
    p, data = load_preset(pid)
    pr = data["preset"]
    proj = copy.deepcopy(project)
    state, values = _drop_state(proj)
    opts = dict(opts or {})
    dd = dict(drop or {}, params=params or {})
    if pr.get("kind") == "macro":
        mac = MACROS.get(pr.get("macro"))
        if mac is None:
            raise PresetError(f"Unknown macro '{pr.get('macro')}'")
        base, _info = mac["defaults"](proj, state, values, dd, data)
    else:
        base, _info = _part_defaults(proj, state, values, dd, data)
    exprs = {**base, **{k: str(v) for k, v in (params or {}).items() if k in base and v not in (None, "")}}
    if pr.get("kind") == "macro":
        gid = opts.get("gid") or _new_gid(proj, mac.get("prefix", "P"))
        opts["gid"] = gid
        added = mac["expand"](proj, state, values, drop or {}, data, exprs, opts)
    else:
        gid = opts.get("gid") or _new_gid(proj, "P")
        opts["gid"] = gid
        added = _part_expand(proj, state, values, drop or {}, data, exprs, opts, p)
    proj.setdefault("presets", {})[gid] = {"preset": pr.get("id") or pid, "name": pr.get("name"), "params": exprs,
                                           "added": added}
    return {"project": proj, "group": gid, "added": added}


def remove_group(project, gid) -> dict:
    """The project without preset group `gid` (its features, joints, motion links, parameters and the components it
    made; bodies of removed components go back to the root)."""
    proj = copy.deepcopy(project)
    rec = (proj.get("presets") or {}).get(gid)
    if rec is None:
        raise PresetError(f"No preset group '{gid}'")
    fl = proj.get("features", [])
    keep = [f for f in fl if f.get("preset") != gid]
    rb = proj.get("rollback")
    if rb is not None:
        proj["rollback"] = rb - sum(1 for f in fl[:rb] if f.get("preset") == gid)
    proj["features"] = keep
    jids = {j.get("id") for j in proj.get("joints") or [] if isinstance(j, dict) and j.get("preset") == gid}
    if "joints" in proj:
        proj["joints"] = [j for j in proj["joints"] if not (isinstance(j, dict) and j.get("preset") == gid)]
        if not proj["joints"]:
            proj.pop("joints")
    if proj.get("motionLinks"):
        proj["motionLinks"] = [ln for ln in proj["motionLinks"]
                               if not any((ln.get(s) or {}).get("joint") in jids for s in ("a", "b"))]
    for k in [k for k in (proj.get("parameters") or {}) if k.startswith(gid + "_")]:
        proj["parameters"].pop(k)
    comps = proj.get("components") or {}
    for cid in [c for c, v in comps.items() if isinstance(v, dict) and v.get("preset") == gid]:
        comps.pop(cid)
        if proj.get("activeComponent") == cid:
            proj["activeComponent"] = None
    if "components" in proj and not comps:
        proj.pop("components")
    proj["presets"].pop(gid)
    if not proj["presets"]:
        proj.pop("presets")
    return {"project": proj}


# --------------------------------------------------------------------------- preview

def _preview_project(proj, gid, existing):
    """The expanded project as the drop preview builds it: the preset's pieces stay tool bodies of their own. A
    feature that would join / cut a part that already exists becomes operation new, and the combines that put
    the tool bodies into those parts are left out, so the preview never runs a boolean on the (maybe big) parts.
    Returns (project, {feature id: the operation its body stands for})."""
    out, ops = [], {}
    for f in proj.get("features", []):
        if f.get("preset") != gid:
            out.append(f)
            continue
        if f.get("type") == "combine" and f.get("target") in existing:
            for t in f.get("tools") or []:
                ops[t] = f.get("operation") or "join"
            continue
        op = f.get("operation")
        tg = f.get("targets")
        if op in ("join", "cut", "intersect") and (not tg or all(t in existing for t in tg)):
            f = {k: v for k, v in f.items() if k != "targets"}
            f["operation"] = "new"
            ops[f["id"]] = op
        out.append(f)
    return dict(proj, features=out), ops


def _preview_components(orig, proj, state0, created, existing):
    """The preview keeps the parts in their components: a component the insert made for an existing body (the lid
    moved into its own) is left out, its features run in the body's old component and the joints that use it are
    dropped (closed = where the lid is now). So the features before the preset keep their cache keys and the
    preview re-runs nothing of the model."""
    comps = dict(proj.get("components") or {})
    gone = {c: v for c, v in comps.items() if c in created and set((v or {}).get("bodies") or []) & existing}
    if not gone:
        return proj
    old_of = assembly.body_components(orig, state0)
    to = {c: old_of.get(next(b for b in v["bodies"] if b in existing), assembly.ROOT) for c, v in gone.items()}
    feats = []
    for f in proj["features"]:
        if f.get("component") in to:
            f = dict(f)
            if to[f["component"]]:
                f["component"] = to[f["component"]]
            else:
                f.pop("component")
        feats.append(f)
    out = dict(proj, features=feats)
    if orig.get("components") is not None or len(comps) > len(gone):
        out["components"] = {c: (orig.get("components") or {}).get(c, v) for c, v in comps.items() if c not in gone}
    else:
        out.pop("components", None)
    if out.get("activeComponent") in gone:
        out["activeComponent"] = orig.get("activeComponent")
    js = [j for j in out.get("joints") or [] if not ({(j.get("a") or {}).get("component"), (j.get("b") or {}).get("component")} & set(gone))]
    if js:
        out["joints"] = js
    else:
        out.pop("joints", None)
    return out


def preview(project, pid, drop, params=None, opts=None) -> dict:
    """What the insertion adds, for the drop preview: {group, bodies: [{id, name, key, mesh, component, op}],
    modified: [], op: 'join', placements: {cid: 16 floats} of the new / moved components, status, message}.
    The preset's pieces are shown as tool bodies (op join = material added, cut = removed), not yet joined to /
    cut from the parts (`_preview_project`): cheap on a part with many faces. Meshes are triangles only
    (`service._mesh_only`), in each body's component frame."""
    from .. import service
    ex = expand(project, pid, drop, params, opts)
    gid = ex["group"]
    state0, _v0 = _drop_state(project)
    existing = {b["id"] for b in state0.bodies}
    proj, ops = _preview_project(ex["project"], gid, existing)
    proj = _preview_components(project, proj, state0, ex["added"].get("components") or [], existing)
    state, statuses, values, _e = _model(proj)
    bad = [s for s in statuses if s.get("status") == "error" and any(f.get("id") == s["id"] and f.get("preset") == gid for f in proj["features"])]
    out_b = []
    bmap = assembly.body_components(proj, state)
    for b in state.bodies:
        if b["id"] in existing:
            continue
        fid = re.sub(r"\.\d+$", "", b["id"])
        out_b.append({"id": b["id"], "name": b["name"], "key": "pv:" + b["key"], "component": bmap.get(b["id"]),
                      "op": ops.get(fid, "join"), "mesh": service._mesh_only(b["shape"])})
    mats = assembly.placements(proj, values, state)
    rep = {}
    if proj.get("joints"):
        from . import joints
        rep = {j["id"]: j for j in joints.report(proj, values, state)["joints"]}
    jbad = [r for jid in ex["added"].get("joints") or [] for r in [rep.get(jid)] if r and r.get("status") == "error"]
    status, msg = "ok", ""
    if bad:
        status, msg = "error", "; ".join(f"{s['id']}: {s.get('message')}" for s in bad[:3])
    elif jbad:
        status, msg = "error", jbad[0].get("message", "joint error")
    return {"group": gid, "op": "join", "mode": "before", "tool": None, "bodies": out_b, "modified": [],
            "placements": {cid: assembly.flat(M) for cid, M in mats.items()}, "status": status, "message": msg,
            "added": ex["added"]}


# --------------------------------------------------------------------------- part presets (linked components)

def _part_defaults(project, state, values, drop, data):
    pr = data["preset"]
    params = _params_of(data)
    info = {}
    if pr.get("sizeFrom") == "hole" and drop.get("kind") in ("face", "edge"):
        hole = _hole_at(state, drop)
        if hole is not None:
            info.update(hole["info"])
            params.update(_size_params(pr, hole))
    return params, info


def _hole_at(state, drop):
    """{axis point, dir (into the hole), d (diameter), depth, info} of the hole at a dropped circular edge / cylinder
    face, or None."""
    if drop.get("kind") == "edge":
        b, e = _match_edge(state, drop)
        c = BRepAdaptor_Curve(e)
        if c.GetType() != GeomAbs_Circle:
            return None
        circ = c.Circle()
        o, ax, r = _xyz(circ.Location()), _unit(_xyz(circ.Axis().Direction())), circ.Radius()
        # the hole runs into the body: pick the axis direction whose side holds the cylinder face
        cyl = next((f for f in _adjacent_faces(b, e) if BRepAdaptor_Surface(f).GetType() == GeomAbs_Cylinder), None)
        plane = next((f for f in _adjacent_faces(b, e) if BRepAdaptor_Surface(f).GetType() == GeomAbs_Plane), None)
        if cyl is None:
            return None
        cc = np.asarray(naming._centroid(cyl), float)
        into = ax if float((cc - o) @ ax) > 0 else -ax
        depth = _cyl_length(cyl, ax)
        return {"o": o, "into": into, "d": 2 * r, "depth": depth, "body": b, "edge": e, "face": plane,
                "info": {"holeDiameter": _g(2 * r, 4), "holeDepth": _g(depth, 4)}}
    b, f = _match_face(state, drop)
    s = BRepAdaptor_Surface(f)
    if s.GetType() != GeomAbs_Cylinder:
        return None
    cy = s.Cylinder()
    ax = _unit(_xyz(cy.Axis().Direction()))
    r = cy.Radius()
    # the rim on the side of the drop point (nearest circular edge of the face)
    p = np.asarray(drop.get("point") or naming._centroid(f), float)
    best = None
    from OCP.TopExp import TopExp_Explorer
    ex = TopExp_Explorer(f, TopAbs_EDGE)
    while ex.More():
        e = TopoDS.Edge_s(ex.Current())
        c = BRepAdaptor_Curve(e)
        if c.GetType() == GeomAbs_Circle:
            o = _xyz(c.Circle().Location())
            dd = float(np.linalg.norm(o - p))
            if best is None or dd < best[0]:
                best = (dd, e, o)
        ex.Next()
    if best is None:
        return None
    return _hole_at(state, {"kind": "edge", "body": b["id"], "item": edge_item(b, best[1])})


def _cyl_length(face, ax):
    from OCP.Bnd import Bnd_Box
    from OCP.BRepBndLib import BRepBndLib
    pts = []
    from OCP.TopExp import TopExp_Explorer
    from OCP.TopAbs import TopAbs_VERTEX
    from OCP.BRep import BRep_Tool
    ex = TopExp_Explorer(face, TopAbs_VERTEX)
    while ex.More():
        pts.append(_xyz(BRep_Tool.Pnt_s(TopoDS.Vertex_s(ex.Current()))))
        ex.Next()
    if len(pts) < 2:
        bb = Bnd_Box()
        BRepBndLib.Add_s(face, bb)
        x0, y0, z0, x1, y1, z1 = bb.Get()
        return float(abs(np.array([x1 - x0, y1 - y0, z1 - z0]) @ ax))
    t = [float(p @ ax) for p in pts]
    return max(t) - min(t)


def _size_params(pr, hole):
    """Preset parameters from a hole: `size` (the ISO size whose clearance / close / loose / tap / insert hole is
    nearest the hole), and the per-size values the preset maps in `sizeParams` {param: table key}."""
    d = hole["d"]
    size = None
    for fit in ("medium_c", "fine_c", "coarse_c", "tap", "insert"):
        cands = [(abs(r[fit] - d), k) for k, r in iso_metric.ISO_METRIC.items() if r.get(fit)]
        err, k = min(cands)
        if err <= max(0.12, 0.04 * d):
            size = k
            break
    if size is None:
        size = iso_metric.detect_size(d, True) or iso_metric.detect_size(d, False)
    out = {}
    row = iso_metric.ISO_METRIC.get(size) if size else None
    for name, key in (pr.get("sizeParams") or {}).items():
        if key == "holeD":
            out[name] = _fmt(round(d, 3))
        elif key == "holeDepth":
            out[name] = _fmt(round(hole["depth"], 3))
        elif key == "2depth":
            out[name] = _fmt(round(2 * hole["depth"], 2))
        elif row is None:
            continue
        elif key == "length":
            out[name] = _fmt(_screw_length(row["D"], hole["depth"]))
        elif key in _FASTENER:
            if size in _FASTENER[key]:
                out[name] = _fmt(_FASTENER[key][size])
        elif row.get(key) is not None:
            out[name] = _fmt(row[key])
    if size and "size" in {p["name"] for p in pr.get("params") or []}:
        out["size"] = size
    return out


def size_values(pid, size, hole=None) -> dict:
    """Preset parameters for an ISO size picked in the dialog (the hole's depth keeps the length when known)."""
    _p, data = load_preset(pid)
    pr = data["preset"]
    key = iso_metric.normalize_size(size)
    if key is None:
        raise PresetError(f"Unknown size '{size}'")
    row = iso_metric.ISO_METRIC[key]
    fake = {"d": row["medium_c"], "depth": (hole or {}).get("depth", 2 * row["D"])}
    out = _size_params(pr, fake)
    out["size"] = key
    return out


# ISO 4762 socket head (dk, k), ISO 4032 hex nut (s across flats, m height), ISO 7089 washer (d1, d2, h)
_FASTENER = {
    "headD": {"M2": 3.8, "M2.5": 4.5, "M3": 5.5, "M4": 7.0, "M5": 8.5, "M6": 10.0, "M8": 13.0, "M10": 16.0, "M12": 18.0},
    "headH": {"M2": 2.0, "M2.5": 2.5, "M3": 3.0, "M4": 4.0, "M5": 5.0, "M6": 6.0, "M8": 8.0, "M10": 10.0, "M12": 12.0},
    "socket": {"M2": 1.5, "M2.5": 2.0, "M3": 2.5, "M4": 3.0, "M5": 4.0, "M6": 5.0, "M8": 6.0, "M10": 8.0, "M12": 10.0},
    "nutS": {"M2": 4.0, "M2.5": 5.0, "M3": 5.5, "M4": 7.0, "M5": 8.0, "M6": 10.0, "M8": 13.0, "M10": 16.0, "M12": 18.0},
    "nutM": {"M2": 1.6, "M2.5": 2.0, "M3": 2.4, "M4": 3.2, "M5": 4.7, "M6": 5.2, "M8": 6.8, "M10": 8.4, "M12": 10.8},
    "washD1": {"M2": 2.2, "M2.5": 2.7, "M3": 3.2, "M4": 4.3, "M5": 5.3, "M6": 6.4, "M8": 8.4, "M10": 10.5, "M12": 13.0},
    "washD2": {"M2": 5.0, "M2.5": 6.0, "M3": 7.0, "M4": 9.0, "M5": 10.0, "M6": 12.0, "M8": 16.0, "M10": 20.0, "M12": 24.0},
    "washH": {"M2": 0.3, "M2.5": 0.5, "M3": 0.5, "M4": 0.8, "M5": 1.0, "M6": 1.6, "M8": 1.6, "M10": 2.0, "M12": 2.5},
}
_LENGTHS = [3, 4, 5, 6, 8, 10, 12, 16, 20, 25, 30, 35, 40, 45, 50, 55, 60, 70, 80, 90, 100]


def _screw_length(D, depth):
    """Shortest stock length that reaches through the hole (at least 2 D when the hole is blind and shallow)."""
    need = max(depth, 2 * D)
    return next((L for L in _LENGTHS if L >= need - 1e-6), _LENGTHS[-1])


def _part_expand(proj, state, values, drop, data, exprs, opts, path):
    """A part preset: a linked component of the preset file with the dialog's parameters, attached by its
    joint (rigid by default) to the drop: hole rim (circle centre, axis into the hole) or face point."""
    pr = data["preset"]
    gid = opts["gid"]
    comps = proj.setdefault("components", {})
    k = 1
    while f"c{k}" in comps:
        k += 1
    cid = f"c{k}"
    used = {c.get("name") for c in comps.values() if isinstance(c, dict)}
    base = pr.get("name") or "Part"
    if exprs.get("size"):
        base = f"{base} {exprs['size']}"
        if exprs.get("L") and pr.get("lengthInName"):
            base += f"x{exprs['L']}"
    nm, j = base, 1
    while nm in used:
        j += 1
        nm = f"{base} ({j})"
    src_params = {}
    exposed = {p["name"] for p in pr.get("params") or []}
    for name, v in exprs.items():
        if name == "size" or name not in exposed:
            continue
        src_params[pr.get("paramMap", {}).get(name, name)] = str(v)
    comps[cid] = {"name": nm, "source": {"file": _rel(path), "parameters": src_params}, "grounded": False,
                  "position": {"t": [0, 0, 0], "r": [0, 0, 0]}, "preset": gid}
    origin = _part_origin(pr, path, src_params)
    tgt, tcomp, P = _drop_origin(proj, state, values, drop)
    from . import joints
    try:
        FA = joints.resolve_origin(origin, [], values)
    except joints.JointError as exc:
        raise PresetError(f"The preset's origin is not usable: {exc}") from None
    P = P @ np.linalg.inv(FA)
    # first placement = where the joint puts it (so the part does not jump when the joint is solved)
    comps[cid]["position"] = _position_of(P)
    joints = proj.setdefault("joints", [])
    jid = _new_joint_id(joints)
    jtype = pr.get("joint") or "rigid"
    j = {"id": jid, "name": f"{nm}", "type": jtype, "a": {"component": cid, "origin": _src_origin(origin, cid)},
         "b": {"component": tcomp, "origin": tgt}, "flip": bool(pr.get("flip", False)), "angle": "0",
         "offset": [0, 0, str(exprs.get(pr["offsetParam"], 0)) if pr.get("offsetParam") else 0], "preset": gid}
    if jtype != "rigid":
        j["value"] = {"rot": "0"}
    joints.append(j)
    return {"features": [], "joints": [jid], "components": [cid]}


def _src_origin(origin, cid):
    return copy.deepcopy(origin)


def _part_origin(pr, path, src_params):
    """The part's attach frame as a fixed point frame in its own coordinates: the preset's `origin`, a
    `joint_origin` of the source resolved by building it with the dialog's parameters."""
    origin = pr.get("origin") or {"kind": "point", "p": [0, 0, 0], "z": [0, 0, -1]}
    if origin.get("kind") != "joint_origin":
        return copy.deepcopy(origin)
    from .. import model
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    for k, v in (src_params or {}).items():
        old = (data.setdefault("parameters", {})).get(k)
        data["parameters"][k] = {**old, "expr": v} if isinstance(old, dict) else {"expr": v}
    st, _s, _v, _e = model.rebuild(data)
    jo = (getattr(st, "joint_origins", {}) or {}).get(origin.get("id"))
    if jo is None:
        raise PresetError(f"The preset's anchor '{origin.get('id')}' failed to build")
    M = np.asarray(jo["frame"], float).reshape(4, 4)
    return {"kind": "point", "p": _vec(M[:3, 3]), "z": _vec(M[:3, 2]), "x": _vec(M[:3, 0])}


def _drop_origin(proj, state, values, drop):
    """(joint origin spec on the dropped body, its component, approx world placement of the part)."""
    kind = drop.get("kind")
    if kind == "edge":
        b, e = _match_edge(state, drop)
        c = BRepAdaptor_Curve(e)
        cid = _component_of_body(proj, state, b["id"])
        item = edge_item(b, e)
        if c.GetType() == GeomAbs_Circle:
            hole = _hole_at(state, drop)
            spec = {"kind": "circle_center", "edge": item}
            if hole is not None and hole.get("face") is not None:
                spec["face"] = face_item(b, hole["face"])
        else:
            spec = {"kind": "edge_mid", "edge": item}
    elif kind == "face":
        b, f = _match_face(state, drop)
        cid = _component_of_body(proj, state, b["id"])
        s = BRepAdaptor_Surface(f)
        if s.GetType() == GeomAbs_Cylinder:
            hole = _hole_at(state, drop)
            if hole is None:
                raise PresetError("Drop the part on a hole rim or a flat face")
            item = edge_item(b, hole["edge"])
            spec = {"kind": "circle_center", "edge": item}
            if hole.get("face") is not None:
                spec["face"] = face_item(b, hole["face"])
        else:
            p = np.asarray(drop.get("point") or naming._centroid(f), float)
            n = _plane_normal(b, f, p)
            if n is None:
                raise PresetError("Drop the part on a flat face or a hole")
            spec = {"kind": "point", "p": _vec(p), "z": _vec(n)}
    elif kind == "point":
        cid = assembly.ROOT
        spec = {"kind": "point", "p": _vec(drop.get("point") or [0, 0, 0]), "z": [0, 0, 1]}
    else:
        raise PresetError("Drop the part on a face, an edge or a hole")
    from . import joints
    bodies = [x for x in state.bodies if _component_of_body(proj, state, x["id"]) == cid]
    try:
        F = joints.resolve_origin(spec, bodies, values, getattr(state, "joint_origins", {}))
    except joints.JointError as exc:
        raise PresetError(f"Can't attach there: {exc}") from None
    P = _placement(proj, values, state, cid) @ F @ joints.MATE
    return spec, cid, P


# --------------------------------------------------------------------------- save to library

def _slug(s):
    s = re.sub(r"[^A-Za-z0-9_-]+", "_", str(s or "part")).strip("_")
    return s or "part"


def save_to_library(project, name=None, anchor=None, exposed=None, category=None, description=None) -> dict:
    """Write the project as a user part preset (`library/user/<name>.preset.json`): the project itself plus a preset
    block naming its anchor (a joint_origin feature id, else the origin with Z down) and the exposed parameters
    (default: all). Returns {file, preset}."""
    data = copy.deepcopy(project)
    for k in ("presets", "rollback", "activeComponent", "print"):
        data.pop(k, None)
    params = data.get("parameters") or {}
    names = [n for n in (exposed if exposed is not None else list(params)) if n in params]
    origin = {"kind": "point", "p": [0, 0, 0], "z": [0, 0, -1]}
    if anchor:
        jo = next((f for f in data.get("features", []) if f.get("id") == anchor and f.get("type") == "joint_origin"), None)
        if jo is None:
            raise PresetError(f"Anchor '{anchor}' is not a joint origin of this project")
        origin = {"kind": "joint_origin", "id": anchor}
    nm = name or data.get("name") or "Part"
    pid = "user_" + _slug(nm).lower()
    data["preset"] = {"id": pid, "name": nm, "category": category or "My parts", "kind": "part", "anchor": "face",
                      "description": description or f"Saved from {project.get('name') or 'a project'}",
                      "params": [{"name": n, "label": n, "default": str((params[n] or {}).get("expr", params[n]) if isinstance(params[n], dict) else params[n]),
                                  "hint": (params[n] or {}).get("comment", "") if isinstance(params[n], dict) else ""} for n in names],
                      "origin": origin}
    USER_DIR.mkdir(parents=True, exist_ok=True)
    p = USER_DIR / f"{_slug(nm)}.preset.json"
    p.write_text(json.dumps(data, indent=1), encoding="utf-8")
    return {"file": _rel(p), "preset": _summary(pid, data)}


# --------------------------------------------------------------------------- checks (tests, cadctl)

def min_distance(a, b) -> float:
    d = BRepExtrema_DistShapeShape(a.wrapped if hasattr(a, "wrapped") else a, b.wrapped if hasattr(b, "wrapped") else b)
    d.Perform()
    return float(d.Value()) if d.IsDone() else float("nan")


def hinge_report(project, gid, angles=(0, 45, 90, 135, 180)) -> dict:
    """Checks of an inserted print-in-place hinge (tests / cadctl): the printed clearance measured on the model as
    printed (value of the joint as stored) and the overlap volume of the two parts at each angle.
    {clearance: {base: d(base inside the knuckle cylinder, lid), lid: d(lid inside it, base)},
     overlap: {angle: mm3}, gap: {angle: smallest distance between the parts}, axis: {o, d}}"""
    import cadquery as cq
    from .. import model
    from ..core import analysis
    from . import joints
    rec = (project.get("presets") or {}).get(gid) or {}
    added = rec.get("added") or {}
    state, _st, values, _e = model.rebuild(project)
    jid = (added.get("joints") or [None])[0]
    jr = next(j for j in joints.report(project, values, state)["joints"] if j["id"] == jid)
    j = next(x for x in project["joints"] if x.get("id") == jid)
    bid, lid_id = added["bodies"]
    bodies = {b["id"]: b for b in state.bodies}
    bmap = assembly.body_components(project, state)
    ca, cb = j["a"]["component"], j["b"]["component"]
    R = values[f"{gid}_R"]
    L = values[f"{gid}_L"]
    out = {"clearance": {}, "overlap": {}}

    def placed(angle):
        mats, _rep = joints.solve(project, values, state, overrides={jid: {"rot": angle}} if angle is not None else None)
        M = lambda c: np.asarray(mats.get(c, np.eye(4)), float) if c != assembly.ROOT else np.eye(4)   # noqa: E731
        return (assembly.placed_shape(bodies[bid]["shape"], M(bmap.get(bid, assembly.ROOT))),
                assembly.placed_shape(bodies[lid_id]["shape"], M(bmap.get(lid_id, assembly.ROOT))), mats)

    base_w, lid_w, mats = placed(None)
    F = np.asarray(jr["frameB"], float).reshape(4, 4)
    WB = np.asarray(mats.get(cb, np.eye(4)), float) if cb != assembly.ROOT else np.eye(4)
    Fw = WB @ F
    o, d = Fw[:3, 3], Fw[:3, 0]
    out["axis"] = {"o": _vec(o), "d": _vec(d)}
    cyl = cq.Solid.makeCylinder(R + 1e-3, L + 4, cq.Vector(*(o - d * (L / 2 + 2))), cq.Vector(*d))
    bin_ = base_w.intersect(cyl)
    lin_ = lid_w.intersect(cyl)
    out["clearance"]["base"] = _g(min_distance(bin_, lid_w), 4)
    out["clearance"]["lid"] = _g(min_distance(lin_, base_w), 4)
    for a in angles:
        bw, lw, _m = placed(float(a))
        inter = bw.intersect(lw)
        out["overlap"][a] = _g(inter.Volume() if inter.Solids() else 0.0, 4)
        out.setdefault("gap", {})[a] = _g(min_distance(bw, lw), 4)
    return out
