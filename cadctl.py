"""CompuCAD command-line tool (build / verify / render / export models from the command line).

  python cadctl.py build   projects/Part.cadproj.json          # rebuild, report features/bodies/params
  python cadctl.py export  projects/Part.cadproj.json -f stl -o exports/part.stl [--bodies Body1 ...] [--separate] [--per-component]
  python cadctl.py render  projects/Part.cadproj.json -o exports/part.png [--view iso|top|front|right|all]
  python cadctl.py sketch  projects/Part.cadproj.json sk1       # solve one sketch, show DOF / conflicts
  python cadctl.py open    projects/Part.cadproj.json          # switch the running app to this project
  python cadctl.py new     "Part name"                         # create an empty project
  python cadctl.py test    tests/regress [-k pattern] [-v]     # rebuild projects, check their "expect" blocks
  python cadctl.py simulate projects/Part.cadproj.json --sim sim1 [--level draft|normal|fine] [--png out.png]
  python cadctl.py slice   projects/Part.cadproj.json [--process NAME] [--filament NAME] [--set [body:]key=value] [-o out.3mf] [--no-run]
  python cadctl.py slice   projects/Part.cadproj.json --compare [--sim sim1]
  python cadctl.py fins    projects/Part.cadproj.json [-o out.3mf] [--gap LAYERS] [--json]      # break-away fins instead of supports
"""
from __future__ import annotations

import argparse
import base64
import json
import re
import sys
import urllib.request
import warnings
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))


def _load(path):
    from cad.service import load_project
    p = Path(path)
    if not p.exists() and not str(p).endswith(".cadproj.json"):
        p = Path(str(p) + ".cadproj.json")
    if not p.is_absolute() and not p.exists():
        p = ROOT / p
    return p, load_project(p)


def cmd_build(a):
    from cad.model import MATERIALS, body_stats, rebuild
    p, proj = _load(a.project)
    state, statuses, values, perrs = rebuild(proj)
    print(f"Project: {proj.get('name')}  ({p})")
    if values:
        print("Parameters: " + ", ".join(f"{k}={v:g}" for k, v in values.items()))
    for k, e in perrs.items():
        print(f"  PARAM ERROR {k}: {e}")
    names = {f.get("id"): f.get("name", f.get("id")) for f in proj.get("features", [])}
    bad = 0
    for s in statuses:
        mark = {"ok": "ok ", "warning": "WARN", "error": "ERR ", "suppressed": "sup ", "rolledback": "rb  "}.get(s["status"], s["status"])
        line = f"  [{mark}] {s['id']:<10} {names.get(s['id'], '')}"
        if s.get("message"):
            line += f"  -> {s['message']}"
        print(line)
        if s["status"] == "error":
            bad += 1
            if a.verbose and s.get("trace"):
                print("        " + s["trace"].replace("\n", "\n        "))
    for fid, sk in state.sketches.items():
        sv = sk["solved"]
        print(f"  sketch {fid}: dof={sv.get('dof')} ok={sv.get('ok')} regions={len(sk['regions'])}"
              + (f" conflicts={sv.get('conflicts')}" if sv.get("conflicts") else ""))
    dens = MATERIALS.get(proj.get("material", "PLA"), 1.24)
    for b in state.bodies:
        st = body_stats(b["shape"], dens)
        sz = " x ".join(f"{v:.2f}" for v in st["size"])
        print(f"  body {b['id']} ({b['name']}): {sz} mm, vol {st['volume']/1000:.3f} cm3, "
              f"mass {st['mass']:.2f} g, solids={st['solids']}, valid={st['valid']}")
    from cad.assembly import joints as _joints   # Stage 5A
    if _joints.has_joints(proj):
        rep = _joints.report(proj, values, state)
        for r in rep["joints"] + rep["rigidGroups"]:
            print(f"  joint {r['id']} ({r.get('name')}) {r.get('type') or 'rigid group'}: {r['status']}"
                  + (f" -> moves {r['child']}" if r.get("child") else "") + (f"  {r['message']}" if r.get("message") else ""))
        for r in rep.get("motionLinks", []):   # Stage 5B
            print(f"  motion link {r['id']} ({r.get('name')}): {r['status']}" + (f"  {r['message']}" if r.get("message") else ""))
    return 1 if bad else 0


def cmd_export(a):
    from cad.service import export_bodies
    _, proj = _load(a.project)
    if a.sketch or a.face_tag:   # 6D: flat DXF of a sketch / a flat face at 1:1
        from cad.service import export_dxf2d
        data, fname = export_dxf2d(proj, {"tag": a.face_tag} if a.face_tag else None, None if a.face_tag else a.sketch)
        out = a.out or str(ROOT / "exports" / fname)
        Path(out).parent.mkdir(parents=True, exist_ok=True)
        Path(out).write_bytes(data)
        print("wrote", out)
        return 0
    out = a.out or str(ROOT / "exports" / f"{proj.get('name', 'export')}.{a.format}")
    for w in export_bodies(proj, a.format, out, a.bodies, a.tolerance, 0.1, a.separate,
                              "component" if a.per_component else None):
        print("wrote", w)
    return 0


def cmd_sketch(a):
    from cad.params import resolve_parameters
    from cad.solver import solve_sketch
    _, proj = _load(a.project)
    f = next((x for x in proj["features"] if x.get("id") == a.sketch), None)
    if not f:
        print("no such sketch")
        return 1
    vals, _ = resolve_parameters(proj.get("parameters", {}))
    r = solve_sketch(f, vals)
    print(json.dumps({k: r[k] for k in ("ok", "error", "dof", "conflicts")}, indent=1))
    free = [p for p, ok in r.get("pointConstrained", {}).items() if not ok]
    print("under-constrained points:", free)
    return 0 if r["ok"] else 1


