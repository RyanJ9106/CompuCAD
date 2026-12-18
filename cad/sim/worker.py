"""Running load cases: the solve pipeline, a worker process with progress / cancel / time limit, a result cache and the
job registry behind the API (`POST /api/sim/run`, `GET /api/sim/status`, `POST /api/sim/cancel`) and `cadctl simulate`.

`run_job(job, progress)` (no OCP / cadquery needed: the worker meshes the BREP with netgen's own OCCT) = mesh ->
stiffness -> supports / loads -> sparse solve -> nodal stresses -> summary + surface fields. Level "fine" adds a second
pass refined around the weakest spot of the first one.

The worker process (`python -m cad.sim.worker`, pickles with a 4-byte length over stdin / a private copy of stdout; the
real stdout is sent to nul so netgen's console output can't break the stream) is started in the background when the
server starts (`warm_up`; else on the first run) and reused; Cancel and the time limit (env FORGE_SIM_LIMIT seconds,
default 180; per call `limit`) kill it (a fresh one starts on the next run). FORGE_SIM_WORKER=0 runs in the app process
(no cancel / limit). One run at a time; later runs wait ("queued").
Results are cached per job key (body shape keys + resolved load case + mesh level / size): reopening is instant. Inside
the worker the mesh and the prepared solver system are cached too (see "model cache"), so a changed load value or
direction only re-solves. Progress messages name the phases (meshing / assembling / solving / results, `phase_of`).
"""
from __future__ import annotations

import math
import os
import pickle
import queue
import struct
import subprocess
import sys
import threading
import time
import uuid
from collections import OrderedDict
from pathlib import Path

import numpy as np

from . import SimError

ROOT = Path(__file__).resolve().parent.parent.parent
G0 = 9.81


def time_limit():
    try:
        return float(os.environ.get("FORGE_SIM_LIMIT", "180"))
    except ValueError:
        return 180.0


# =========================================================================== the solve pipeline
def _quiet_netgen():
    try:
        import netgen.meshing as nm
        nm.SetMessageImportance(0)
    except Exception:  # noqa: BLE001
        pass


def run_job(job, progress=None):
    """Solve one job (see loads.prepare). Returns the result dict (summary, surface, mesh, warnings, ms)."""
    from . import check_deps
    check_deps()
    _quiet_netgen()
    prog = progress or (lambda f, m: None)
    if job.get("orient"):
        return run_orient(job, prog)
    t0 = time.perf_counter()
    ms = {}
    level = job.get("level") or "draft"
    keep = not job.get("noModelCache")
    mesh, warns = _mesh(job, level, prog, ms, keep=keep)
    sol = _solve(job, mesh, prog, ms, 0.25, 0.85, keep=keep)
    if level == "fine":
        # second pass: refine around the weakest spot of the first one
        p = sol["sf_p"]
        restrict = [(p, mesh.h / 6.0)]
        prog(0.5, "Meshing: refining at the weakest spot")
        mesh2, w2 = _mesh(job, level, prog, ms, restrict=restrict, key="mesh2", keep=keep)
        sol2 = _solve(job, mesh2, prog, ms, 0.6, 0.9, keep=keep)
        mesh, sol, warns = mesh2, sol2, warns + w2
    prog(0.92, "Results")
    t2 = time.perf_counter()
    if _mixed_pressure(job):
        sol["burst_mixed"] = _burst_mixed(job, mesh, sol, prog, ms)
    res = summarize(job, mesh, sol, warns)
    ms["post"] = round((time.perf_counter() - t2) * 1000)
    ms["total"] = round((time.perf_counter() - t0) * 1000)
    res["ms"] = ms
    res["reused"] = sol.get("reused")
    prog(1.0, "Done")
    return res


# =========================================================================== model cache (8B)
# Inside the worker (or the app process with FORGE_SIM_WORKER=0): meshes keyed by (geometry, level, size, refined
# faces, restriction) and solver systems (stiffness + supports factorised / multigrid hierarchy) keyed by (mesh,
# material / print stiffness, constraint_key). A changed load value or direction (same faces) only builds the
# right-hand side and solves again with the same mesh and preconditioner, so the answer is the one a fresh run gives.
# A load or support on another face changes the refined faces and so the mesh (as a fresh run would). LRU, bounded
# by FORGE_SIM_CACHE_MB (default 1200) and MODEL_MAX entries; the newest entry is always kept.
_MODEL: "OrderedDict[str, tuple]" = OrderedDict()
MODEL_MAX = 6
MSTATS = {"meshHits": 0, "meshMisses": 0, "sysHits": 0, "sysMisses": 0}


def model_cache_limit():
    try:
        return float(os.environ.get("FORGE_SIM_CACHE_MB", "1200")) * 1e6
    except ValueError:
        return 1.2e9


def _mc_get(key):
    ent = _MODEL.get(key)
    if ent is not None:
        _MODEL.move_to_end(key)
        return ent[0]
    return None


def _mc_put(key, obj, nbytes):
    _MODEL[key] = (obj, int(nbytes))
    _MODEL.move_to_end(key)
    lim = model_cache_limit()
    while len(_MODEL) > 1 and (len(_MODEL) > MODEL_MAX or sum(v[1] for v in _MODEL.values()) > lim):
        _MODEL.popitem(last=False)


def clear_model_cache():
    _MODEL.clear()


def model_cache_info():
    return {"entries": len(_MODEL), "bytes": sum(v[1] for v in _MODEL.values()), **MSTATS}


def _geo_key(job):
    g = job.get("_geo")
    if g is None:
        import hashlib
        g = job["_geo"] = hashlib.sha1(job["brep"]).hexdigest()
    return g


def _mesh_key(job, level, restrict=None):
    import json
    return "mesh:" + json.dumps([_geo_key(job), int(job["nfaces"]), repr(float(job["diag"])), level, job.get("size"),
                                 sorted(int(f) for f in (job.get("refine") or ())),
                                 [[list(map(float, p)), float(h)] for p, h in (restrict or [])]])


