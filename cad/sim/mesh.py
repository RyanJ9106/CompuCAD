"""Quadratic tetrahedral mesh of one solid (worker side: needs netgen only, never cadquery / OCP).

mesh_brep(brep_bytes, level, size, refine, progress) -> Mesh:
  X  (n, 3) node coordinates (vertices + mid-edge nodes, curved onto the geometry: isoparametric Tet10)
  T  (ne, 10) element nodes, netgen order: vertices 0-3, edges 01 02 03 12 13 23
  S  (ns, 6) boundary triangles, vertices 0-2, edges 12 02 01 (netgen order, kept as is)
  SF (ns,)   face index of each boundary triangle, 0-based = TopExp.MapShapes order of the BREP (the order the app
             uses for face names: naming / tessellate payload `faces[i]`)
  h, info {level, h, minh, ne, nn, fallback?, ms}

Levels: element size h = diagonal / {draft 9, normal 20, fine 36} (`size` overrides), faces carrying loads or supports
get h / 2 (draft) or h / 3 (normal, fine), netgen refines further at curvature (size <= radius / CURVATURE[level]: normal 4, fine 6, so a hole has 25+ elements round it) and close edges (draft only lightly:
curvature safety 1, grading 0.5, no close-edge refinement); `minh` = h / 25. Meshing runs on netgen's task manager
threads. More elements than MAX_ELEMENTS[level] = SimError "too big for <level>". A
failed mesh is retried with relaxed settings, then after netgen's own healing (only when the face count stays the same,
so the face indices still match), then with gmsh when it is importable; every retry adds a "mesh fallback" warning.
"""
from __future__ import annotations

import os
import tempfile
import time

import numpy as np

from . import SimError

LEVELS = {"draft": 9.0, "normal": 20.0, "fine": 36.0}
LOCAL = {"draft": 2.0, "normal": 3.0, "fine": 3.0}
CURVATURE = {"draft": 1.0, "normal": 4.0, "fine": 6.0}   # netgen curvaturesafety: element size <= radius / this
MAX_ELEMENTS = {"draft": 150000, "normal": 350000, "fine": 600000}


class Mesh:
    def __init__(self, X, T, S, SF, h, info):
        self.X, self.T, self.S, self.SF, self.h, self.info = X, T, S, SF, h, info


def level_size(diag, level, size=None):
    if size:
        return float(size)
    return float(diag) / LEVELS.get(level, LEVELS["draft"])


def _write_tmp(brep):
    fd, fn = tempfile.mkstemp(suffix=".brep", prefix="sim_")
    with os.fdopen(fd, "wb") as fh:
        fh.write(brep)
    return fn


def _netgen(fn, h, minh, refine, nfaces, relaxed=False, heal=False, restrict=None, level="normal"):
    import netgen.occ as ngocc
    geo = ngocc.OCCGeometry(fn)
    if heal:
        geo.Heal()
    nf = len(geo.shape.faces)
    if nf != nfaces:
        raise SimError(f"mesher saw {nf} faces, the part has {nfaces}")
    for fi, fh in (refine or {}).items():
        if 0 <= int(fi) < nf:
            geo.SetFaceMeshsize(int(fi), float(fh))
    kw = dict(maxh=h, minh=minh, grading=0.4 if relaxed else 0.3, curvaturesafety=1.5 if relaxed else CURVATURE.get(level, 2.0),
              segmentsperedge=0.5 if relaxed else 1.0)
    if relaxed or level == "draft":   # draft: coarse at curvature / close edges, faster grading (3x fewer elements)
        kw.update(closeedgefac=None, curvaturesafety=1.0, grading=0.5)
    import netgen.meshing as nm
    mp = nm.MeshingParameters(**kw)
    for (p, ph) in (restrict or []):
        mp.RestrictH(float(p[0]), float(p[1]), float(p[2]), float(ph))
    import pyngcore
    with pyngcore.TaskManager():   # netgen's own threads (about 3x faster on a many-faced part)
        m = geo.GenerateMesh(mp=mp)
    if m.ne == 0:
        raise SimError("the mesher produced no volume elements")
    m.SecondOrder()
    X = np.array(m.Coordinates(), dtype=float)
    e3 = m.Elements3D().NumPy()
    e2 = m.Elements2D().NumPy()
    T = np.asarray(e3["nodes"][:, :10], dtype=np.int64) - 1
    S = np.asarray(e2["nodes"][:, :6], dtype=np.int64) - 1
    idx = np.asarray(e2["index"], dtype=np.int64)
    surf = {int(i): int(m.FaceDescriptor(int(i)).surfnr) for i in np.unique(idx)}
    SF = np.array([surf[int(i)] - 1 for i in idx], dtype=np.int64)
    return X, T, S, SF