def cmd_render(a):
    import numpy as np
    from cad.model import rebuild
    from cad.tessellate import mesh_shape
    import vtk

    _, proj = _load(a.project)
    state, statuses, values, _e = rebuild(proj)
    appearance = proj.get("bodies", {})
    colors = ["#8fa9c4", "#c49a6c", "#7fb38f", "#b884b8", "#c4c06c", "#6cbcc4"]
    actors = []
    from cad.core import assembly   # components are drawn at their placement (joints solved)
    mats, bmap = {}, {}
    if assembly.components_of(proj):
        mats = assembly.placements(proj, values, state)
        bmap = assembly.body_components(proj, state)
    for i, b in enumerate(state.bodies):
        ap = appearance.get(b["id"], {})
        if ap.get("visible") is False:
            continue
        m = mesh_shape(b["shape"])
        pos = np.frombuffer(base64.b64decode(m["pos"]), np.float32).reshape(-1, 3)
        nrm = np.frombuffer(base64.b64decode(m["nrm"]), np.float32).reshape(-1, 3)
        M = mats.get(bmap.get(b["id"]))
        if M is not None:
            M = np.asarray(M, float)
            pos = pos @ M[:3, :3].T + M[:3, 3]
            nrm = nrm @ M[:3, :3].T
        idx = np.frombuffer(base64.b64decode(m["idx"]), np.uint32).reshape(-1, 3)
        pts = vtk.vtkPoints()
        for p in pos:
            pts.InsertNextPoint(*map(float, p))
        polys = vtk.vtkCellArray()
        for t in idx:
            polys.InsertNextCell(3)
            for k in t:
                polys.InsertCellPoint(int(k))
        pd = vtk.vtkPolyData()
        pd.SetPoints(pts)
        pd.SetPolys(polys)
        na = vtk.vtkFloatArray()
        na.SetNumberOfComponents(3)
        for n in nrm:
            na.InsertNextTuple3(*map(float, n))
        pd.GetPointData().SetNormals(na)
        mp = vtk.vtkPolyDataMapper()
        mp.SetInputData(pd)
        mp.SetResolveCoincidentTopologyToPolygonOffset()
        act = vtk.vtkActor()
        act.SetMapper(mp)
        col = ap.get("color", colors[i % len(colors)]).lstrip("#")
        act.GetProperty().SetColor(*(int(col[j:j + 2], 16) / 255 for j in (0, 2, 4)))
        act.GetProperty().SetSpecular(0.2)
        act.GetProperty().SetDiffuse(0.85)
        act.GetProperty().SetAmbient(0.15)
        actors.append(act)
        # edges
        ep = np.frombuffer(base64.b64decode(m["edgePos"]), np.float32).reshape(-1, 3)
        if M is not None:
            ep = ep @ M[:3, :3].T + M[:3, 3]
        lp = vtk.vtkPoints()
        for p in ep:
            lp.InsertNextPoint(*map(float, p))
        lines = vtk.vtkCellArray()
        for e in m["edges"]:
            lines.InsertNextCell(e["n"])
            for k in range(e["n"]):
                lines.InsertCellPoint(e["o"] + k)
        ld = vtk.vtkPolyData()
        ld.SetPoints(lp)
        ld.SetLines(lines)
        lm = vtk.vtkPolyDataMapper()
        lm.SetInputData(ld)
        la = vtk.vtkActor()
        la.SetMapper(lm)
        la.GetProperty().SetColor(0.06, 0.08, 0.1)
        la.GetProperty().SetLineWidth(1.5)
        actors.append(la)
    if not actors:
        print("nothing to render")
        return 1
    views = {"iso": (1, -1.2, 0.9), "top": (0, 0, 1), "front": (0, -1, 0), "right": (1, 0, 0),
             "back": (0, 1, 0), "left": (-1, 0, 0), "bottom": (0, 0, -1), "iso2": (-1, 1.2, 0.9)}
    names = ["iso", "top", "front", "right"] if a.view == "all" else [a.view]
    w, h = (int(x) for x in a.size.split("x"))
    rw = vtk.vtkRenderWindow()
    rw.SetOffScreenRendering(1)
    cols = 2 if len(names) > 1 else 1
    rows = (len(names) + 1) // 2 if len(names) > 1 else 1
    rw.SetSize(w, h)
    for i, nm in enumerate(names):
        ren = vtk.vtkRenderer()
        c, r = i % cols, i // cols
        ren.SetViewport(c / cols, 1 - (r + 1) / rows, (c + 1) / cols, 1 - r / rows)
        ren.SetBackground(0.17, 0.19, 0.23)
        ren.SetBackground2(0.27, 0.30, 0.35)
        ren.GradientBackgroundOn()
        for act in actors:
            ren.AddActor(act)
        cam = ren.GetActiveCamera()
        d = views[nm]
        cam.SetFocalPoint(0, 0, 0)
        cam.SetPosition(*d)
        cam.SetViewUp(0, 1, 0) if abs(d[2]) > 0.99 else cam.SetViewUp(0, 0, 1)
        if nm != "iso" and nm != "iso2":
            cam.ParallelProjectionOn()
        ren.ResetCamera()
        cam.Zoom(1.1)
        txt = vtk.vtkTextActor()
        txt.SetInput(nm.upper())
        txt.GetTextProperty().SetFontSize(16)
        txt.GetTextProperty().SetColor(0.85, 0.88, 0.92)
        txt.SetPosition(10, 10)
        ren.AddActor2D(txt)
        rw.AddRenderer(ren)
    rw.Render()
    w2i = vtk.vtkWindowToImageFilter()
    w2i.SetInput(rw)
    w2i.Update()
    out = Path(a.out or ROOT / "exports" / "render.png")
    out.parent.mkdir(parents=True, exist_ok=True)
    wr = vtk.vtkPNGWriter()
    wr.SetFileName(str(out))
    wr.SetInputConnection(w2i.GetOutputPort())
    wr.Write()
    print("wrote", out)
    return 0


# --------------------------------------------------------------------------- regression tests
# A project may carry an "expect" block (a dict, or a list of dicts = named check groups). See tests/regress/README.md.

_GROUP_KEYS = {"name", "xfail", "params", "features", "bodies", "bodyCount", "totalVolume", "totalVolumeTol", "sketches",
               "construction", "components", "joints", "anyOf", "comment"}
_COMPONENT_KEYS = {"bodies", "placement", "tol", "comment"}
_JOINT_KEYS = {"status", "msg~", "msg!~", "child", "values", "tol", "comment"}
_CONSTRUCTION_KEYS = {"normal", "dir", "parallel", "contains", "point", "center", "size", "tol", "comment"}
_BODY_KEYS = {"volume", "tol", "volume<", "volume>", "solids", "faces", "shells", "valid", "bbox", "bboxTol",
              "min", "max", "placedMin", "placedMax", "selfInter", "absent", "comment"}
_FEATURE_KEYS = {"status", "msg~", "msg!~"}
_STATUSES = {"ok", "warning", "error", "suppressed", "rolledback"}


class _SpecError(Exception):
    """The expect block itself is malformed (a broken test, reported as FAIL)."""


class _Actual:
    """Result of one rebuild, with lazily computed per-body measurements."""

    def __init__(self, proj):
        from cad.model import rebuild
        self.error = None
        self.statuses, self.bodies, self.sketches, self.param_errors = {}, {}, {}, {}
        self.order, self.body_ids = [], []
        self._stats = {}
        try:
            state, statuses, _values, perrs = rebuild(proj)
        except Exception as exc:  # noqa: BLE001
            self.error = f"rebuild() raised {exc.__class__.__name__}: {exc}"
            return
        self.param_errors = dict(perrs or {})
        self.statuses = {s["id"]: s for s in statuses}
        self.order = [s["id"] for s in statuses]
        for b in state.bodies:
            self.bodies[b["id"]] = b
        for b in state.bodies:  # allow lookup by display name too (ids win)
            self.bodies.setdefault(b.get("name"), b)
        self.body_ids = [b["id"] for b in state.bodies]
        self.sketches = dict(getattr(state, "sketches", {}) or {})
        self.planes, self.axes = dict(state.planes), dict(state.axes)
        self.points = dict(getattr(state, "points", {}) or {})
        self.cdisplay = dict(getattr(state, "cdisplay", {}) or {})
        # Stage 5.0 components: body -> component and component placements (4x4)
        from cad.core import assembly
        self.body_comp = assembly.body_components(proj, state)
        try:
            self.placements = assembly.placements(proj, _values, state)
        except Exception as exc:  # noqa: BLE001
            self.placements = {}
            self.error = f"placements failed: {exc.__class__.__name__}: {exc}"
        self.joints = {}
        try:   # Stage 5A joint / rigid group statuses
            from cad.assembly import joints as _joints
            if _joints.has_joints(proj):
                rep = _joints.report(proj, _values, state)
                self.joints = {str(r["id"]): r for r in rep["joints"] + rep["rigidGroups"] + rep.get("motionLinks", [])}
        except Exception as exc:  # noqa: BLE001
            self.error = f"joints failed: {exc.__class__.__name__}: {exc}"

    def stat(self, bid, key):
        cache = self._stats.setdefault(bid, {})
        if key in cache:
            return cache[key]
        sh = self.bodies[bid]["shape"]
        if key == "volume":
            v = sh.Volume()
        elif key == "solids":
            v = len(sh.Solids())
        elif key == "faces":
            v = len(sh.Faces())
        elif key == "shells":
            v = len(sh.Shells())
        elif key == "valid":
            v = bool(sh.isValid())
        elif key == "bb":
            bb = sh.BoundingBox()
            v = (bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax)
        elif key == "placedBb":   # bounding box in assembly coordinates (component placement applied)
            from cad.core import assembly
            M = self.placements.get(self.body_comp.get(bid))
            bb = assembly.placed_shape(sh, M).BoundingBox()
            v = (bb.xmin, bb.ymin, bb.zmin, bb.xmax, bb.ymax, bb.zmax)
        elif key == "selfInter":
            from OCP.BOPAlgo import BOPAlgo_ArgumentAnalyzer
            an = BOPAlgo_ArgumentAnalyzer()
            an.SetShape1(sh.wrapped)
            an.SelfInterMode = True
            an.Perform()
            v = bool(an.HasFaulty())
        else:
            raise KeyError(key)
        cache[key] = v
        return v

    def describe(self, bid):
        bb = self.stat(bid, "bb")
        size = "x".join(f"{bb[i + 3] - bb[i]:.3f}" for i in range(3))
        return (f"body {bid}: volume={self.stat(bid, 'volume'):.3f} size={size} solids={self.stat(bid, 'solids')} "
                f"faces={self.stat(bid, 'faces')} valid={self.stat(bid, 'valid')}")


