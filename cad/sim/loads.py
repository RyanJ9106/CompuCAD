"""Load cases: from the project's `simulations` entry to a solver job (app side), and from the job to nodal loads /
supports on the mesh (worker side).

App side (`prepare`, needs the rebuilt state; caller holds service.GEOM_LOCK): picks the body / component, fuses several
bodies into one solid, resolves every support / load face by its name (`tag`) + F2 signature with `refs.resolve_faces`
(so a load case follows parameter changes like any feature), maps the faces to their index in the meshed solid
(TopExp order; after a fuse by geometry), evaluates values with units (`params.quantity`: "5 kg", "2 bar", "1.5 N*m"),
turns directions into vectors in the body's own (component) frame ("down" = world -Z through the component placement)
and writes the solid as BREP. The job is a plain picklable dict; nothing here touches the model or the timeline.

Worker side (`apply`, numpy only): supports and loads onto the Tet10 mesh:
  fixed   all three displacements of every node on the faces = 0 (exact)
  pin     cylindrical faces: radial + axial displacement held (stiff penalty springs), turning about the axis free
  slider  displacement normal to the faces held (penalty), sliding along them free
  force   total force spread evenly over the faces' area; dir "normal" (into the face) | vector | "down" (default for
          weights given in g / kg / lb)
  pressure  p on the faces, + pushes into the face
  torque  T about an axis (default: the axis of the first cylindrical load face), shear traction growing with the
          distance from the axis (sum of moments = T exactly)
  gravity body force rho * g along "down" (or `dir`)
  displacement  prescribed movement of the faces along `dir` (default into the face): exact when `dir` is a world axis,
          else a stiff penalty along `dir` only; the force it needs is reported (`reaction`)
"""
from __future__ import annotations

import hashlib
import json
import math

import numpy as np

from . import SimError

SUPPORT_KINDS = ("fixed", "pin", "slider")
LOAD_KINDS = ("force", "pressure", "torque", "gravity", "displacement")


# =========================================================================== app side
def find(project, sim_id=None):
    sims = project.get("simulations") or []
    if not sims:
        raise SimError("The project has no load cases (simulations)")
    if sim_id is None:
        return sims[0]
    for s in sims:
        if s.get("id") == sim_id or s.get("name") == sim_id:
            return s
    raise SimError(f"Load case '{sim_id}' not found (have: {', '.join(str(s.get('id')) for s in sims)})")


def _bodies_of(project, sim, state):
    from ..core import assembly
    ids = sim.get("bodies")
    if isinstance(ids, str):
        ids = [ids]
    if sim.get("component") is not None and not ids:
        cid = sim["component"]
        bmap = assembly.body_components(project, state)
        ids = [b["id"] for b in state.bodies if bmap.get(b["id"], "") == cid]
        if not ids:
            raise SimError(f"Component '{cid}' has no bodies")
    if not ids:
        vis = [b["id"] for b in state.bodies if (project.get("bodies", {}).get(b["id"], {}).get("visible", True) is not False)]
        if len(vis) != 1:
            raise SimError("Pick the body (or component) to check: the model has " + str(len(vis)) + " visible bodies")
        ids = vis
    out = []
    for i in ids:
        b = state.body(i)
        if b is None:
            b = next((x for x in state.bodies if x.get("name") == i), None)
        if b is None:
            raise SimError(f"Body '{i}' not found")
        out.append(b)
    return out


def _solid(shape):
    import cadquery as cq
    sols = shape.Solids() if hasattr(shape, "Solids") else []
    if len(sols) == 1:
        return sols[0]
    if not sols:
        raise SimError("The body is not a solid")
    raise SimError(f"The bodies form {len(sols)} separate solids: a load case needs one connected part (bodies must touch)")


def _face_map(shape):
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    m = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(shape.wrapped, TopAbs_FACE, m)
    return m