def _mesh(job, level, prog, ms, restrict=None, key="mesh", keep=True):
    """The job's mesh, from the model cache when the same geometry / level / size / refined faces were meshed before."""
    from . import mesh as M
    mk = _mesh_key(job, level, restrict)
    hit = _mc_get(mk)
    if hit is not None:
        MSTATS["meshHits"] += 1
        prog(0.05 if key == "mesh" else 0.52, "Meshing: reusing the mesh")
        ms[key] = 0
        mesh, warns = hit
        mesh._key = mk
        return mesh, list(warns)
    MSTATS["meshMisses"] += 1
    prog(0.02 if key == "mesh" else 0.5, "Meshing" if key == "mesh" else "Meshing: refining at the weakest spot")
    t = time.perf_counter()
    mesh, warns = M.mesh_brep(job["brep"], job["nfaces"], job["diag"], level, job.get("size"), job.get("refine") or (),
                              restrict=restrict, progress=prog)
    ms[key] = round((time.perf_counter() - t) * 1000)
    mesh._key = mk
    if keep:
        _mc_put(mk, (mesh, list(warns)), mesh.X.nbytes + mesh.T.nbytes + mesh.S.nbytes + mesh.SF.nbytes)
    return mesh, warns


def _pattern(mesh):
    from . import fea
    pt = getattr(mesh, "_pattern", None)
    if pt is None:
        pt = mesh._pattern = fea.Pattern(mesh.T, len(mesh.X))
    return pt


def element_scale(job, mesh):
    """Walls + infill (7B, approximate): (per-element stiffness factor (ne,), per-node strength factor (n,)) or None for a
    solid part. An element deeper than `walls x line width` below the surface is infill core (stiffness rho^n,
    strength rho^(n+0.3), see materials.infill_factors); the factor blends over one element size at the wall boundary.
    The homogenised core is isotropic apart from the material's own layer anisotropy; top / bottom skins are not modelled."""
    from . import materials
    pr = job.get("print") or {}
    infill = float(pr.get("infill", 100.0))
    if infill >= 99.99:
        return None
    from scipy.spatial import cKDTree
    kE, kS = materials.infill_factors(infill, pr.get("pattern"))
    X, T = mesh.X, mesh.T
    pts = np.concatenate([X[mesh.S.ravel()], X[mesh.S[:, :3]].mean(1)])
    tree = cKDTree(pts)
    V = X[T[:, :4]]
    cen = V.mean(1)
    vol = np.abs(np.linalg.det(V[:, 1:] - V[:, :1])) / 6.0
    r = 0.5 * (6.0 * vol / math.pi) ** (1.0 / 3.0)
    d, _ = tree.query(cen)
    f = np.clip((float(pr.get("wallT", 0.8)) - d) / np.maximum(2 * r, 1e-9) + 0.5, 0.0, 1.0)
    se = f + (1 - f) * kE
    ss = f + (1 - f) * kS
    acc = np.zeros(len(X))
    cnt = np.zeros(len(X))
    np.add.at(acc, T.ravel(), np.repeat(ss, T.shape[1]))
    np.add.at(cnt, T.ravel(), 1.0)
    return se, acc / np.maximum(cnt, 1)


def run_orient(job, prog):
    """"Try orientations": one mesh, one solve per candidate layer direction (job["orient"], see loads._orient_options).
    Returns {orient: True, options: [...ranked best first], best, current, summary: {text}}. The ranking is the safety factor
    (the load at which the part breaks); options within 3 % of the best are ordered by print cost (fewer supports first),
    and ones that do not fit the bed come last."""
    from . import materials
    t0 = time.perf_counter()
    opts = [dict(o) for o in job["orient"]]
    level = job.get("level") or "draft"
    ms = {}
    mesh, warns = _mesh(job, "normal" if level == "fine" else level, prog, ms)
    scale = element_scale(job, mesh)
    mat = job["material"]
    load = _load_of(job)
    for i, o in enumerate(opts):
        f0 = 0.1 + 0.88 * i / len(opts)
        f1 = 0.1 + 0.88 * (i + 1) / len(opts)
        lab = f"Orientation {i + 1} of {len(opts)}"
        prog(f0, lab)
        jb = dict(job, layer=o["layer"], C=materials.stiffness(mat, o["layer"], True).tolist())
        sol = _solve(jb, mesh, lambda f, m, _p=prog, _l=lab: _p(f, f"{_l}: {m}"), ms, f0, f1, scale, keep=False)
        bn, sf = sol["bn"], sol["sf"]
        k = int(np.argmin(sf[bn]))
        sfmin = float(sf[bn][k])
        mode = "across layers" if sol["sf_z"][bn][k] < sol["sf_vm"][bn][k] else "in-layer"
        dmag = np.linalg.norm(sol["u"][bn], axis=1)
        o.update(sf=round(sfmin, 4) if math.isfinite(sfmin) else None, mode=mode,
                 maxLoad=_max_load(job, load, sfmin if math.isfinite(sfmin) else None),
                 deflection=round(float(dmag.max()), 5), maxStress=round(float(sol["vm"][bn].max()), 3),
                 at=[round(float(x), 3) for x in sol["sf_p"]])
    big = lambda o: o["sf"] if o["sf"] is not None else 1e9  # noqa: E731
    best = max((big(o) for o in opts if o["fits"]), default=max(big(o) for o in opts))
    ranked = sorted(opts, key=lambda o: (not o["fits"], 0 if big(o) >= 0.97 * best else 1,
                                         o["cost"] if (big(o) >= 0.97 * best and o["cost"] is not None) else 0, -big(o)))
    for r, o in enumerate(ranked):
        o["rank"] = r
    cur = next((o for o in ranked if o.get("current")), None)
    top = ranked[0]
    sft = lambda o: "inf" if o["sf"] is None else f"{o['sf']:.2g}"  # noqa: E731
    text = f"Best: layers along {top['layer']} with safety factor {sft(top)}" + (
        f" (max load {top['maxLoad']['text']})" if top.get("maxLoad", {}).get("text") else "")
    if cur is not None:
        text += f"; the current orientation has {sft(cur)}"
    ms["total"] = round((time.perf_counter() - t0) * 1000)
    prog(1.0, "Done")
    return {"ok": True, "orient": True, "options": ranked, "best": 0, "current": (ranked.index(cur) if cur is not None else None),
            "summary": {"estimate": True, "text": text, "load": load, "target": job.get("target"),
                        "material": {k: mat.get(k) for k in ("name", "E", "Ez", "nu", "strength", "strengthZ", "source")}},
            "mesh": dict(mesh.info), "warnings": warns, "ms": ms, "key": job.get("key"), "modelKey": job.get("modelKey"),
            "sim": job.get("sim"), "level": level, "printKey": job.get("printKey"), "bodies": job.get("bodies")}


def _wants_strain(job):
    return job.get("study") == "snap" or any(l["kind"] == "displacement" for l in job["loads"])


def _system_key(job, mesh_key, scale_key):
    import json
    from . import loads as L
    return "sys:" + json.dumps([mesh_key, job["C"], float(job["material"]["E"]), scale_key, L.constraint_key(job),
                                job.get("level") == "draft"], default=str)