def _check_feature(act, fid, spec):
    if isinstance(spec, (str, list)):
        spec = {"status": spec}
    if not isinstance(spec, dict):
        raise _SpecError(f"feature '{fid}': expectation must be a status string, list or object")
    bad = set(spec) - _FEATURE_KEYS
    if bad:
        raise _SpecError(f"feature '{fid}': unknown key(s) {sorted(bad)}")
    st = act.statuses.get(fid)
    if st is None:
        return [f"feature '{fid}' is not in the timeline"]
    out = []
    msg = st.get("message") or ""
    if "status" in spec:
        allowed = [spec["status"]] if isinstance(spec["status"], str) else list(spec["status"])
        if set(allowed) - _STATUSES:
            raise _SpecError(f"feature '{fid}': unknown status {sorted(set(allowed) - _STATUSES)}")
        if st["status"] not in allowed:
            out.append(f"feature {fid}: status {st['status']} (expected {'|'.join(allowed)})" + (f" msg={msg[:160]!r}" if msg else ""))
    if "msg~" in spec and not re.search(spec["msg~"], msg):
        out.append(f"feature {fid}: message {msg[:160]!r} does not match /{spec['msg~']}/")
    if "msg!~" in spec and re.search(spec["msg!~"], msg):
        out.append(f"feature {fid}: message {msg[:160]!r} matches forbidden /{spec['msg!~']}/")
    return out


def _check_body(act, bid, spec):
    if spec is None:
        spec = {"absent": True}
    if not isinstance(spec, dict):
        raise _SpecError(f"body '{bid}': expectation must be an object or null")
    bad = set(spec) - _BODY_KEYS
    if bad:
        raise _SpecError(f"body '{bid}': unknown key(s) {sorted(bad)}")
    for k in ("volume", "tol", "volume<", "volume>", "bboxTol", "solids", "faces", "shells"):
        if k in spec and (isinstance(spec[k], bool) or not isinstance(spec[k], (int, float))):
            raise _SpecError(f"body '{bid}': '{k}' must be a number")
    if spec.get("absent"):
        return [f"body {bid} exists but should be absent"] if bid in act.bodies else []
    if bid not in act.bodies:
        return [f"body {bid} missing (bodies: {', '.join(act.body_ids) or 'none'})"]
    out = []
    try:
        if "volume" in spec:
            v, e = act.stat(bid, "volume"), float(spec["volume"])
            tol = float(spec.get("tol", 1e-3))
            if not abs(v - e) <= tol * max(abs(e), 1.0):
                out.append(f"body {bid}: volume {v:.4f} != {e:g} (rel tol {tol:g})")
        if "volume<" in spec and not act.stat(bid, "volume") < float(spec["volume<"]):
            out.append(f"body {bid}: volume {act.stat(bid, 'volume'):.4f} is not < {spec['volume<']}")
        if "volume>" in spec and not act.stat(bid, "volume") > float(spec["volume>"]):
            out.append(f"body {bid}: volume {act.stat(bid, 'volume'):.4f} is not > {spec['volume>']}")
        for k in ("solids", "faces", "shells"):
            if k in spec and act.stat(bid, k) != int(spec[k]):
                out.append(f"body {bid}: {k} {act.stat(bid, k)} != {spec[k]}")
        if "valid" in spec and act.stat(bid, "valid") != bool(spec["valid"]):
            out.append(f"body {bid}: valid {act.stat(bid, 'valid')} != {spec['valid']}")
        btol = float(spec.get("bboxTol", 0.01))
        bb = act.stat(bid, "bb") if any(k in spec for k in ("bbox", "min", "max")) else None
        pb = act.stat(bid, "placedBb") if any(k in spec for k in ("placedMin", "placedMax")) else None
        for k, got in (("bbox", None if bb is None else [bb[i + 3] - bb[i] for i in range(3)]),
                       ("min", None if bb is None else list(bb[:3])), ("max", None if bb is None else list(bb[3:])),
                       ("placedMin", None if pb is None else list(pb[:3])), ("placedMax", None if pb is None else list(pb[3:]))):
            if k not in spec:
                continue
            exp = spec[k]
            if not (isinstance(exp, list) and len(exp) == 3
                    and all(e is None or (isinstance(e, (int, float)) and not isinstance(e, bool)) for e in exp)):
                raise _SpecError(f"body '{bid}': '{k}' must be [x, y, z] (null = don't care)")
            if any(e is not None and not abs(g - float(e)) <= btol + 1e-6 * abs(float(e)) for g, e in zip(got, exp)):
                out.append(f"body {bid}: {k} [{', '.join(f'{g:.3f}' for g in got)}] != {exp} (tol {btol:g})")
        if "selfInter" in spec and act.stat(bid, "selfInter") != bool(spec["selfInter"]):
            out.append(f"body {bid}: selfInter (BOPAlgo_ArgumentAnalyzer faulty) {act.stat(bid, 'selfInter')} != {spec['selfInter']}")
    except _SpecError:
        raise
    except Exception as exc:  # noqa: BLE001  (measuring a corrupt shape can throw)
        out.append(f"body {bid}: measuring failed: {exc.__class__.__name__}: {exc}")
    return out


def _check_component(act, cid, spec):
    """Stage 5.0: {"bodies": [ids] (exact set, "" = root component), "placement": [16 floats row-major], "tol"}."""
    if not isinstance(spec, dict):
        raise _SpecError(f"component '{cid}': expectation must be an object")
    bad = set(spec) - _COMPONENT_KEYS
    if bad:
        raise _SpecError(f"component '{cid}': unknown key(s) {sorted(bad)}")
    out = []
    if "bodies" in spec:
        if not isinstance(spec["bodies"], list):
            raise _SpecError(f"component '{cid}': 'bodies' must be a list")
        got = sorted(b for b in act.body_ids if act.body_comp.get(b, "") == cid)
        if got != sorted(spec["bodies"]):
            out.append(f"component {cid!r}: bodies {got} != {sorted(spec['bodies'])}")
    if "placement" in spec:
        exp = spec["placement"]
        if not (isinstance(exp, list) and len(exp) == 16 and all(isinstance(e, (int, float)) for e in exp)):
            raise _SpecError(f"component '{cid}': 'placement' must be 16 numbers (row-major 4x4)")
        import numpy as np
        M = act.placements.get(cid, np.eye(4)) if cid else np.eye(4)
        tol = float(spec.get("tol", 1e-6))
        got = np.asarray(M, float).reshape(-1)
        if not np.allclose(got, np.asarray(exp, float), atol=tol):
            out.append(f"component {cid!r}: placement {[round(float(x), 6) for x in got]} != {exp} (tol {tol:g})")
    return out