def _gmsh(fn, h, minh):
    import gmsh  # optional fallback (not a dependency)
    gmsh.initialize()
    try:
        gmsh.option.setNumber("General.Terminal", 0)
        gmsh.model.occ.importShapes(fn)
        gmsh.model.occ.synchronize()
        gmsh.option.setNumber("Mesh.CharacteristicLengthMax", h)
        gmsh.option.setNumber("Mesh.CharacteristicLengthMin", minh)
        gmsh.option.setNumber("Mesh.ElementOrder", 2)
        gmsh.option.setNumber("Mesh.SecondOrderLinear", 0)
        gmsh.model.mesh.generate(3)
        tags, coords, _ = gmsh.model.mesh.getNodes()
        order = {int(t): i for i, t in enumerate(tags)}
        X = np.asarray(coords, float).reshape(-1, 3)
        _t, en = gmsh.model.mesh.getElementsByType(11)   # tet10: v0..v3, 01 12 02 03 23 13
        T = np.vectorize(order.get)(np.asarray(en, np.int64).reshape(-1, 10))
        T = T[:, [0, 1, 2, 3, 4, 6, 7, 5, 9, 8]]
        S_l, SF_l = [], []
        for dim, ftag in gmsh.model.getEntities(2):
            _t2, en2 = gmsh.model.mesh.getElementsByType(9, ftag)   # tri6: v0..v2, 01 12 20
            s = np.vectorize(order.get)(np.asarray(en2, np.int64).reshape(-1, 6))
            S_l.append(s[:, [0, 1, 2, 4, 5, 3]])
            SF_l.append(np.full(len(s), ftag - 1))
        return X, T, np.vstack(S_l), np.concatenate(SF_l)
    finally:
        gmsh.finalize()


def mesh_brep(brep, nfaces, diag, level="draft", size=None, refine_faces=(), restrict=None, progress=None,
              max_elements=None):
    """Mesh a BREP (bytes of one solid). `refine_faces` = face indices that carry loads / supports."""
    t0 = time.perf_counter()
    level = level if level in LEVELS else "draft"
    h = level_size(diag, level, size)
    minh = h / 25.0
    hl = h / LOCAL[level]
    refine = {int(f): hl for f in refine_faces}
    fn = _write_tmp(brep)
    warnings = []
    attempts = [("netgen", dict()), ("netgen relaxed", dict(relaxed=True)), ("netgen healed", dict(relaxed=True, heal=True))]
    try:
        import gmsh  # noqa: F401
        attempts.append(("gmsh", None))
    except ImportError:
        pass
    errors = []
    out = None
    try:
        for i, (name, kw) in enumerate(attempts):
            try:
                if kw is None:
                    out = _gmsh(fn, h, minh)
                else:
                    out = _netgen(fn, h, minh, refine, nfaces, restrict=restrict, level=level, **kw)
                if i:
                    warnings.append({"kind": "mesh_fallback", "message": f"Mesh fallback: the standard mesh failed ({errors[0]}); used {name}"})
                break
            except SimError as exc:
                errors.append(str(exc))
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{exc.__class__.__name__}: {exc}"[:200])
            if progress:
                progress(0.05 + 0.05 * (i + 1), f"Meshing (retry {i + 1})")
    finally:
        try:
            os.remove(fn)
        except OSError:
            pass
    if out is None:
        raise SimError("The part could not be meshed: " + "; ".join(errors[:3]))
    X, T, S, SF = out
    ne = len(T)
    lim = max_elements or MAX_ELEMENTS[level]
    if ne > lim:
        raise SimError(f"The {level} mesh has {ne} elements (limit {lim}): too big for {level.capitalize()}. "
                       "Use a coarser level or a larger element size (mesh.size), or simplify the part "
                       "(suppress small fillets / holes)")
    info = {"level": level, "h": round(h, 4), "minh": round(minh, 4), "ne": int(ne), "nn": int(len(X)),
            "ms": round((time.perf_counter() - t0) * 1000, 1)}
    return Mesh(X, T, S, SF, h, info), warnings