def _scale_key(job):
    pr = job.get("print") or {}
    if float(pr.get("infill", 100.0)) >= 99.99:
        return None
    return [float(pr.get("infill")), pr.get("pattern"), float(pr.get("wallT", 0.8))]


def _solve(job, mesh, prog, ms, f0, f1, scale="auto", keep=True):
    from . import fea, loads as L
    X, T = mesh.X, mesh.T
    ndof = 3 * len(X)
    C = np.asarray(job["C"], float)
    skey = None
    if isinstance(scale, str) and getattr(mesh, "_key", None):   # the job's own print settings (a given scale = an orientation trial)
        skey = _system_key(job, mesh._key, _scale_key(job))
    ent = _mc_get(skey) if skey else None
    reused = ent is not None
    if ent is None:
        if skey:
            MSTATS["sysMisses"] += 1
        if isinstance(scale, str):
            scale = element_scale(job, mesh)
        t = time.perf_counter()
        prog(f0, f"Assembling ({len(T):,} elements)")
        se = None if scale is None else scale[0]
        K = fea.assemble_stiffness(X, T, C, escale=se, pattern=_pattern(mesh),
                                   progress=lambda f: prog(f0 + (f1 - f0) * 0.3 * f, f"Assembling ({len(T):,} elements)"))
        con = L.constraints(job, mesh, K, ndof)
        ms["assemble"] = ms.get("assemble", 0) + round((time.perf_counter() - t) * 1000)
        t = time.perf_counter()
        prog(f0 + (f1 - f0) * 0.33, f"Solving: preparing the solver ({ndof:,} unknowns)")
        system = fea.System(con.pop("K"), con["fd"], X, T, rtol=1e-6 if job.get("level") == "draft" else 1e-8)
        ms["prepare"] = ms.get("prepare", 0) + round((time.perf_counter() - t) * 1000)
        ent = dict(con, sys=system, scale=scale)
        if skey and keep:
            nb = system.nbytes() + sum(fea._nbytes(r[1]) for r in con["disp_pen"]) + _pattern(mesh).nbytes()
            _mc_put(skey, ent, nb)
    else:
        MSTATS["sysHits"] += 1
        scale = ent["scale"]
        prog(f0, "Assembling: reusing the stiffness matrix and the solver")
    ssn = 1.0 if scale is None else scale[1]
    t = time.perf_counter()
    F, fv = L.rhs(job, mesh, ndof, ent)
    groups, disp_pen = ent["groups"], ent["disp_pen"]
    prog(f0 + (f1 - f0) * 0.4, f"Solving ({ndof:,} unknowns)")
    u, R, info = ent["sys"].solve(F, fv, lambda f: prog(f0 + (f1 - f0) * (0.4 + 0.45 * f), f"Solving ({ndof:,} unknowns)"))
    ms["solve"] = ms.get("solve", 0) + round((time.perf_counter() - t) * 1000)
    if float(np.abs(u).max()) > 10.0 * float(job["diag"]):   # a free rigid motion that round-off kept finite
        raise fea._not_held()
    t = time.perf_counter()
    prog(f0 + (f1 - f0) * 0.9, "Results: stresses")
    sig = fea.nodal_stress(X, T, C, u, escale=None if scale is None else scale[0])
    ms["stress"] = ms.get("stress", 0) + round((time.perf_counter() - t) * 1000)
    vm = fea.von_mises(sig)
    layer = fea.normal_stress(sig, job["layer"])
    strain = None
    if _wants_strain(job):    # 7C snap-fit check: largest principal strain (either sign) per node
        pe = fea.principal_strain(fea.nodal_strain(X, T, u))
        strain = np.maximum(np.abs(pe[:, 0]), np.abs(pe[:, 2]))
    mat = job["material"]
    S, SZ = float(mat["strength"]), float(mat["strengthZ"])
    with np.errstate(divide="ignore", invalid="ignore"):
        sf_vm = np.where(vm > 1e-12, S * ssn / vm, np.inf)
        sf_z = np.where(layer > 1e-12, SZ * ssn / layer, np.inf) if mat.get("layered") else np.full(len(vm), np.inf)
    sf = np.minimum(sf_vm, sf_z)
    # summary values are read on the boundary nodes (where they peak and where the user sees them)
    bn = np.unique(mesh.S.ravel())
    i_sf = bn[int(np.argmin(sf[bn]))]
    reac = {}   # force each exact support / displacement load puts on the part (N, sums to minus the loads)
    for gid, d in groups.items():
        v = np.zeros(3)
        np.add.at(v, d % 3, R[d])
        reac[gid] = v
    dval = {l["id"]: l["value"] for l in job["loads"] if l["kind"] == "displacement"}
    for lid, Kp, surf, d in disp_pen:
        f_pen = surf.load(ndof, np.broadcast_to(1e3 * float(mat["E"]) / mesh.h * dval[lid] * d, surf.P.shape))
        reac[lid] = (f_pen - Kp @ u).reshape(-1, 3).sum(0)
    return {"strain": strain, "u": u.reshape(-1, 3), "sig": sig, "vm": vm, "layer": layer, "sf": sf, "sf_vm": sf_vm, "sf_z": sf_z,
            "sf_p": X[i_sf].tolist(), "bn": bn, "scale": scale, "reactions": {k: np.asarray(v).tolist() for k, v in reac.items()},
            "solver": info, "applied": F.reshape(-1, 3).sum(0).tolist(), "reused": reused}


# =========================================================================== summary + surface fields
def fmt_force(newton, mass_first=True):
    """'12.4 kg (122 N)' / '450 g (4.4 N)'."""
    kg = newton / G0
    n = f"{newton:.3g} N" if abs(newton) < 1000 else f"{newton:.0f} N"
    if not mass_first:
        return n
    m = f"{kg * 1000:.3g} g" if abs(kg) < 1 else f"{kg:.3g} kg"
    return f"{m} ({n})"


def _loc(job, mesh, i, node_face):
    p = mesh.X[i].tolist()
    f = int(node_face[i]) if node_face[i] >= 0 else None
    tags = job.get("tags")
    tag = tags[f] if (tags and f is not None and f < len(tags)) else None
    return {"p": [round(x, 4) for x in p], "face": f, "tag": tag}