def _check_joint(act, jid, spec):
    """Stage 5A: {"status": ok|error|suppressed, "msg~": regex, "msg!~": regex, "child": cid (the side it moves)}
    for a joint, rigid group or motion link id (a plain string = status); "values": {key: n} = the solved DOF values
    (after limits and motion links, within "tol")."""
    import re
    if isinstance(spec, str):
        spec = {"status": spec}
    if not isinstance(spec, dict):
        raise _SpecError(f"joint '{jid}': expectation must be an object or a status")
    bad = set(spec) - _JOINT_KEYS
    if bad:
        raise _SpecError(f"joint '{jid}': unknown key(s) {sorted(bad)}")
    r = act.joints.get(jid)
    if r is None:
        return [f"joint {jid} not in the joint report"]
    out = []
    if "status" in spec and r.get("status") != spec["status"]:
        out.append(f"joint {jid}: status {r.get('status')!r} != {spec['status']!r}" + (f" ({r.get('message')})" if r.get("message") else ""))
    msg = r.get("message") or ""
    if "msg~" in spec and not re.search(spec["msg~"], msg):
        out.append(f"joint {jid}: message {msg!r} !~ {spec['msg~']!r}")
    if "msg!~" in spec and re.search(spec["msg!~"], msg):
        out.append(f"joint {jid}: message {msg!r} matches {spec['msg!~']!r}")
    if "child" in spec and r.get("child") != spec["child"]:
        out.append(f"joint {jid}: moves {r.get('child')!r} != {spec['child']!r}")
    for k, e in (spec.get("values") or {}).items():   # Stage 5B: solved (clamped, linked) DOF values
        got = (r.get("values") or {}).get(k)
        if got is None or abs(got - float(e)) > float(spec.get("tol", 1e-4)):
            out.append(f"joint {jid}: value {k} {got!r} != {e!r}")
    return out


def _check_construction(act, fid, spec):
    """Construction plane / axis / point geometry (2H). Positions within `tol` (default 0.01 mm), directions
    within 1e-4. plane: normal, parallel (normal up to sign), contains [[x,y,z]...] (points on the plane),
    center / size (display rectangle); axis: dir, parallel, contains (points on the line); point: point."""
    import numpy as np
    if not isinstance(spec, dict):
        raise _SpecError(f"construction '{fid}': expectation must be an object")
    bad = set(spec) - _CONSTRUCTION_KEYS
    if bad:
        raise _SpecError(f"construction '{fid}': unknown key(s) {sorted(bad)}")
    tol = float(spec.get("tol", 0.01))
    out = []
    fmt = lambda v: "[" + ", ".join(f"{x:.4f}" for x in v) + "]"  # noqa: E731
    near = lambda a, b, t: float(np.linalg.norm(np.asarray(a, float) - np.asarray(b, float))) <= t  # noqa: E731
    disp = act.cdisplay.get(fid, {})
    if fid in act.planes:
        pl = act.planes[fid]
        o, n = np.asarray(pl.origin), np.asarray(pl.normal)
        if "normal" in spec and not near(n, spec["normal"], 1e-4):
            out.append(f"plane {fid}: normal {fmt(n)} != {spec['normal']}")
        if "parallel" in spec and not (near(n, spec["parallel"], 1e-4) or near(-n, spec["parallel"], 1e-4)):
            out.append(f"plane {fid}: normal {fmt(n)} is not parallel to {spec['parallel']}")
        for p in spec.get("contains", []):
            dist = abs(float((np.asarray(p, float) - o) @ n))
            if dist > tol:
                out.append(f"plane {fid}: point {p} is {dist:.4f} mm off the plane")
        if "center" in spec and not near(disp.get("center", [1e9] * 3), spec["center"], tol):
            out.append(f"plane {fid}: display center {fmt(disp.get('center', []))} != {spec['center']}")
        if "size" in spec and not near(disp.get("size", [1e9, 1e9]), spec["size"], tol):
            out.append(f"plane {fid}: display size {fmt(disp.get('size', []))} != {spec['size']}")
    elif fid in act.axes:
        o, d = act.axes[fid]
        o, d = np.array([o.x, o.y, o.z]), np.array([d.x, d.y, d.z])
        if "dir" in spec and not near(d, spec["dir"], 1e-4):
            out.append(f"axis {fid}: dir {fmt(d)} != {spec['dir']}")
        if "parallel" in spec and not (near(d, spec["parallel"], 1e-4) or near(-d, spec["parallel"], 1e-4)):
            out.append(f"axis {fid}: dir {fmt(d)} is not parallel to {spec['parallel']}")
        for p in spec.get("contains", []):
            w = np.asarray(p, float) - o
            dist = float(np.linalg.norm(w - (w @ d) * d))
            if dist > tol:
                out.append(f"axis {fid}: point {p} is {dist:.4f} mm off the axis")
    elif fid in act.points:
        if "point" in spec and not near(act.points[fid], spec["point"], tol):
            out.append(f"point {fid}: {fmt(act.points[fid])} != {spec['point']}")
    else:
        out.append(f"construction {fid}: no plane, axis or point with that id was built")
    return out


def _check_group(act, g):
    """Returns a list of mismatch strings (empty = the group's expectations hold)."""
    if not isinstance(g, dict):
        raise _SpecError("each expect group must be an object")
    bad = set(g) - _GROUP_KEYS
    if bad:
        raise _SpecError(f"unknown expect key(s) {sorted(bad)}")
    for k in ("totalVolume", "totalVolumeTol", "bodyCount"):
        if k in g and (isinstance(g[k], bool) or not isinstance(g[k], (int, float))):
            raise _SpecError(f"'{k}' must be a number")
    for k in ("features", "bodies", "sketches", "params", "construction", "components", "joints"):
        if k in g and not isinstance(g[k], dict):
            raise _SpecError(f"'{k}' must be an object")
    if act.error:
        return [act.error]
    out = [f"parameter error {k}: {e}" for k, e in act.param_errors.items()]
    feats = g.get("features") or {}
    for fid, spec in feats.items():
        if fid != "*":
            out += _check_feature(act, fid, spec)
    if "*" in feats:
        for fid in act.order:
            if fid not in feats:
                out += _check_feature(act, fid, feats["*"])
    bodies = g.get("bodies") or {}
    for bid, spec in bodies.items():
        if bid != "*":
            out += _check_body(act, bid, spec)
    if "*" in bodies:
        for bid in act.body_ids:
            out += _check_body(act, bid, bodies["*"])
    if "totalVolume" in g:
        try:
            tv = sum(act.stat(bid, "volume") for bid in act.body_ids)
        except Exception as exc:  # noqa: BLE001
            tv = float("nan")
            out.append(f"totalVolume: measuring failed: {exc}")
        e, tol = float(g["totalVolume"]), float(g.get("totalVolumeTol", 1e-3))
        if not abs(tv - e) <= tol * max(abs(e), 1.0):
            out.append(f"totalVolume {tv:.4f} != {e:g} (rel tol {tol:g})")
    if "bodyCount" in g and len(act.body_ids) != int(g["bodyCount"]):
        out.append(f"bodyCount {len(act.body_ids)} != {g['bodyCount']} (bodies: {', '.join(act.body_ids) or 'none'})")
    for sid, spec in (g.get("sketches") or {}).items():
        sk = act.sketches.get(sid)
        if sk is None:
            out.append(f"sketch {sid} was not solved")
            continue
        sv = sk.get("solved", {})
        if not isinstance(spec, dict):
            raise _SpecError(f"sketch '{sid}': expectation must be an object")
        for k, e in spec.items():
            if k not in ("dof", "ok", "regions"):
                raise _SpecError(f"sketch '{sid}': unknown key '{k}'")
            got = len(sk.get("regions", [])) if k == "regions" else sv.get(k)
            if got != e:
                out.append(f"sketch {sid}: {k} {got!r} != {e!r}")
    for cid, spec in (g.get("construction") or {}).items():
        out += _check_construction(act, cid, spec)
    for cid, spec in (g.get("components") or {}).items():
        out += _check_component(act, cid, spec)
    for jid, spec in (g.get("joints") or {}).items():
        out += _check_joint(act, jid, spec)
    if "anyOf" in g:
        alts = g["anyOf"]
        if not isinstance(alts, list) or not alts:
            raise _SpecError("'anyOf' must be a non-empty list of expectation objects")
        results = []
        for alt in alts:
            if not isinstance(alt, dict):
                raise _SpecError("'anyOf' alternatives must be objects")
            if {"name", "xfail", "params"} & set(alt):
                raise _SpecError("'anyOf' alternatives may not set name/xfail/params")
            results.append(_check_group(act, alt))
        if all(results):
            out.append("no anyOf alternative holds: " + " || ".join("; ".join(r) for r in results))
    return out