def _faces_on(fmap, face, tol=1e-4):
    """Indices of the faces of a fused solid that lie on `face` (same surface, inside it)."""
    import cadquery as cq
    from OCP.BRepExtrema import BRepExtrema_DistShapeShape
    out = []
    for i in range(1, fmap.Extent() + 1):
        g = cq.Face(fmap.FindKey(i))
        if g.geomType() != face.geomType():
            continue
        c = g.Center()
        v = cq.Vertex.makeVertex(c.x, c.y, c.z)
        d = BRepExtrema_DistShapeShape(v.wrapped, face.wrapped)
        if d.IsDone() and d.Value() < tol:
            # centre of mass of a curved face may lie off it: also probe a point on the face itself
            out.append(i - 1)
            continue
        try:
            p = g.positionAt(0.5, 0.5) if hasattr(g, "positionAt") else None
        except Exception:  # noqa: BLE001
            p = None
        if p is not None:
            d = BRepExtrema_DistShapeShape(cq.Vertex.makeVertex(p.x, p.y, p.z).wrapped, face.wrapped)
            if d.IsDone() and d.Value() < tol:
                out.append(i - 1)
    return out


def _inner_faces(shape, fmap):
    """Indices (in `fmap`) of the faces that bound internal voids of a solid: every face outside its outer shell."""
    from OCP.BRepClass3d import BRepClass3d
    from OCP.TopAbs import TopAbs_FACE
    from OCP.TopExp import TopExp
    from OCP.TopTools import TopTools_IndexedMapOfShape
    outer = BRepClass3d.OuterShell_s(shape.wrapped)
    om = TopTools_IndexedMapOfShape()
    TopExp.MapShapes_s(outer, TopAbs_FACE, om)
    return [i - 1 for i in range(1, fmap.Extent() + 1) if om.FindIndex(fmap.FindKey(i)) == 0]


def _cyl_axis(face):
    from OCP.BRepAdaptor import BRepAdaptor_Surface
    from OCP.GeomAbs import GeomAbs_Cone, GeomAbs_Cylinder
    s = BRepAdaptor_Surface(face.wrapped)
    if s.GetType() == GeomAbs_Cylinder:
        ax = s.Cylinder().Axis()
    elif s.GetType() == GeomAbs_Cone:
        ax = s.Cone().Axis()
    else:
        return None
    p, d = ax.Location(), ax.Direction()
    return [p.X(), p.Y(), p.Z()], [d.X(), d.Y(), d.Z()]


def _planar_normal(face):
    if face.geomType() != "PLANE":
        return None
    n = face.normalAt(face.Center())
    return [n.x, n.y, n.z]


def _unit(v, what):
    v = np.asarray(v, float)
    n = float(np.linalg.norm(v))
    if not np.all(np.isfinite(v)) or n < 1e-12:
        raise SimError(f"{what}: the direction is zero")
    return (v / n).tolist()