def _surface(mesh, sg):
    """Linear triangles (4 per Tri6) over the boundary nodes, outward winding."""
    S = mesh.S
    bn = np.unique(S.ravel())
    remap = -np.ones(len(mesh.X), dtype=np.int64)
    remap[bn] = np.arange(len(bn))
    s = remap[S]
    v0, v1, v2, m12, m02, m01 = s.T
    tris = np.stack([np.stack([v0, m01, m02], 1), np.stack([m01, v1, m12], 1), np.stack([m02, m12, v2], 1),
                     np.stack([m01, m12, m02], 1)], 1)       # (ns, 4, 3)
    flip = sg < 0
    tris[flip] = tris[flip][:, :, ::-1]
    face = np.repeat(mesh.SF, 4)
    return bn, tris.reshape(-1, 3), face


def _concave_at(mesh, i, sg, angle=20.0):
    """True when node i sits on a sharp inside (concave) edge of the boundary mesh."""
    S, X = mesh.S, mesh.X
    m = np.any(S[:, :6] == i, axis=1)
    idx = np.flatnonzero(m)
    if len(idx) < 2:
        return False
    v = X[S[idx, :3]]
    n = np.cross(v[:, 1] - v[:, 0], v[:, 2] - v[:, 0]) * sg[idx][:, None]
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-300)[:, None]
    c = v.mean(1)
    cosmax = math.cos(math.radians(angle))
    for a in range(len(idx)):
        for b in range(a + 1, len(idx)):
            if mesh.SF[idx[a]] == mesh.SF[idx[b]] or float(n[a] @ n[b]) > cosmax:
                continue
            if float((c[b] - c[a]) @ n[a]) > 1e-9 * mesh.h and float((c[a] - c[b]) @ n[b]) > 1e-9 * mesh.h:
                return True
    return False


def _max_load(job, load, factor):
    """The load at which the part breaks (linear: applied x safety factor) as {text, N, kg, pressure?, torque?}."""
    max_load = {}
    if factor is not None:
        if load:
            n = load["N"] * factor
            max_load = {"N": round(n, 3), "kg": round(n / G0, 4), "text": fmt_force(n, True)}
        pres = [l for l in job["loads"] if l["kind"] == "pressure"]
        if pres:
            p = max(abs(l["value"]) for l in pres) * factor
            max_load["pressure"] = {"MPa": round(p, 4), "bar": round(p * 10, 3), "text": f"{p * 10:.3g} bar ({p:.3g} MPa)"}
        tq = [l for l in job["loads"] if l["kind"] == "torque"]
        if tq:
            t = max(abs(l["value"]) for l in tq) * factor
            max_load["torque"] = {"Nmm": round(t, 3), "Nm": round(t / 1000, 5), "text": f"{t / 1000:.3g} N*m"}
    return max_load


def _mixed_pressure(job):
    """Pressure next to other (non-displacement) loads: the burst pressure scales the pressure loads only."""
    ks = [l["kind"] for l in job["loads"]]
    return "pressure" in ks and any(k not in ("pressure", "displacement") for k in ks) and "displacement" not in ks


def _burst_mixed(job, mesh, sol, prog, ms):
    """Burst with other loads present (8D): the factor lam on the pressure loads that brings the safety factor to 1 with the
    other loads kept as applied. Linear superposition: one more solve with the pressure loads alone gives sigma_p, the combined
    result minus it gives sigma_o; per boundary node von Mises^2 of (lam sigma_p + sigma_o) is quadratic in lam (and the
    layer stress linear), so the largest lam that keeps every node within the strength is solved exactly.
    Returns {lam, applied (MPa), alone: True when the other loads alone already break it}."""
    from . import fea
    t = time.perf_counter()
    jp = dict(job, loads=[l for l in job["loads"] if l["kind"] == "pressure"])
    solp = _solve(jp, mesh, lambda f, m: prog(0.9, "Burst: pressure alone"), ms, 0.9, 0.92, scale=sol.get("scale"))
    sp = solp["sig"]
    so = sol["sig"] - sp
    mat = job["material"]
    S, SZ = float(mat["strength"]), float(mat["strengthZ"])
    sc = sol.get("scale")
    ssn = sc[1] if sc is not None else np.ones(len(sp))
    bn = sol["bn"]
    ssn = ssn[bn] if np.ndim(ssn) else ssn
    P, O = sp[bn], so[bn]
    q = lambda s: fea.von_mises(s) ** 2  # noqa: E731
    a, c = q(P), q(O)
    b = q(O + P) - a - c                      # = 2 B (cross term), vm2(lam) = c + b lam + a lam^2
    lim = (S * ssn) ** 2
    with np.errstate(divide="ignore", invalid="ignore"):
        disc = np.sqrt(np.maximum(b * b + 4 * a * (lim - c), 0.0))
        lam = np.where(a > 1e-18, (-b + disc) / (2 * a), np.inf)
    lam = np.where(c > lim, 0.0, lam)
    if mat.get("layered"):                     # across the layers: sigma_n(lam) = lo + lam lp <= SZ
        lp = fea.normal_stress(P, job["layer"])
        lo = fea.normal_stress(O, job["layer"])
        with np.errstate(divide="ignore", invalid="ignore"):
            lz = np.where(lp > 1e-12, (SZ * ssn - lo) / lp, np.inf)
        lz = np.where(lo > SZ * ssn, 0.0, np.maximum(lz, 0.0))
        lam = np.minimum(lam, lz)
    ms["burst"] = round((time.perf_counter() - t) * 1000)
    k = float(np.min(lam)) if len(lam) else float("inf")
    if not math.isfinite(k):
        return None
    ap = max(abs(l["value"]) for l in job["loads"] if l["kind"] == "pressure")
    return {"lam": max(k, 0.0), "applied": ap, "alone": k <= 0.0}


def _burst(job, max_load, mixed=None):
    """Burst pressure of a closed part / pocket: the applied pressure x the safety factor (linear), when pressure is the load.
    With other loads next to it (`mixed`, see _burst_mixed) only the pressure is scaled."""
    pres = [l for l in job["loads"] if l["kind"] == "pressure"]
    if mixed is not None:
        p = mixed["applied"] * mixed["lam"]
        txt = ("The other loads alone already break it, before any pressure is added" if mixed["alone"]
               else f"Bursts at about {p * 10:.3g} bar ({p:.3g} MPa) with the other loads applied")
        return {"bar": round(p * 10, 3), "MPa": round(p, 4), "text": txt, "mixed": True,
                "applied": {"bar": round(mixed["applied"] * 10, 4), "MPa": round(mixed["applied"], 5)}}
    if not pres or not max_load.get("pressure"):
        return None
    if not (len(pres) == len(job["loads"]) or job.get("study") == "burst"):
        return None
    pr = max_load["pressure"]
    ap = max(abs(l["value"]) for l in pres)
    return {"bar": pr["bar"], "MPa": pr["MPa"], "text": f"Bursts at about {pr['text']}",
            "applied": {"bar": round(ap * 10, 4), "MPa": round(ap, 5)}}