def _with_params(proj, params):
    import copy
    if not params:
        return proj
    p = copy.deepcopy(proj)
    for k, v in params.items():
        if k not in p.get("parameters", {}):
            raise _SpecError(f"params: '{k}' is not a parameter of this project")
        p["parameters"][k] = dict(p["parameters"][k], expr=str(v))
    return p


def _collect(paths):
    files = []
    for s in paths:
        p = Path(s)
        if not p.is_absolute() and not p.exists():
            p = ROOT / p
        if p.is_dir():
            files += sorted(p.rglob("*.cadproj.json"))
        elif p.exists():
            files.append(p)
        else:
            raise FileNotFoundError(s)
    seen, out = set(), []
    for f in files:
        if f.resolve() not in seen:
            seen.add(f.resolve())
            out.append(f)
    return out


def cmd_test(a):
    import faulthandler
    import time
    from cad.service import load_project

    try:
        files = _collect(a.paths)
    except FileNotFoundError as exc:
        print(f"no such file or directory: {exc}")
        return 2
    rx = re.compile(a.pattern, re.I) if a.pattern else None
    counts = {"PASS": 0, "FAIL": 0, "XFAIL": 0, "XPASS": 0}
    skipped, nfiles, t0 = [], 0, time.time()
    failures, xpasses = [], []
    for f in files:
        stem = f.name[: -len(".cadproj.json")] if f.name.endswith(".cadproj.json") else f.stem
        try:
            proj = load_project(f)
        except Exception as exc:  # noqa: BLE001
            if rx and not rx.search(stem):
                continue
            print(f"{stem:<44} FAIL (cannot load: {exc})")
            nfiles += 1
            counts["FAIL"] += 1
            failures.append(stem)
            continue
        exp = proj.get("expect")
        if exp is not None and not isinstance(exp, (list, dict)):
            exp = [exp]  # reported below as a malformed group
        groups = exp if isinstance(exp, list) else ([exp] if isinstance(exp, dict) else [])
        named = []
        for i, g in enumerate(groups):
            nm = (g.get("name") if isinstance(g, dict) else None) or ("expect" if len(groups) == 1 else f"#{i + 1}")
            named.append((nm, g))
        if rx:
            named = [(n, g) for n, g in named if rx.search(stem) or rx.search(n)]
            if not named and not rx.search(stem):
                continue
        if not named:
            skipped.append(stem)
            continue
        nfiles += 1
        print(f"{stem:<44}", end=" ", flush=True)
        faulthandler.dump_traceback_later(a.timeout, exit=True)
        tf = time.time()
        builds, lines, details = {}, [], []
        with warnings.catch_warnings(record=True) as caught:
            warnings.simplefilter("always")
            for nm, g in named:
                xf = None
                try:
                    if not isinstance(g, dict):
                        raise _SpecError("each expect group must be an object")
                    xf = g.get("xfail")
                    if xf is not None and not (isinstance(xf, str) and xf.strip()):
                        raise _SpecError("'xfail' must be a non-empty reason string")
                    params = g.get("params") or {}
                    key = json.dumps(params, sort_keys=True)
                    if key not in builds:
                        builds[key] = _Actual(_with_params(proj, params))
                    act = builds[key]
                    mism = _check_group(act, g)
                    hard = bool(act.error)  # rebuild() itself crashed: never an expected failure
                except _SpecError as exc:
                    mism, hard = [f"bad expect block: {exc}"], True
                except Exception as exc:  # noqa: BLE001  (e.g. a non-numeric value in the expect block)
                    mism, hard = [f"harness error: {exc.__class__.__name__}: {exc}"], True
                if mism:
                    outcome = "XFAIL" if xf and not hard else "FAIL"
                else:
                    outcome = "XPASS" if xf else "PASS"
                counts[outcome] += 1
                lines.append(f"{outcome} {nm}")
                if outcome == "FAIL":
                    failures.append(f"{stem}::{nm}")
                if outcome == "XPASS":
                    xpasses.append(f"{stem}::{nm}")
                show = outcome == "FAIL" or (a.verbose and outcome == "XFAIL")
                if show or outcome == "XPASS":
                    hdr = f"    {nm}: {outcome}" + (f"  [xfail: {xf}]" if xf else "")
                    if outcome == "XPASS":
                        hdr += "  <- now passes: if the fix is intended, remove the xfail marker"
                    details.append(hdr)
                if show:
                    details += [f"      - {m}" for m in mism]
        faulthandler.cancel_dump_traceback_later()
        print(" | ".join(lines) + f"  ({time.time() - tf:.1f}s)")
        if a.verbose:
            for key, act in builds.items():
                tag = "" if key == "{}" else f" params={key}"
                for fid in getattr(act, "order", []):
                    st = act.statuses[fid]
                    if st["status"] != "ok" or st.get("message"):
                        details.append(f"    feature {fid}{tag}: {st['status']} {(st.get('message') or '')[:200]}")
                for bid in getattr(act, "body_ids", []):
                    try:
                        details.append(f"    {act.describe(bid)}{tag}")
                    except Exception as exc:  # noqa: BLE001
                        details.append(f"    body {bid}{tag}: cannot measure ({exc})")
            details += [f"    python warning: {str(w.message)[:200]}" for w in caught]
        for d in details:
            print(d)
    dt = time.time() - t0
    if skipped:
        print(f"skipped (no expect block): {', '.join(skipped)}")
    total = sum(counts.values())
    print(f"== {nfiles} files, {total} checks: {counts['PASS']} passed, {counts['FAIL']} failed, "
          f"{counts['XFAIL']} xfailed (known bugs), {counts['XPASS']} xpassed in {dt:.1f}s ==")
    if failures:
        print("FAILED: " + ", ".join(failures))
    if xpasses:
        print("XPASSED (stale xfail markers): " + ", ".join(xpasses))
    if total == 0:
        print("no test cases collected")
        return 1
    return 1 if counts["FAIL"] or (a.strict and counts["XPASS"]) else 0


def _post(url):
    req = urllib.request.Request(url, method="POST")
    with urllib.request.urlopen(req, timeout=5) as r:
        return r.read().decode()


def cmd_open(a):
    p, _ = _load(a.project)
    rel = str(p.relative_to(ROOT)).replace("\\", "/") if p.is_relative_to(ROOT) else str(p)
    print(_post(f"http://127.0.0.1:{a.port}/api/open?path={urllib.request.quote(rel)}"))
    return 0