def prepare(project, sim, state, values, level=None, size=None, orient=False):
    """Job dict for the worker (see module doc). Raises SimError with a plain message."""
    import cadquery as cq
    from .. import occurrences as occ_mod
    from ..core import naming, refs
    from ..core.state import Ctx, FeatureError
    from ..params import ExpressionError, evaluate, quantity
    from . import materials

    sim = sim or {}
    bodies = _bodies_of(project, sim, state)
    ids = [b["id"] for b in bodies]
    shapes = [_solid(b["shape"]) for b in bodies]
    fused = len(shapes) > 1
    shape = _solid(shapes[0].fuse(*shapes[1:]).clean()) if fused else shapes[0]
    fmap = _face_map(shape)
    nfaces = fmap.Extent()
    tags = None if fused else naming.primary_tags(bodies[0])
    from ..core.ops import shape_bbox
    bb = shape_bbox(shape)     # memoised optimal box (same numbers as shape.BoundingBox(); the tray's takes 0.7 s)
    diag = math.sqrt(bb.xlen ** 2 + bb.ylen ** 2 + bb.zlen ** 2)
    vol = shape.Volume()

    # placement of the body (component frame -> assembly) for "down"
    occs = occ_mod.occurrences(project, state, values, only=ids)
    M = np.asarray(occs[0]["M"], float) if occs else np.eye(4)
    Rinv = M[:3, :3].T
    down = (Rinv @ np.array([0.0, 0.0, -1.0])).tolist()

    mat = materials.get(sim.get("material"), project.get("material"), project)
    pr = sim.get("print") or {}
    ld = pr.get("layerDir", "Z")
    print_key = bodies[0].get("origId") or ids[0]
    rot = (((project.get("print") or {}).get("bodies") or {}).get(print_key) or {}).get("rot")
    if ld == "print":
        layer = (np.asarray(rot, float).reshape(3, 3).T @ np.array([0.0, 0.0, 1.0])).tolist() if rot else [0.0, 0.0, 1.0]
        layer_src = "print" if rot else "Z (no print orientation set)"
    elif isinstance(ld, (list, tuple)):
        layer = _unit([float(evaluate(c, values)) for c in ld], "Layer direction")
        layer_src = "vector"
    else:
        layer = {"X": [1.0, 0, 0], "Y": [0, 1.0, 0]}.get(str(ld).upper(), [0.0, 0.0, 1.0])
        layer_src = str(ld).upper() if str(ld).upper() in ("X", "Y") else "Z"
    # 7B: layered (transversely isotropic) stiffness only when the load case asks for the print orientation / a vector
    # (or print.stiffness = "layered"); old load cases (no print block, or a plain "Z") stay isotropic as in 7.0.
    stiff = str(pr.get("stiffness") or "").lower()
    aniso = bool(mat.get("layered")) and (stiff == "layered" or (stiff != "iso" and (
        (ld == "print" and bool(rot)) or isinstance(ld, (list, tuple)))))
    C = materials.stiffness(mat, layer, aniso).tolist()
    infill = float(evaluate(pr["infill"], values)) if pr.get("infill") not in (None, "") else 100.0
    if pr.get("solid") or not mat.get("layered"):
        infill = 100.0
    walls = float(evaluate(pr["walls"], values)) if pr.get("walls") not in (None, "") else 2.0
    pcfg = {"aniso": aniso, "layerSource": layer_src, "infill": infill, "walls": walls, "pattern": pr.get("pattern") or None,
            "lineWidth": round(float(((project.get("print") or {}).get("printer") or {}).get("nozzle") or 0.4) * 1.1, 4)}
    pcfg["wallT"] = round(walls * pcfg["lineWidth"], 4)

    ctx = Ctx(values)

    def faces_of(entry, what):
        spec = entry.get("faces")
        if spec is None or spec == [] or (isinstance(spec, dict) and not spec.get("items") and not spec.get("selector")
                                          and not spec.get("inner")):
            raise SimError(f"{what}: pick the faces")
        if isinstance(spec, dict) and spec.get("inner"):      # 7C: every face of the internal voids (closed vessel)
            idx = _inner_faces(shape, fmap)
            if not idx:
                raise SimError(f"{what}: the part has no closed inner void (a hollow body); pick the faces of the pocket "
                               "or bore instead")
            return idx, [cq.Face(fmap.FindKey(g + 1)) for g in idx]
        try:
            res = refs.resolve_faces(state, spec)
        except FeatureError as exc:
            raise SimError(f"{what}: {exc}") from exc
        idx, fl = [], []
        for bid, fs in res.items():
            if bid not in ids:
                raise SimError(f"{what}: a picked face is on body '{bid}', not on the part being checked")
            for f in fs:
                k = fmap.FindIndex(f.wrapped) - 1 if not fused else -1
                got = [k] if k >= 0 else _faces_on(fmap, f)
                if not got:
                    raise SimError(f"{what}: a picked face is not on the checked solid")
                for g in got:
                    if g not in idx:
                        idx.append(g)
                        fl.append(cq.Face(fmap.FindKey(g + 1)))
        return idx, fl

    def direction(spec, what, default):
        spec = default if spec in (None, "") else spec
        if isinstance(spec, str):
            s = spec.strip()
            if s.lower() == "normal":
                return "normal"
            if s.lower() == "down":
                return down
            if s.lower() == "up":
                return [-x for x in down]
            ax = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1), "-X": (-1, 0, 0), "-Y": (0, -1, 0), "-Z": (0, 0, -1)}
            if s.upper() in ax:
                return list(map(float, ax[s.upper()]))
            raise SimError(f"{what}: unknown direction '{spec}'")
        if isinstance(spec, (list, tuple)):
            try:
                return _unit([float(evaluate(c, values)) for c in spec], what)
            except ExpressionError as exc:
                raise SimError(f"{what}: {exc}") from exc
        if isinstance(spec, dict):
            try:
                _o, d = refs._axis_from_spec(state, ctx, spec)
            except FeatureError as exc:
                raise SimError(f"{what}: {exc}") from exc
            return _unit([d.x, d.y, d.z], what)
        raise SimError(f"{what}: bad direction")

    def qty(v, what, kinds, default_kind):
        if v is None or v == "":
            raise SimError(f"{what}: missing value")
        try:
            val, kind = quantity(v, values)
        except ExpressionError as exc:
            raise SimError(f"{what}: {exc}") from exc
        kind = kind or default_kind
        if kind not in kinds:
            raise SimError(f"{what}: '{v}' is a {kind}, expected {' or '.join(kinds)}")
        return val, kind

    supports, loads, refine = [], [], []
    for i, s in enumerate(sim.get("supports") or []):
        kind = s.get("kind", "fixed")
        what = f"Support '{s.get('name') or s.get('id') or i + 1}'"
        if s.get("suppressed"):
            continue
        if kind not in SUPPORT_KINDS:
            raise SimError(f"{what}: unknown kind '{kind}' (use {', '.join(SUPPORT_KINDS)})")
        idx, fl = faces_of(s, what)
        e = {"id": s.get("id"), "kind": kind, "faces": idx}
        if kind == "pin":
            axes = [_cyl_axis(f) for f in fl]
            if any(a is None for a in axes):
                raise SimError(f"{what}: a pin support needs cylindrical faces (a hole or a shaft)")
            e["axis"] = axes[0]
        supports.append(e)
        refine += idx
    if not supports:
        raise SimError("Add a support: the part must be held somewhere (Fixed, Pin or Slider on a face)")

    total_force = np.zeros(3)
    load_mag = 0.0
    mass_units = False
    for i, l in enumerate(sim.get("loads") or []):
        kind = l.get("kind", "force")
        what = f"Load '{l.get('name') or l.get('id') or i + 1}'"
        if l.get("suppressed"):
            continue
        if kind not in LOAD_KINDS:
            raise SimError(f"{what}: unknown kind '{kind}' (use {', '.join(LOAD_KINDS)})")
        e = {"id": l.get("id"), "kind": kind}
        if kind == "gravity":
            try:
                g = float(evaluate(l.get("g", 9.81), values))
            except ExpressionError as exc:
                raise SimError(f"{what}: {exc}") from exc
            e["g"] = g
            e["dir"] = direction(l.get("dir"), what, "down")
            if e["dir"] == "normal":
                raise SimError(f"{what}: gravity needs a direction, not 'normal'")
            e["b"] = (np.asarray(e["dir"]) * mat["density"] * 1e-6 * g).tolist()
            total_force += np.asarray(e["b"]) * vol
            loads.append(e)
            continue
        idx, fl = faces_of(l, what)
        e["faces"] = idx
        refine += idx
        if kind == "force":
            val, k = qty(l.get("value"), what, ("force", "mass"), "force")
            mass_units = mass_units or k == "mass"
            e["value"] = val
            e["unit"] = k
            e["dir"] = direction(l.get("dir"), what, "down" if k == "mass" else "normal")
            if e["dir"] != "normal":
                total_force += val * np.asarray(e["dir"])
            load_mag += abs(val)
        elif kind == "pressure":
            e["value"], _k = qty(l.get("value"), what, ("pressure",), "pressure")
        elif kind == "torque":
            e["value"], _k = qty(l.get("value"), what, ("torque",), "torque")
            if l.get("axis") not in (None, ""):
                try:
                    o, d = refs._axis_from_spec(state, ctx, l["axis"])
                except FeatureError as exc:
                    raise SimError(f"{what}: {exc}") from exc
                e["axis"] = [[o.x, o.y, o.z], _unit([d.x, d.y, d.z], what)]
            else:
                ax = next((a for a in (_cyl_axis(f) for f in fl) if a), None)
                if ax is None:
                    raise SimError(f"{what}: give the torque axis (no cylindrical face picked)")
                e["axis"] = [ax[0], _unit(ax[1], what)]
        elif kind == "displacement":
            e["value"], _k = qty(l.get("value"), what, ("length",), "length")
            d = direction(l.get("dir"), what, "normal")
            if d == "normal":
                ns = [_planar_normal(f) for f in fl]
                if any(n is None for n in ns) or any(np.dot(ns[0], n) < 0.999 for n in ns):
                    raise SimError(f"{what}: give a direction (the faces are not one flat face)")
                d = [-x for x in ns[0]]
            e["dir"] = d
            rs = l.get("root")      # 8D: optional faces where the snap-fit strain is read (the clip root)
            if isinstance(rs, dict) and rs.get("items"):
                e["root"] = faces_of({"faces": rs}, what + " root")[0]
        loads.append(e)
    if not loads:
        raise SimError("Add a load (force, weight, pressure, torque, gravity or displacement)")

    level = level or (sim.get("mesh") or {}).get("level") or "draft"
    if size is None:
        sz = (sim.get("mesh") or {}).get("size")
        size = float(evaluate(sz, values)) if sz not in (None, "") else None
    target = float(evaluate(sim.get("safetyTarget", 2), values))

    body_keys = [b.get("key") or b["id"] for b in bodies]
    job = {"sim": sim.get("id"), "name": sim.get("name") or sim.get("id"), "bodies": ids, "nfaces": nfaces,
           "diag": diag, "bbox": [bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax], "volume": vol,
           "level": level, "size": size, "material": mat, "C": C, "layer": layer, "print": pcfg, "printKey": print_key, "supports": supports, "loads": loads,
           "refine": sorted(set(refine)), "tags": tags, "study": sim.get("study") or None, "target": target, "massUnits": mass_units,
           "loadMag": load_mag, "totalForce": total_force.tolist(), "down": down}
    job["modelKey"] = hashlib.sha1(json.dumps(body_keys).encode()).hexdigest()[:16]
    job["key"] = hashlib.sha1(json.dumps({k: v for k, v in job.items() if k not in ("name",)}, sort_keys=True,
                                         default=str).encode()).hexdigest()
    job["bodyKeys"] = body_keys        # after the cache key: the UI compares them with the payload ("out of date")
    job["brep"] = _brep(shape)
    if orient:
        job["orient"] = _orient_options(project, shape, mat, bodies, print_key)
        job["key"] = hashlib.sha1((job["key"] + json.dumps(job["orient"], sort_keys=True)).encode()).hexdigest()
    return job