def _snap(job, mesh, sol, sg, bn, node_face, mat):
    """Snap-fit check (a prescribed displacement): the largest principal strain on the surface away from the pushed faces
    and away from sharp inside corners (a mesh artefact), against the material's allowed strain, and the force needed."""
    strain = sol.get("strain")
    disp = [l for l in job["loads"] if l["kind"] == "displacement"]
    if strain is None or not disp:
        return None
    pushed = {f for l in disp for f in l["faces"]}
    skip = np.zeros(len(mesh.X), dtype=bool)
    if pushed:
        skip[np.unique(mesh.S[np.isin(mesh.SF, list(pushed))].ravel())] = True
    sb = np.where(skip[bn], -1.0, strain[bn])
    root = {f for l in disp for f in (l.get("root") or [])}
    if root:      # 8D: the strain is read on the picked root faces only
        on_root = np.zeros(len(mesh.X), dtype=bool)
        on_root[np.unique(mesh.S[np.isin(mesh.SF, list(root))].ravel())] = True
        sb = np.where(on_root[bn], sb, -1.0)
    order = np.argsort(-sb)
    pick = None
    for k in order[:300]:
        if sb[k] <= 0:
            break
        if not root and _concave_at(mesh, bn[k], sg):
            continue
        pick = int(bn[k])
        break
    if pick is None:
        pick = int(bn[order[0]])
    peak = float(strain[pick])
    allowed = float(mat.get("strain") or 0.02)
    pct = 100.0 * peak / allowed
    f = np.zeros(3)
    for l in disp:
        f += np.asarray(sol["reactions"].get(l["id"], [0, 0, 0]), float)
    newton = float(np.linalg.norm(f))
    dval = max(abs(float(l["value"])) for l in disp)
    where = _loc(job, mesh, pick, node_face)
    verdict = "ok" if pct <= 80 else ("low" if pct <= 100 else "fail")
    head = "OK" if pct <= 100 else "will crack"
    text = (f"snap fit {head}: root strain {100 * peak:.2f} % is {pct:.0f} % of the {100 * allowed:.1f} % {mat.get('name', '')} "
            f"allows; needs {fmt_force(newton, True)} to deflect {dval:.3g} mm"
            + (f"; highest at {where['tag']}" if where.get("tag") else ""))
    return {"strain": round(peak, 6), "strainPercent": round(100 * peak, 4), "allowed": allowed, "percent": round(pct, 2),
            "ok": pct <= 100, "verdict": verdict, "deflection": dval, "p": where["p"], "face": where["face"], "tag": where.get("tag"),
            "force": {"N": round(newton, 4), "kg": round(newton / G0, 5), "text": fmt_force(newton, True)}, "text": text}


def _load_of(job):
    if job.get("loadMag"):
        n = float(job["loadMag"])
        return {"N": round(n, 4), "kg": round(n / G0, 5), "text": fmt_force(n, True)}
    return {}