def cmd_new(a):
    from cad.service import PROJECTS, new_project, save_project
    p = PROJECTS / f"{a.name}.cadproj.json"
    if p.exists():
        print("exists:", p)
        return 1
    save_project(p, new_project(a.name))
    print("created", p)
    return 0


# --------------------------------------------------------------------------- strength check (Stage 7)
def cmd_simulate(a):
    import time as _time
    from cad import service
    from cad.sim import SimError
    if a.in_process:
        import os
        os.environ["FORGE_SIM_WORKER"] = "0"
    _, proj = _load(a.project)
    t0 = _time.perf_counter()
    try:
        if a.sweep:
            return _simulate_sweep(a, proj)
        run = service.sim_orient if a.orient else service.sim_run
        st = run(proj, a.sim, a.level, a.size, a.limit, wait=True)
    except SimError as exc:
        print("error:", exc)
        return 1
    finally:
        from cad.sim import worker
        worker.shutdown()
    wall = _time.perf_counter() - t0
    if st["status"] != "done":
        print(f"{st['status']}: {st.get('error') or st.get('message')}")
        return 1
    r = st["result"]
    sm, mi = r["summary"], r["mesh"]
    if r.get("orient"):
        print(f"Try orientations ({sm['material']['name']}; {mi['level']}: {mi['ne']} elements): {sm['text']}")
        for o in r["options"]:
            sf = "inf" if o["sf"] is None else f"{o['sf']:.3g}"
            ml = (o.get("maxLoad") or {}).get("text") or ""
            print(f"  #{o['rank'] + 1} layers along [{', '.join(f'{x:.2f}' for x in o['layer'])}]  safety {sf} ({o['mode']})  "
                  f"max load {ml}  deflection {o['deflection']:.3g} mm  support {o['support']:.0f}"
                  + ("  [current]" if o.get("current") else "") + ("" if o["fits"] else "  [does not fit the bed]"))
        print(f"  time: wall {wall:.2f} s")
        if a.apply:
            _write_orient(a, r)
        return 0
    loc = lambda d: (d.get("tag") or (f"face {d['face']}" if d.get("face") is not None else "")) + " (" + ", ".join(f"{x:.2f}" for x in d["p"]) + ")"  # noqa: E731
    mat = sm["material"]
    print(f"Load case {r.get('sim')} ({mat['name']} E {mat['E']:g} MPa, strength {mat['strength']:g} / {mat['strengthZ']:g} across layers, "
          f"{mat['source']}; {mi['level']}: {mi['ne']} elements, {mi['nn']} nodes, h {mi['h']} mm)")
    print("  " + sm["text"][0].upper() + sm["text"][1:])
    print(f"  verdict: {sm['verdict']} (target safety factor {sm['target']:g})")
    if sm["load"]:
        print(f"  applied load {sm['load']['text']}")
    ms = sm["minSafety"]
    pi = sm.get("print") or {}
    if pi.get("layered"):
        print(f"  layers: {'transversely isotropic' if pi['anisotropic'] else 'isotropic stiffness'}, direction "
              f"[{', '.join(f'{x:.2f}' for x in pi['layerDir'])}] ({pi['layerSource']}); in-layer safety {sm.get('minSafetyInLayer')}, "
              f"across layers {sm.get('minSafetyAcrossLayers')}" + (f"; infill {pi['infill']:g} % (approximate)" if pi['approximate'] else ""))
    if sm.get("burst"):
        print(f"  {sm['burst']['text']} (applied {sm['burst']['applied']['bar']:.3g} bar)")
    if sm.get("snap"):
        sn = sm["snap"]
        print(f"  snap fit: root strain {sn['strainPercent']:.2f} % = {sn['percent']:.0f} % of the {100 * sn['allowed']:.1f} % allowed -> "
              f"{'OK' if sn['ok'] else 'will crack'}; force {sn['force']['text']} for {sn['deflection']:g} mm at {loc(sn)}")
    print(f"  min safety factor {ms['value'] if ms['value'] is not None else 'inf'} ({ms['mode']}) at {loc(ms)}")
    print(f"  max stress {sm['maxStress']['value']:.4g} MPa (von Mises) at {loc(sm['maxStress'])}")
    print(f"  max across-layer stress {sm['maxLayerStress']['value']:.4g} MPa at {loc(sm['maxLayerStress'])}")
    print(f"  max deflection {sm['maxDeflection']['value']:.4g} mm at {loc(sm['maxDeflection'])}")
    for k, v in (sm.get("reactions") or {}).items():
        print(f"  reaction {k}: [" + ", ".join(f"{x:.4g}" for x in v) + "] N")
    for w in r.get("warnings") or []:
        print("  warning:", w["message"])
    t = r.get("ms") or {}
    print("  time: " + ", ".join(f"{k} {v} ms" for k, v in t.items()) + f"; wall {wall:.2f} s" + (" (cached)" if r.get("cached") else ""))
    if a.json:
        Path(a.json).write_text(json.dumps(r), encoding="utf-8")
        print("wrote", a.json)
    if a.png:
        _sim_png(r, a.png, a.field)
        print("wrote", a.png)
    if a.report:
        from cad.sim import loads as _sl, report as _rep
        sim = _sl.find(proj, a.sim)
        Path(a.report).parent.mkdir(parents=True, exist_ok=True)
        Path(a.report).write_bytes(_rep.build_pdf(proj, sim, r, field=a.field if a.field != "vm" or not (sm.get("snap") or sm.get("burst")) else None))
        print("wrote", a.report)
    return 0


def _fins_on(proj, a):
    f = proj.setdefault("print", {}).setdefault("fins", {})
    f["on"] = True
    for k in ("gap", "spacing"):
        if getattr(a, k, None) is not None:
            f[k] = getattr(a, k)


def cmd_fins(a):
    """Break-away fins under the overhangs of a print; -o writes the 3MF with them. The project file is not changed."""
    from cad import service
    _, proj = _load(a.project)
    _fins_on(proj, a)
    r = service.print_fins(proj)
    if a.json:
        print(json.dumps({k: v for k, v in r.items() if k not in ("meshes", "layout")}))
    else:
        print(r["text"])
        for p in r["parts"]:
            print(f"  {p['name']}: {p['text']}")
    if a.out:
        Path(a.out).parent.mkdir(parents=True, exist_ok=True)
        w = service.print_3mf(proj, a.out)
        if w.get("auto") and not w["auto"]["used"]:
            print(w["auto"]["message"], file=sys.stderr)
        print("wrote", a.out, file=sys.stderr if a.json else sys.stdout)
    return 2 if any(p["left"] for p in r["parts"]) else 0