def _orient_options(project, shape, mat, bodies, print_key, limit=8):
    """Candidate print orientations of the body for "try orientations": the PRINT tab's candidates (printing.py), one per
    layer axis (an axis and its opposite give the same layered material: the cheaper print wins), at most `limit`."""
    from .. import printing
    if len(bodies) != 1:
        raise SimError("Try orientations works on one body: pick a single body for the load case")
    if not mat.get("layered"):
        raise SimError(f"{mat['name']} is not a layered (printed) material: print orientation does not change its strength")
    pr = printing.printer_of(project)
    V, T, P = printing.body_mesh(shape, planar=True)
    cands = printing.orient_candidates(V, T, P, printing._planar_normals(shape), pr)
    cur = printing.rot_of(project, print_key)
    out, axes = [], []
    for cost, R, m in cands:
        d = R.T @ np.array([0.0, 0.0, 1.0])
        if any(abs(float(d @ a)) > 0.9999 for a in axes):
            continue
        axes.append(d)
        out.append({"rot": printing.clean_rot(R), "layer": [round(float(x), 6) for x in d], "cost": round(float(cost), 4),
                    "fits": bool(printing._fits(m["size"], pr["bed"])), "support": round(m["support"], 2),
                    "overhang": round(m["overhang"], 2), "contact": round(m["contact"], 2), "height": round(m["height"], 3)})
        if len(out) >= limit:
            break
    cd = cur.T @ np.array([0.0, 0.0, 1.0])
    cur_rot = ((project.get("print") or {}).get("bodies") or {}).get(print_key, {}).get("rot")
    if not any(abs(float(cd @ np.array(o["layer"]))) > 0.9999 for o in out):
        m = printing.orient_metrics(V, T, cur, pr, P)
        out.append({"rot": printing.clean_rot(cur), "layer": [round(float(x), 6) for x in cd], "cost": None,
                    "fits": bool(printing._fits(m["size"], pr["bed"])), "support": round(m["support"], 2),
                    "overhang": round(m["overhang"], 2), "contact": round(m["contact"], 2), "height": round(m["height"], 3),
                    "current": True})
    for o in out:
        o["current"] = bool(abs(float(cd @ np.array(o["layer"]))) > 0.9999)
        if o["current"] and cur_rot:
            o["rot"] = printing.clean_rot(cur)
    return out