def summarize(job, mesh, sol, warns):
    from . import fea
    X = mesh.X
    u, vm, layer, sf = sol["u"], sol["vm"], sol["layer"], sol["sf"]
    sg = fea.outward_signs(X, mesh.T, mesh.S)
    bn, tris, face = _surface(mesh, sg)
    node_face = -np.ones(len(X), dtype=np.int64)
    node_face[mesh.S.ravel()] = np.repeat(mesh.SF, 6)
    dmag = np.linalg.norm(u, axis=1)
    i_vm = bn[int(np.argmax(vm[bn]))]
    i_d = bn[int(np.argmax(dmag[bn]))]
    i_sf = bn[int(np.argmin(sf[bn]))]
    i_lz = bn[int(np.argmax(layer[bn]))]
    sfmin = float(sf[i_sf])
    mat = job["material"]
    target = float(job.get("target") or 2.0)
    warnings = list(warns)
    size = float(job["diag"])
    if float(dmag[i_d]) > 0.05 * size:
        warnings.append({"kind": "large_deflection", "message": f"Large deflection: {dmag[i_d]:.3g} mm is more than 5 % of the "
                         f"part size ({size:.3g} mm); a linear check is not reliable this far (real parts stiffen or buckle)"})
    if sfmin < 1:
        warnings.append({"kind": "yield", "message": "The stress passes the material strength: the part would break or bend "
                         "permanently; linear results beyond that point are not trustworthy"})
    if _concave_at(mesh, i_sf, sg) or _concave_at(mesh, i_vm, sg):
        warnings.append({"kind": "singularity", "message": "The peak stress sits on a sharp inside corner: the stress "
                         "there keeps rising with a finer mesh (a mesh artefact). Read the stress a little away from the corner, "
                         "or round the corner with a fillet"})
    fixed_faces = {f for s in job["supports"] if s["kind"] == "fixed" for f in s["faces"]}
    on_fixed = lambda i: bool(np.any(np.isin(mesh.SF[np.any(mesh.S == i, axis=1)], list(fixed_faces))))  # noqa: E731
    if fixed_faces and on_fixed(i_sf):
        warnings.append({"kind": "support_peak", "message": "The weakest spot is on the edge of a fixed support: a fixed "
                         "face is stiffer than a real clamp, so the stress right there is overstated; read it a little away"})
    # loads: total applied and the load at which it breaks (linear: x safety factor)
    factor = sfmin if math.isfinite(sfmin) else None
    load = {}
    if job.get("loadMag"):
        n = float(job["loadMag"])
        load = {"N": round(n, 4), "kg": round(n / G0, 5), "text": fmt_force(n, True)}
    max_load = _max_load(job, load, factor)
    verdict = "ok" if sfmin >= target else ("low" if sfmin >= 1 else "fail")
    where = _loc(job, mesh, i_sf, node_face)
    burst = _burst(job, max_load, sol.get("burst_mixed"))
    snap = _snap(job, mesh, sol, sg, bn, node_face, mat)
    if max_load.get("text"):
        head = f"holds {max_load['text']}"
    elif max_load.get("pressure"):
        head = f"holds {max_load['pressure']['text']}"
    elif max_load.get("torque"):
        head = f"holds {max_load['torque']['text']}"
    else:
        head = "holds the load"
    sft = f"{sfmin:.2g}" if sfmin < 10 else (f"{sfmin:.0f}" if math.isfinite(sfmin) else "inf")
    text = (f"{head} before it breaks; safety factor {sft} at the applied load (estimate)"
            + (f"; weakest at {where['tag']}" if where.get("tag") else ""))
    if burst:   # 7C: closed part / pocket under pressure: the pressure at which the safety factor reaches 1
        text = (f"{burst['text'][0].lower() + burst['text'][1:]}; safety factor {sft} at the applied {burst['applied']['bar']:.3g} bar (estimate)"
                + (f"; weakest at {where['tag']}" if where.get("tag") else ""))
    mode = "across layers" if (mat.get("layered") and sol["sf_z"][i_sf] < sol["sf_vm"][i_sf]) else "in-layer"
    if mode == "across layers":
        text += " (limited by the layer adhesion: print it in another orientation)"
    pc = job.get("print") or {}
    approx = float(pc.get("infill", 100.0)) < 99.99
    if approx:
        text += f"; infill {pc['infill']:g} % is a homogenised core (approximate)"
    fin = lambda a: (round(float(np.min(a)), 4) if np.isfinite(np.min(a)) else None)  # noqa: E731
    printinfo = {"layered": bool(mat.get("layered")), "anisotropic": bool(pc.get("aniso")), "layerDir": job["layer"],
                 "layerSource": pc.get("layerSource"), "infill": pc.get("infill", 100.0), "walls": pc.get("walls"),
                 "wallThickness": pc.get("wallT"), "pattern": pc.get("pattern"), "approximate": approx,
                 "Ez": mat.get("Ez"),
                 "note": ("Walls at full stiffness, core as a reduced-stiffness solid (Gibson-Ashby power law): an "
                          "approximation, not a slicer simulation" if approx else None)}
    if snap:
        text = snap["text"]
        verdict = snap["verdict"]
    summary = {
        "estimate": True,
        "maxStress": {"value": round(float(vm[i_vm]), 4), "unit": "MPa", **_loc(job, mesh, i_vm, node_face)},
        "maxDeflection": {"value": round(float(dmag[i_d]), 5), "unit": "mm", "vector": [round(float(x), 6) for x in u[i_d]],
                          **_loc(job, mesh, i_d, node_face)},
        "minSafety": {"value": round(sfmin, 4) if math.isfinite(sfmin) else None, "mode": mode, **where},
        "minSafetyInLayer": fin(sol["sf_vm"][bn]), "minSafetyAcrossLayers": fin(sol["sf_z"][bn]) if mat.get("layered") else None,
        "print": printinfo,
        "maxLayerStress": {"value": round(float(layer[i_lz]), 4), "unit": "MPa", "dir": job["layer"], **_loc(job, mesh, i_lz, node_face)},
        "load": load, "maxLoad": max_load, "target": target, "verdict": verdict, "text": text,
        "material": {k: mat.get(k) for k in ("name", "E", "Ez", "nu", "strength", "strengthZ", "density", "source")},
        "reactions": sol["reactions"], "applied": [round(x, 6) for x in sol["applied"]],
        "mass": {"g": round(float(job["volume"]) * float(mat.get("density") or 1.0) / 1000.0, 3), "solid": True},
        "burst": burst, "snap": snap,
    }
    r4 = lambda a: np.round(np.asarray(a, float), 4)  # noqa: E731
    sfb = sf[bn]
    surface = {"nodes": int(len(bn)), "p": r4(X[bn]).ravel().tolist(), "tri": tris.ravel().astype(int).tolist(),
               "face": face.astype(int).tolist(),
               "fields": {"vm": r4(vm[bn]).tolist(), "disp": np.round(u[bn], 6).ravel().tolist(), "dispMag": np.round(dmag[bn], 6).tolist(),
                          "layer": r4(layer[bn]).tolist(), "sf": np.round(np.where(np.isfinite(sfb), np.minimum(sfb, 1e6), 1e6), 4).tolist(),
                          "p1": r4(fea.principal(sol["sig"][bn])[:, 0]).tolist(), "p3": r4(fea.principal(sol["sig"][bn])[:, 2]).tolist()}}
    if sol.get("strain") is not None:
        surface["fields"]["strain"] = np.round(100.0 * sol["strain"][bn], 5).tolist()   # percent
    return {"ok": True, "summary": summary, "surface": surface, "mesh": dict(mesh.info), "warnings": warnings,
            "solver": sol["solver"], "key": job.get("key"), "modelKey": job.get("modelKey"), "sim": job.get("sim"),
            "bodies": job.get("bodies"), "bodyKeys": job.get("bodyKeys"),
            "level": job.get("level")}


# =========================================================================== worker process
def _read_msg(f):
    h = f.read(4)
    if len(h) < 4:
        return None
    (n,) = struct.unpack("<I", h)
    return pickle.loads(f.read(n))


def _write_msg(f, obj):
    b = pickle.dumps(obj, protocol=pickle.HIGHEST_PROTOCOL)
    f.write(struct.pack("<I", len(b)) + b)
    f.flush()


def worker_main():
    out = os.fdopen(os.dup(1), "wb")
    nul = os.open(os.devnull, os.O_WRONLY)
    os.dup2(nul, 1)
    sys.stdout = open(os.devnull, "w")
    inp = sys.stdin.buffer
    try:
        from . import check_deps
        check_deps()
        import netgen.occ  # noqa: F401  (warm up the imports)
        import scipy.sparse.linalg  # noqa: F401
        import skfem  # noqa: F401
        _write_msg(out, {"ready": True})
    except SimError as exc:
        _write_msg(out, {"ready": True, "depError": str(exc)})
    while True:
        msg = _read_msg(inp)
        if msg is None:
            break
        try:
            res = run_job(msg["job"], lambda f, m: _write_msg(out, {"progress": round(float(f), 3), "msg": m}))
            _write_msg(out, {"ok": True, "result": res})
        except SimError as exc:
            _write_msg(out, {"ok": False, "error": str(exc)})
        except MemoryError:
            _write_msg(out, {"ok": False, "error": "Out of memory: use a coarser mesh level or a larger element size"})
        except Exception as exc:  # noqa: BLE001
            import traceback
            _write_msg(out, {"ok": False, "error": f"{exc.__class__.__name__}: {exc}", "trace": traceback.format_exc(limit=6)})