def cmd_slice(a):
    """Test slice with the automatic print settings: time, grams, and whether the slicer really used the settings."""
    from cad import service
    from cad.slicing import SliceError
    from cad.slicing import bambu3mf, slicer
    _, proj = _load(a.project)
    sl = proj.setdefault("print", {}).setdefault("slicing", {})      # only this run: the project file is not changed
    for k, v in (("process", a.process), ("filament", a.filament), ("machine", a.machine), ("plateType", a.plate), ("goal", a.goal)):
        if v:
            sl[k] = v
    if a.fins:
        _fins_on(proj, a)
    ov = sl.setdefault("overrides", {})
    for s in a.set or []:
        key, eq, val = s.partition("=")
        if not eq:
            print(f"error: --set needs key=value, got '{s}'")
            return 1
        body, _, key = key.strip().rpartition(":")
        (ov.setdefault("bodies", {}).setdefault(body, {}) if body else ov.setdefault("plate", {}))[key] = val.strip()
    if a.compare:
        return cmd_compare(a, proj)
    try:
        pay = service.slicing_settings(proj)
        if not pay["available"]:
            raise SliceError(pay["message"])
        b = pay["base"]
        print(f"Printer:  {b['machine']}\nProcess:  {b['process']} ({b['sources']['process']})\n"
              f"Filament: {b['filament']} ({b['sources']['filament']})\nPlate:    {b['plateType']} ({b['sources']['plateType']})")
        for i in pay["settings"]:
            if i["source"] != "preset":
                where = "" if i["scope"] == "plate" else f" [{i['scope']}]"
                print(f"  {i['label']}{where}: {i['base']} -> {i['value']} ({i['source']}{': ' + i['reason'] if i['reason'] else ''})")
        for i in pay["invalid"]:
            print(f"  not used: {i['key']} = {i['value']}: {i['message']}")
        for n in pay["notes"]:
            print("  note:", n)
        if a.out:
            with service.GEOM_LOCK:
                job = service._slicing_job(proj, service.rebuild(proj)[0])
            print("wrote", bambu3mf.write(a.out, job["files"]))
        if a.no_run:
            return 1 if pay["invalid"] else 0
        st = service.slice_start(proj, limit=a.limit, wait=True)
    except (SliceError, ValueError) as exc:
        print("error:", exc)
        return 1
    finally:
        slicer.shutdown()
    if st["status"] != "done":
        print("error:", st.get("error") or st["message"])
        return 1
    r = st["result"]
    hm = lambda s: f"{int(s // 3600)}h {int(s % 3600 // 60)}m" if s >= 3600 else f"{int(s // 60)}m {int(s % 60)}s"  # noqa: E731
    print(f"Time:     {hm(r['time_s'])} (printing the parts {hm(r['model_time_s'])})\nFilament: {r['grams']:g} g")
    sup = r["support"]
    print("Supports: " + (f"used, {hm(sup['time_s'])}" + (f", {sup['g']:g} g" if sup["g"] is not None else "") if sup["used"] else "none needed"))
    for p in r["plates"] if len(r["plates"]) > 1 else []:
        print(f"  plate {p['plate']}: {hm(p['time_s'])}, {p['grams']:g} g")
    for w in r["warnings"]:
        print("  warning:", w)
    c = r["checked"]
    print(f"Verified: {'yes' if r['verified'] else 'NO'} ({c['plate']} plate values, {c['parts']} per part)")
    for m in r["missing"]:
        print(f"  {m['scope']} {m['key']}: wanted {m['want']}, the slicer has {m['got']}")
    return 0 if r["verified"] else 2


def cmd_compare(a, proj):
    """`slice --compare`: the goals side by side, with time, grams and (with a load case) the strength."""
    from cad import service
    from cad.slicing import SliceError, slicer
    from cad.sim import worker
    try:
        st = service.compare_start(proj, a.sim, a.level, a.limit, wait=True)
    except (SliceError, ValueError) as exc:
        print("error:", exc)
        return 1
    finally:
        slicer.shutdown()
        worker.shutdown()
    if st["status"] != "done":
        print("error:", st.get("error") or st["message"])
        return 1
    case = next((s["name"] for s in st["sims"] if s["id"] == st["sim"]), None)
    if st["simProblem"]:
        print(st["simProblem"])
    else:
        print(f"Load case: {case} (safety target {st['target']:g}, {st['level']} mesh)")
    hm = lambda s: f"{int(s // 3600)}h {int(s % 3600 // 60):02d}m" if s >= 3600 else f"{int(s // 60)}m {int(s % 60):02d}s"  # noqa: E731
    names = {r["id"]: r["label"] for r in st["rows"]}
    print(f"  {'':<28}{'walls':>5}{'infill':>8}  {'pattern':<14}{'time':>8}{'grams':>8}  {'safety':>6}  {'max load':<20} checked")
    bad = False
    for r in st["rows"]:
        label = ("* " if r["current"] else "  ") + r["label"]
        sl, sg, v = r["slice"] or {}, r["strength"] or {}, r["values"]
        if r.get("none"):
            print(f"{label:<30}{r['none']}")
            continue
        sf = "-" if "meets" not in sg else "inf" if sg["sf"] is None else f"{sg['sf']:.0f}" if sg["sf"] >= 10 else f"{sg['sf']:.2g}"
        line = f"{label:<30}{v['walls']:>5}{v['infill']:>6g} %  {v['pattern']:<14}"
        if "grams" in sl:
            line += f"{hm(sl['time_s']):>8}{sl['grams']:>8g}  {sf:>6}  {sg.get('maxLoad') or '-':<20} {'yes' if sl['verified'] else 'NO'}"
            bad = bad or not sl["verified"]
        else:
            line += f"error: {sl.get('error')}"
            bad = True
        if r["sameAs"]:
            line += f"  (same as {names[r['sameAs']]})"
        print(line)
        if sg.get("error"):
            print(f"      no strength: {sg['error']}")
    for n in st["notes"]:
        print("  note:", n)
    print("  * = what Send would use now")
    return 2 if bad else 0


def _simulate_sweep(a, proj):
    import time as _time
    from cad import service
    parts = a.sweep.split(":")
    if len(parts) not in (3, 4):
        print("error: --sweep PARAM:FROM:TO[:STEPS]")
        return 1
    t0 = _time.perf_counter()
    st = service.sim_sweep(proj, a.sim, parts[0], float(parts[1]), float(parts[2]), int(parts[3]) if len(parts) > 3 else 6,
                           a.level, a.size, a.limit, wait=True)
    if st["status"] != "done":
        print(f"{st['status']}: {st.get('error') or st.get('message')}")
        return 1
    r = st["result"]
    print(f"Sweep of {r['param']} {r['from']:g} .. {r['to']:g} ({r['steps']} steps, {r['level']}), safety target {r['target']:g}")
    for p in r["points"]:
        if p.get("error"):
            print(f"  {p['value']:10.4g}  error: {p['error']}")
            continue
        ml = (p.get("maxLoad") or {})
        print(f"  {p['value']:10.4g}  safety {p['sf'] if p['sf'] is None else format(p['sf'], '.3g'):>8}  max load {ml.get('text') or ml.get('pressure', {}).get('text') or '-'}"
              f"  deflection {p['deflection']:.3g} mm  mass {p.get('mass')} g")
    print("  " + r["text"])
    print(f"  wall {_time.perf_counter() - t0:.1f} s")
    return 0


def _write_orient(a, r):
    """--apply: write the best orientation into print.bodies[key].rot of the project file (one body)."""
    path, proj = _load(a.project)
    best = r["options"][0]
    proj.setdefault("print", {}).setdefault("bodies", {}).setdefault(r["printKey"], {})["rot"] = best["rot"]
    from cad.service import save_project
    save_project(path, proj)
    print("applied orientation #1 to", path)