def _brep(shape):
    import os
    import tempfile
    from OCP.BRepTools import BRepTools
    fd, fn = tempfile.mkstemp(suffix=".brep", prefix="simjob_")
    os.close(fd)
    try:
        BRepTools.Write_s(shape.wrapped, fn)
        with open(fn, "rb") as fh:
            return fh.read()
    finally:
        try:
            os.remove(fn)
        except OSError:
            pass


# =========================================================================== worker side
def apply(job, mesh, K, ndof, progress=None):
    """Supports + loads on the mesh: (K with penalty terms, F, fixed dofs, fixed values, groups) where groups =
    {id: dofs} of the exact constraints (reactions) and penalty records for the reaction of displacement loads."""
    con = constraints(job, mesh, K, ndof)
    F, fv = rhs(job, mesh, ndof, con)
    return con["K"], F, con["fd"], fv, con["groups"], con["disp_pen"], con["sg"]


def outward(mesh):
    """Outward signs of the mesh's boundary triangles (computed once per mesh)."""
    from . import fea
    sg = getattr(mesh, "_sg", None)
    if sg is None:
        sg = mesh._sg = fea.outward_signs(mesh.X, mesh.T, mesh.S)
    return sg


def constraint_key(job):
    """What the system matrix depends on besides the mesh and the material: supports and the faces / directions of
    displacement loads (not their values). Loads with the same key share the factorised system (8B)."""
    sup = [[s.get("id"), s["kind"], list(s["faces"]), s.get("axis")] for s in job["supports"]]
    disp = [[l.get("id"), list(l["faces"]), l["dir"]] for l in job["loads"] if l["kind"] == "displacement"]
    return json.dumps([sup, disp], sort_keys=True, default=str)