class _Proc:
    def __init__(self):
        env = dict(os.environ)
        env["PYTHONPATH"] = str(ROOT) + os.pathsep + env.get("PYTHONPATH", "")
        flags = 0x08000000 if sys.platform == "win32" else 0
        self.proc = subprocess.Popen([sys.executable, "-m", "cad.sim.worker"], stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, cwd=str(ROOT), env=env,
                                     creationflags=flags)
        self.q: "queue.Queue" = queue.Queue()
        threading.Thread(target=self._read, daemon=True).start()
        self.ready = None

    def _read(self):
        try:
            while True:
                m = _read_msg(self.proc.stdout)
                if m is None:
                    break
                self.q.put(m)
        except Exception:  # noqa: BLE001
            pass
        self.q.put(None)

    def wait_ready(self, timeout):
        try:
            m = self.q.get(timeout=timeout)
        except queue.Empty:
            return None
        self.ready = m
        return m

    def send(self, msg):
        _write_msg(self.proc.stdin, msg)

    def alive(self):
        return self.proc.poll() is None

    def kill(self):
        try:
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(self.proc.pid)], capture_output=True,
                               creationflags=0x08000000, timeout=10)
            self.proc.kill()
            self.proc.wait(timeout=5)
        except Exception:  # noqa: BLE001
            pass


_PROC = None
_PROC_LOCK = threading.Lock()
_RUN_LOCK = threading.Lock()
_CACHE: "OrderedDict[str, dict]" = OrderedDict()
_CACHE_MAX = 40
_JOBS: "OrderedDict[str, dict]" = OrderedDict()
STATS = {"hits": 0, "misses": 0, "killed": 0}


def _proc():
    global _PROC
    with _PROC_LOCK:      # the start-up warm-up and a first run may ask at the same time: one process
        if _PROC is not None and not _PROC.alive():
            _PROC = None
        if _PROC is None:
            p = _Proc()
            r = p.wait_ready(90)
            if r is None:
                p.kill()
                raise SimError("The solver process did not start")
            if r.get("depError"):
                p.kill()
                raise SimError(r["depError"])
            _PROC = p
        return _PROC


def warm_up():
    """Start the solver process ahead of the first run (the server calls this from its background start-up thread),
    so the first check does not wait ~1-2 s for it. Nothing when FORGE_SIM_WORKER=0 or the solver libraries are missing."""
    if os.environ.get("FORGE_SIM_WORKER", "1") == "0":
        return False
    try:
        from . import check_deps
        check_deps()
        _proc()
        return True
    except Exception:  # noqa: BLE001
        return False


def _drop_proc():
    global _PROC
    if _PROC is not None:
        _PROC.kill()
        STATS["killed"] += 1
    _PROC = None


def shutdown():
    _drop_proc()


PHASES = ("meshing", "assembling", "solving", "results")


def phase_of(msg):
    """The run phase a progress message belongs to (meshing / assembling / solving / results), or None."""
    m = str(msg or "").lower()
    for k, words in (("results", ("results", "stresses", "done")), ("solving", ("solving",)),
                     ("assembling", ("assembling",)), ("meshing", ("meshing",))):
        if any(w in m for w in words):
            return k
    return None


def _execute(rec, job, limit):
    """Run a job for registry entry `rec` (updates progress / status in place). Returns the result or raises."""
    if os.environ.get("FORGE_SIM_WORKER", "1") == "0":
        def prog(f, m):
            if rec.get("cancel"):
                raise SimError("Cancelled")
            rec.update(progress=f, message=m, phase=phase_of(m))
        return run_job(job, prog)
    p = _proc()
    rec["pid"] = p.proc.pid
    p.send({"job": job})
    deadline = time.monotonic() + limit if limit and limit > 0 else None
    while True:
        if rec.get("cancel"):
            _drop_proc()
            raise SimError("Cancelled")
        wait = 0.1
        if deadline is not None and time.monotonic() > deadline:
            _drop_proc()
            raise SimError(f"The check took longer than {limit:.0f} s and was stopped: use the Draft level or a larger "
                           "element size (mesh.size), or simplify the part")
        try:
            m = p.q.get(timeout=wait)
        except queue.Empty:
            continue
        if m is None:
            _drop_proc()
            raise SimError("The solver process stopped unexpectedly (out of memory?): try a coarser mesh")
        if "progress" in m:
            rec.update(progress=m["progress"], message=m["msg"], phase=phase_of(m["msg"]))
            continue
        if m.get("ok"):
            return m["result"]
        raise SimError(m.get("error") or "The check failed")


def _new_rec(job):
    jid = uuid.uuid4().hex[:12]
    rec = {"id": jid, "status": "queued", "progress": 0.0, "message": "Waiting", "sim": job.get("sim"),
           "key": job.get("key"), "modelKey": job.get("modelKey"), "level": job.get("level"), "t0": time.time()}
    _JOBS[jid] = rec
    while len(_JOBS) > 50:
        _JOBS.popitem(last=False)
    return rec


def _finish(rec, job, limit):
    with _RUN_LOCK:
        if rec.get("cancel"):
            rec.update(status="cancelled", message="Cancelled")
            return
        rec.update(status="running", message="Starting")
        t0 = time.perf_counter()
        try:
            res = _execute(rec, job, limit)
            res = dict(res, cached=False, wallMs=round((time.perf_counter() - t0) * 1000))
            _CACHE[job["key"]] = res
            while len(_CACHE) > _CACHE_MAX:
                _CACHE.popitem(last=False)
            rec.update(status="done", progress=1.0, message="Done", result=res)
        except SimError as exc:
            st = "cancelled" if str(exc) == "Cancelled" else "error"
            rec.update(status=st, error=str(exc), message=str(exc))
        except Exception as exc:  # noqa: BLE001
            rec.update(status="error", error=f"{exc.__class__.__name__}: {exc}", message=str(exc))


def start(job, limit=None, wait=False, peek=False):
    """Register and start a job; returns the registry record (a cache hit is done at once). `peek`: only look in the
    cache; without a hit nothing runs and the record has status "none" (the UI shows a stored result on opening)."""
    hit = _CACHE.get(job["key"])
    if peek and hit is None:
        return {"id": None, "status": "none", "progress": 0.0, "message": "Not run yet", "sim": job.get("sim"),
                "key": job.get("key"), "modelKey": job.get("modelKey"), "t0": time.time()}
    rec = _new_rec(job)
    if hit is not None:
        _CACHE.move_to_end(job["key"])
        STATS["hits"] += 1
        rec.update(status="done", progress=1.0, message="Done (cached)", result=dict(hit, cached=True))
        return rec
    STATS["misses"] += 1
    limit = time_limit() if limit is None else limit
    if wait:
        _finish(rec, job, limit)
    else:
        threading.Thread(target=_finish, args=(rec, job, limit), daemon=True).start()
    return rec


# =========================================================================== parameter sweeps (7C)
_SWEEP_CACHE: "OrderedDict[str, dict]" = OrderedDict()
MAX_CHECKS = 3     # confirming runs after a sweep (each failed one moves the threshold and is run again)