def _sim_png(r, out, field="vm"):
    """VTK picture of the result colour map on the (undeformed) part, iso view, with a legend."""
    import numpy as np
    import vtk
    s = r["surface"]
    P = np.asarray(s["p"], float).reshape(-1, 3)
    tri = np.asarray(s["tri"], np.int64).reshape(-1, 3)
    vals = np.asarray(s["fields"][field], float)
    if field == "sf":
        vals = np.minimum(vals, 10.0)
    pts = vtk.vtkPoints()
    for p in P:
        pts.InsertNextPoint(*map(float, p))
    polys = vtk.vtkCellArray()
    for t in tri:
        polys.InsertNextCell(3)
        for k in t:
            polys.InsertCellPoint(int(k))
    arr = vtk.vtkFloatArray()
    for v in vals:
        arr.InsertNextValue(float(v))
    pd = vtk.vtkPolyData()
    pd.SetPoints(pts)
    pd.SetPolys(polys)
    pd.GetPointData().SetScalars(arr)
    lut = vtk.vtkLookupTable()
    lut.SetHueRange(0.667, 0.0) if field != "sf" else lut.SetHueRange(0.0, 0.333)
    lut.Build()
    mp = vtk.vtkPolyDataMapper()
    mp.SetInputData(pd)
    mp.SetLookupTable(lut)
    mp.SetScalarRange(float(vals.min()), float(vals.max()))
    act = vtk.vtkActor()
    act.SetMapper(mp)
    bar = vtk.vtkScalarBarActor()
    bar.SetLookupTable(lut)
    bar.SetTitle({"vm": "von Mises MPa", "sf": "safety factor", "dispMag": "deflection mm", "layer": "across layers MPa"}.get(field, field))
    bar.SetNumberOfLabels(6)
    ren = vtk.vtkRenderer()
    ren.SetBackground(0.17, 0.19, 0.23)
    ren.AddActor(act)
    ren.AddViewProp(bar)
    cam = ren.GetActiveCamera()
    cam.SetFocalPoint(0, 0, 0)
    cam.SetPosition(1, -1.2, 0.9)
    cam.SetViewUp(0, 0, 1)
    ren.ResetCamera()
    txt = vtk.vtkTextActor()
    txt.SetInput(r["summary"]["text"][:110])
    txt.GetTextProperty().SetFontSize(14)
    txt.SetPosition(10, 10)
    ren.AddViewProp(txt)
    rw = vtk.vtkRenderWindow()
    rw.SetOffScreenRendering(1)
    rw.SetSize(1200, 900)
    rw.AddRenderer(ren)
    rw.Render()
    w2i = vtk.vtkWindowToImageFilter()
    w2i.SetInput(rw)
    w2i.Update()
    Path(out).parent.mkdir(parents=True, exist_ok=True)
    wr = vtk.vtkPNGWriter()
    wr.SetFileName(str(out))
    wr.SetInputConnection(w2i.GetOutputPort())
    wr.Write()


def main():
    for stream in (sys.stdout, sys.stderr):  # messages contain '−', '⌀', '…': don't crash on a cp1252 console
        try:
            stream.reconfigure(errors="replace")
        except (AttributeError, ValueError):
            pass
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = ap.add_subparsers(dest="cmd", required=True)
    b = sub.add_parser("build"); b.add_argument("project"); b.add_argument("-v", "--verbose", action="store_true")
    e = sub.add_parser("export"); e.add_argument("project"); e.add_argument("-f", "--format", default="stl")
    e.add_argument("-o", "--out"); e.add_argument("--bodies", nargs="*"); e.add_argument("--tolerance", type=float, default=0.01)
    e.add_argument("--separate", action="store_true")
    e.add_argument("--sketch", help="flat DXF of this sketch id (1:1, in the sketch plane) instead of the 3D export")
    e.add_argument("--face-tag", help="flat DXF of the planar face with this name (e.g. b1/top)")
    e.add_argument("--per-component", action="store_true", help="one file per component (own frame) instead of the placed assembly")
    r = sub.add_parser("render"); r.add_argument("project"); r.add_argument("-o", "--out"); r.add_argument("--view", default="all")
    r.add_argument("--size", default="1400x1000")
    s = sub.add_parser("sketch"); s.add_argument("project"); s.add_argument("sketch")
    o = sub.add_parser("open"); o.add_argument("project"); o.add_argument("--port", type=int, default=8765)
    n = sub.add_parser("new"); n.add_argument("name")
    t = sub.add_parser("test", help="regression test: rebuild projects and check their 'expect' blocks")
    t.add_argument("paths", nargs="*", default=["tests/regress"], help="project files and/or directories (default tests/regress)")
    t.add_argument("-k", dest="pattern", help="only cases whose file stem or group name matches this regex (case-insensitive)")
    t.add_argument("-v", "--verbose", action="store_true", help="show mismatch details for XFAIL too, and actual body stats")
    t.add_argument("--strict", action="store_true", help="XPASS counts as a failure (an xfail marker is stale)")
    t.add_argument("--timeout", type=float, default=120.0, help="abort the run if one file takes longer than this (s)")
    m = sub.add_parser("simulate", help="strength check of a load case (simulations entry)")
    m.add_argument("project"); m.add_argument("--sim", help="load case id or name (default: the first)")
    m.add_argument("--level", choices=["draft", "normal", "fine"], help="mesh level (default: the load case's, else draft)")
    m.add_argument("--size", type=float, help="element size in mm (overrides the level's)")
    m.add_argument("--limit", type=float, help="time limit in s (default FORGE_SIM_LIMIT or 180)")
    m.add_argument("--png", help="write a colour map picture"); m.add_argument("--field", default="vm",
                   choices=["vm", "sf", "dispMag", "layer", "strain"], help="field for --png / --report")
    m.add_argument("--report", help="write the one-page PDF report (picture, answer, inputs) (7C)")
    m.add_argument("--sweep", metavar="PARAM:FROM:TO[:STEPS]", help="run the load case over a range of one parameter (7C); the project is not changed")
    m.add_argument("--json", help="write the full result (summary + surface fields)")
    m.add_argument("--orient", action="store_true", help="try the PRINT tab's candidate orientations, best first (7B)")
    m.add_argument("--apply", action="store_true", help="with --orient: write the best orientation into the project's print block")
    m.add_argument("--in-process", action="store_true", help="solve in this process (no worker, no time limit)")
    q = sub.add_parser("slice", help="test slice with the automatic print settings (Bambu Studio, no window): time, grams, verified")
    q.add_argument("project"); q.add_argument("--process", help="process preset (default: the project's / this computer's / last used)")
    q.add_argument("--filament", help="filament preset"); q.add_argument("--machine", help="printer preset"); q.add_argument("--plate", help="plate type")
    q.add_argument("--goal", choices=["strong", "balanced", "fast", "least"])
    q.add_argument("--set", action="append", metavar="[BODY:]KEY=VALUE", help="own value for the plate or one part (repeatable)")
    q.add_argument("-o", "--out", help="write the 3MF with the settings"); q.add_argument("--no-run", action="store_true", help="don't slice")
    q.add_argument("--limit", type=float, help="time limit in s (default FORGE_SLICE_LIMIT or 300)")
    q.add_argument("--compare", action="store_true", help="the four goals side by side, and the lightest that meets the load case")
    q.add_argument("--sim", help="with --compare: load case (default: the first usable one)")
    q.add_argument("--level", choices=["draft", "normal", "fine"], help="with --compare: strength mesh level (default draft)")
    q.add_argument("--fins", action="store_true", help="with break-away fins instead of supports")
    f = sub.add_parser("fins", help="break-away fins instead of supports: what they hold, and the 3MF with them (exit 2 = some spots still need supports)")
    f.add_argument("project"); f.add_argument("-o", "--out", help="write the 3MF with the fins")
    f.add_argument("--gap", type=int, help="empty layers between fin and part (default: 1, more for very thin layers)")
    f.add_argument("--spacing", type=float, help="clear distance between two fins in mm (default 8)")
    f.add_argument("--json", action="store_true", help="print the result as JSON")
    a = ap.parse_args()
    fn = {"fins": cmd_fins, "slice": cmd_slice, "simulate": cmd_simulate, "build": cmd_build, "export": cmd_export, "render": cmd_render, "sketch": cmd_sketch, "open": cmd_open, "new": cmd_new,
          "test": cmd_test}[a.cmd]
    sys.exit(fn(a))


if __name__ == "__main__":
    main()