def _tris(SF, faces):
    m = np.isin(SF, np.asarray(faces, dtype=np.int64))
    if not m.any():
        raise SimError("A load / support face has no mesh triangles")
    return m


def constraints(job, mesh, K, ndof):
    """The load-value independent part (see constraint_key): K + penalty springs (pin, slider, displacement along a
    non-axis direction), the fixed dofs in order (`fd`; fixed supports, then axis-aligned displacement loads), the
    exact groups {id: dofs} for reactions and the displacement penalty records [(id, Kp, surface, dir)]."""
    from . import fea
    X, T, S, SF = mesh.X, mesh.T, mesh.S, mesh.SF
    sg = outward(mesh)
    E = float(job["material"]["E"])
    kpen = 1e3 * E / mesh.h
    fixed = {}
    groups = {}
    extra = None

    def nodes_of(m):
        return np.unique(S[m].ravel())

    for s in job["supports"]:
        m = _tris(SF, s["faces"])
        if s["kind"] == "fixed":
            nd = nodes_of(m)
            d = (3 * nd[:, None] + np.arange(3)).ravel()
            for x in d:
                fixed[int(x)] = 0.0
            groups[s["id"]] = d
            continue
        surf = fea.Surface(X, S[m], sg[m])
        if s["kind"] == "slider":
            n = surf.n
            P = np.einsum("eqi,eqj->eqij", n, n)
        else:  # pin
            o, a = np.asarray(s["axis"][0], float), np.asarray(s["axis"][1], float)
            a = a / np.linalg.norm(a)
            r = surf.P - o
            r = r - np.einsum("eqi,i->eq", r, a)[..., None] * a
            er = r / np.maximum(np.linalg.norm(r, axis=-1), 1e-12)[..., None]
            P = np.einsum("eqi,eqj->eqij", er, er) + np.einsum("i,j->ij", a, a)[None, None]
        Kp = surf.penalty(ndof, P, kpen)
        extra = Kp if extra is None else extra + Kp

    disp_pen = []
    disp_fixed = {}     # load id -> (dofs, sign) of axis-aligned prescribed displacements
    for l in job["loads"]:
        if l["kind"] != "displacement":
            continue
        m = _tris(SF, l["faces"])
        d = np.asarray(l["dir"], float)
        ax = int(np.argmax(np.abs(d)))
        if abs(abs(d[ax]) - 1.0) < 1e-9:
            dd = 3 * nodes_of(m) + ax
            for x in dd:
                fixed[int(x)] = 0.0
            groups[l["id"]] = dd
            disp_fixed[l["id"]] = (dd, float(np.sign(d[ax])))
        else:
            surf = fea.Surface(X, S[m], sg[m])
            P = np.broadcast_to(np.einsum("i,j->ij", d, d), surf.P.shape + (3,))
            Kp = surf.penalty(ndof, P, kpen)
            extra = Kp if extra is None else extra + Kp
            disp_pen.append((l["id"], Kp, surf, d))
    if extra is not None:
        K = K + extra
    fd = np.fromiter(fixed.keys(), dtype=np.int64, count=len(fixed))
    pos = {int(x): i for i, x in enumerate(fd)} if disp_fixed else None
    return {"K": K, "fd": fd, "pos": pos, "groups": groups, "disp_pen": disp_pen, "disp_fixed": disp_fixed, "sg": sg,
            "kpen": kpen}