class _SubRec(dict):
    """The registry record of one sweep step: progress maps into the sweep's bar, Cancel comes from the sweep."""

    def __init__(self, parent, i, n, label):
        super().__init__()
        self.parent, self.i, self.n, self.label = parent, i, n, label

    def get(self, k, d=None):
        return self.parent.get("cancel", d) if k == "cancel" else super().get(k, d)

    def update(self, *a, **kw):
        kw.update(*a)
        if "progress" in kw:
            self.parent["progress"] = round((self.i + float(kw["progress"])) / self.n, 3)
        if "message" in kw:
            self.parent["message"] = f"{self.label}: {kw['message']}"
        if "phase" in kw:
            self.parent["phase"] = kw["phase"]
        if "pid" in kw:
            self.parent["pid"] = kw["pid"]


def _sweep_step(rec, i, n, label, value, make_job, limit, points):
    from . import sweep as SW
    try:
        job = make_job(value)
        job["noModelCache"] = True     # every step is new geometry: keep the cached model of the load case itself
    except SimError as exc:
        pt = {"value": value, "error": str(exc)}
        if points is not None:
            points.append(pt)
            rec["points"] = list(points)
        return pt, None
    hit = _SWEEP_CACHE.get(job["key"])
    if hit is not None:
        _SWEEP_CACHE.move_to_end(job["key"])
        pt = dict(hit, value=value)
    else:
        full = _CACHE.get(job["key"])
        try:
            if full is None:
                full = _execute(_SubRec(rec, i, n, label), job, limit)
                full = dict(full, cached=False)
            pt = SW.point_of(value, full)
            _SWEEP_CACHE[job["key"]] = {k: v for k, v in pt.items() if k != "value"}
            while len(_SWEEP_CACHE) > 400:
                _SWEEP_CACHE.popitem(last=False)
        except SimError as exc:
            if str(exc) == "Cancelled":
                raise
            pt = {"value": value, "error": str(exc)}
    if points is not None:
        points.append(pt)
        rec["points"] = list(points)
    rec["progress"] = round((i + 1) / n, 3)
    return pt, job


def _finish_sweep(rec, spec, make_job, limit):
    from . import sweep as SW
    with _RUN_LOCK:
        if rec.get("cancel"):
            rec.update(status="cancelled", message="Cancelled")
            return
        rec.update(status="running", message="Starting")
        t0 = time.perf_counter()
        try:
            vals = spec["values"]
            n = len(vals) + (MAX_CHECKS if spec.get("confirm") else 0)
            points = []
            target = None
            for i, v in enumerate(vals):
                if rec.get("cancel"):
                    raise SimError("Cancelled")
                _pt, job = _sweep_step(rec, i, n, f"Step {i + 1} of {len(vals)}, {spec['param']} = {v:.4g}", v, make_job, limit, points)
                if job is not None and target is None:
                    target = job.get("target")
            target = float(spec.get("target") or target or 2.0)
            th = SW.threshold(points, target)
            checks = []
            if th is not None and spec.get("confirm") and th["interpolated"]:
                # real runs at the interpolated value (a coarse mesh makes the curve jump a little): each failed check is
                # added to the curve and the crossing is interpolated again, at most MAX_CHECKS runs
                for k in range(MAX_CHECKS):
                    if rec.get("cancel"):
                        raise SimError("Cancelled")
                    pt, _j = _sweep_step(rec, len(vals) + k, n, f"Checking {spec['param']} = {th['value']:.4g}", th["value"], make_job, limit, None)
                    if "error" in pt:
                        break
                    pt["check"] = True
                    checks.append(pt)
                    ok = pt["sf"] is None or pt["sf"] >= target * 0.995
                    conf = {"sf": pt["sf"], "ok": bool(ok)}
                    if ok:
                        th["confirmed"] = conf
                        break
                    th2 = SW.threshold(sorted(points + checks, key=lambda q: q["value"]), target)
                    if th2 is None or k == MAX_CHECKS - 1:
                        th["confirmed"] = conf
                        break
                    th = th2
                points = sorted(points + checks, key=lambda q: q["value"])
            res = {"ok": True, "sweep": True, "sim": spec.get("sim"), "param": spec["param"], "from": vals[0], "to": vals[-1],
                   "steps": len(vals), "level": spec.get("level"), "metric": spec.get("metric") or "sf", "target": target,
                   "points": points, "threshold": th, "text": SW.sweep_text(spec["param"], th, target),
                   "wallMs": round((time.perf_counter() - t0) * 1000)}
            rec.update(status="done", progress=1.0, message="Done", result=res)
        except SimError as exc:
            st = "cancelled" if str(exc) == "Cancelled" else "error"
            rec.update(status=st, error=str(exc), message=str(exc))
        except Exception as exc:  # noqa: BLE001
            rec.update(status="error", error=f"{exc.__class__.__name__}: {exc}", message=str(exc))


def start_sweep(spec, make_job, limit=None, wait=False):
    """One job for the whole sweep. `spec` {sim, param, values, confirm, target?, level, metric}; `make_job(value)` builds
    the solver job of one step (service.sim_sweep: the model rebuilt with the parameter copy). Status carries `step`
    progress and the `points` finished so far; the result is {sweep: True, points, threshold, text, ...}."""
    rec = _new_rec({"sim": spec.get("sim"), "key": "sweep:" + str(uuid.uuid4().hex[:8]), "modelKey": None, "level": spec.get("level")})
    rec.update(kind="sweep", steps=len(spec["values"]), points=[])
    limit = time_limit() if limit is None else limit
    if wait:
        _finish_sweep(rec, spec, make_job, limit)
    else:
        threading.Thread(target=_finish_sweep, args=(rec, spec, make_job, limit), daemon=True).start()
    return rec


def status(jid, full=True):
    rec = _JOBS.get(jid)
    if rec is None:
        raise SimError(f"Unknown job '{jid}'")
    out = {k: v for k, v in rec.items() if k not in ("result", "cancel") and not k.startswith("_")}
    out["elapsed"] = round(time.time() - rec["t0"], 2)
    if rec.get("result") is not None:
        out["result"] = rec["result"] if full else {k: v for k, v in rec["result"].items() if k != "surface"}
    return out


def cancel(jid):
    rec = _JOBS.get(jid)
    if rec is None:
        raise SimError(f"Unknown job '{jid}'")
    if rec["status"] in ("queued", "running"):
        rec["cancel"] = True
        if rec["status"] == "queued":
            rec.update(status="cancelled", message="Cancelled")
    return {"id": jid, "status": rec["status"]}


def clear_cache():
    _CACHE.clear()


if __name__ == "__main__":
    worker_main()