def rhs(job, mesh, ndof, con):
    """The load-value part: (F (ndof,), prescribed values aligned with con["fd"])."""
    from . import fea
    X, T, S, SF = mesh.X, mesh.T, mesh.S, mesh.SF
    sg = con["sg"]
    kpen = con["kpen"]
    F = np.zeros(ndof)
    fv = np.zeros(len(con["fd"]))
    pen = {r[0]: r for r in con["disp_pen"]}
    for l in job["loads"]:
        if l["kind"] == "gravity":
            F += fea.body_force(X, T, np.asarray(l["b"], float))
            continue
        if l["kind"] == "displacement":
            if l["id"] in con["disp_fixed"]:
                dd, sgn = con["disp_fixed"][l["id"]]
                pos = con["pos"]
                fv[[pos[int(x)] for x in dd]] = float(l["value"] * sgn)
            else:
                _id, _Kp, surf, d = pen[l["id"]]
                F += surf.load(ndof, np.broadcast_to(kpen * l["value"] * d, surf.P.shape))
            continue
        m = _tris(SF, l["faces"])
        surf = fea.Surface(X, S[m], sg[m])
        if l["kind"] == "force":
            A = surf.area()
            if l["dir"] == "normal":
                t = -(l["value"] / A) * surf.n
            else:
                t = np.broadcast_to((l["value"] / A) * np.asarray(l["dir"], float), surf.P.shape)
            F += surf.load(ndof, t)
        elif l["kind"] == "pressure":
            F += surf.load(ndof, -l["value"] * surf.n)
        elif l["kind"] == "torque":
            o, a = np.asarray(l["axis"][0], float), np.asarray(l["axis"][1], float)
            r = surf.P - o
            r = r - np.einsum("eqi,i->eq", r, a)[..., None] * a
            J = float(np.sum(surf.w * np.einsum("eqi,eqi->eq", r, r)))
            if J <= 1e-12:
                raise SimError("Torque: the load faces lie on the axis")
            t = l["value"] / J * np.cross(a, r)
            F += surf.load(ndof, t)
    return F, fv
