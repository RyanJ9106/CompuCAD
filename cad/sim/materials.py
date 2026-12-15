"""Materials for the strength check: stiffness, strength, density. Typical values, not measured.

FDM plastics are printed parts (not the raw resin): `strength` = tensile strength along the layers (in the layer
plane), `strengthZ` = across the layers (layer adhesion), both MPa; `E` MPa, `nu`, `density` g/cm3, `strain` = allowed
strain for snap fits (7C). Metals: `strength` = yield strength, no layers (`layered` false). Every entry carries
`source: "typical"`: the UI shows them as editable defaults.

`stiffness(mat, layer_dir, layered)` returns the 6x6 Voigt matrix (order xx, yy, zz, yz, xz, xy; engineering shear
strains) the solver uses: isotropic, or (7B) transversely isotropic about the layer direction: `E` in the layer plane,
`Ez` across the layers (default 0.85 E for printed plastics), shear across G13 = E Ez / (E + Ez + 2 nu Ez) (which
is E / 2(1+nu) when Ez = E), Poisson's ratio `nu` everywhere. Infill (`infill_factors`): a core of relative density rho
scales stiffness by rho^n and strength by rho^(n+0.3) (Gibson-Ashby style power laws; n per pattern, an approximation
that is labelled as such in the summary); the walls are modelled at full stiffness (see worker.py `element_scale`).
Project overrides (`project["materials"]`: {name: {E, Ez, nu, strength, strengthZ, density, strain, base?}}) replace
table values; every value shows its source (`typical` table value / `project` override / `custom` load case override).
"""
from __future__ import annotations

import numpy as np

from . import SimError

MATERIALS = {
    "PLA":       {"E": 3000.0, "Ez": 2550.0, "nu": 0.35, "strength": 50.0, "strengthZ": 30.0, "density": 1.24, "strain": 0.020, "layered": True},
    "PETG":      {"E": 2000.0, "Ez": 1700.0, "nu": 0.38, "strength": 45.0, "strengthZ": 28.0, "density": 1.27, "strain": 0.040, "layered": True},
    "ABS":       {"E": 2000.0, "Ez": 1700.0, "nu": 0.35, "strength": 35.0, "strengthZ": 20.0, "density": 1.04, "strain": 0.030, "layered": True},
    "ASA":       {"E": 2000.0, "Ez": 1700.0, "nu": 0.35, "strength": 40.0, "strengthZ": 22.0, "density": 1.07, "strain": 0.030, "layered": True},
    "PC":        {"E": 2300.0, "Ez": 1955.0, "nu": 0.37, "strength": 55.0, "strengthZ": 35.0, "density": 1.20, "strain": 0.040, "layered": True},
    "Nylon":     {"E": 1400.0, "Ez": 1190.0, "nu": 0.39, "strength": 45.0, "strengthZ": 25.0, "density": 1.14, "strain": 0.060, "layered": True},
    "Resin":     {"E": 2500.0, "Ez": 2125.0, "nu": 0.35, "strength": 50.0, "strengthZ": 45.0, "density": 1.15, "strain": 0.020, "layered": True},
    "Aluminium": {"E": 69000.0, "Ez": 69000.0, "nu": 0.33, "strength": 276.0, "strengthZ": 276.0, "density": 2.70, "strain": 0.004, "layered": False},
    "Steel":     {"E": 210000.0, "Ez": 210000.0, "nu": 0.30, "strength": 250.0, "strengthZ": 250.0, "density": 7.85, "strain": 0.0012, "layered": False},
}
for _k, _v in MATERIALS.items():
    _v["name"] = _k
    _v["source"] = "typical"
ALIASES = {"aluminum": "Aluminium", "al": "Aluminium", "6061": "Aluminium", "aluminium 6061": "Aluminium",
           "aluminium": "Aluminium", "steel": "Steel", "nylon": "Nylon", "pa": "Nylon", "resin": "Resin"}
OVERRIDE_KEYS = ("E", "Ez", "nu", "strength", "strengthZ", "density", "strain")
NONLINEAR = {"TPU": "TPU is a flexible (non-linear) material: the linear strength check can't model it"}


def get(spec, project_material=None, project=None):
    """Material dict from a name, an override dict ({"E", "nu", "strength", "strengthZ", base?}) or None (the
    project's material, else PLA). Raises SimError for unknown / non-linear materials."""
    base_name = None
    over = {}
    if isinstance(spec, dict):
        over = {k: v for k, v in spec.items() if k in OVERRIDE_KEYS}
        base_name = spec.get("base") or spec.get("name") or project_material
    else:
        base_name = spec or project_material
    name = str(base_name or "PLA")
    if name.upper() in NONLINEAR:
        raise SimError(NONLINEAR[name.upper()])
    pm = (project or {}).get("materials") or {}
    if name in pm and isinstance(pm[name], dict):   # 7B: a project-level table entry (may name a `base` material)
        entry = {k: v for k, v in pm[name].items() if k in OVERRIDE_KEYS}
        base = pm[name].get("base") or (name if name in MATERIALS else None)
        mat = get(dict(entry, base=base or "PLA"), None, None)
        mat["name"] = name
        mat["source"] = "project"
        for k, v in over.items():
            mat[k] = float(v)
            mat["source"] = "custom"
        return _finish(mat)
    key = name if name in MATERIALS else ALIASES.get(name.lower()) or next((k for k in MATERIALS if k.lower() == name.lower()), None)
    if key is None:
        if over and {"E", "nu", "strength"} <= set(over):
            mat = {"E": 0, "nu": 0, "strength": 0, "strengthZ": None, "density": 1.0, "strain": 0.02, "layered": False,
                   "name": name, "source": "custom"}
        else:
            raise SimError(f"Unknown material '{name}' (known: {', '.join(MATERIALS)})")
    else:
        mat = dict(MATERIALS[key])
    for k, v in over.items():
        mat[k] = float(v)
        mat["source"] = "custom"
    return _finish(mat)


def _finish(mat):
    if mat.get("strengthZ") is None:
        mat["strengthZ"] = mat["strength"]
    if mat.get("Ez") is None or (mat.get("E") and "Ez" in mat and not mat.get("layered") and False):
        mat["Ez"] = mat["E"]
    E, nu = float(mat["E"]), float(mat["nu"])
    if E <= 0 or not (-0.99 < nu < 0.5) or float(mat["strength"]) <= 0:
        raise SimError("Material values out of range (E > 0, -1 < nu < 0.5, strength > 0)")
    return mat


PAIRS = ((0, 0), (1, 1), (2, 2), (1, 2), (0, 2), (0, 1))


def _c4(C):
    T = np.zeros((3, 3, 3, 3))
    for a, (i, j) in enumerate(PAIRS):
        for b, (k, l) in enumerate(PAIRS):
            for p, q in ((i, j), (j, i)):
                for r, t in ((k, l), (l, k)):
                    T[p, q, r, t] = C[a, b]
    return T


def _voigt(T):
    return np.array([[T[i, j, k, l] for (k, l) in PAIRS] for (i, j) in PAIRS])


def iso_matrix(E, nu):
    lam = E * nu / ((1 + nu) * (1 - 2 * nu))
    mu = E / (2 * (1 + nu))
    C = np.zeros((6, 6))
    C[:3, :3] = lam
    C[0, 0] = C[1, 1] = C[2, 2] = lam + 2 * mu
    C[3, 3] = C[4, 4] = C[5, 5] = mu
    return C


def layer_frame(d):
    """Orthonormal matrix Q (columns e1, e2, e3 = d) for a layer direction d."""
    d = np.asarray(d, float)
    d = d / np.linalg.norm(d)
    a = np.array([1.0, 0, 0]) if abs(d[0]) < 0.9 else np.array([0, 1.0, 0])
    e1 = np.cross(d, a)
    e1 /= np.linalg.norm(e1)
    e2 = np.cross(d, e1)
    return np.stack([e1, e2, d], 1)


def transverse_matrix(E1, E3, nu, G13=None):
    """Voigt stiffness of a transversely isotropic material, axis 3 = the layer direction (plane 1-2 = in layer)."""
    G13 = G13 or E1 * E3 / (E1 + E3 + 2 * nu * E3)
    S = np.zeros((6, 6))
    S[0, 0] = S[1, 1] = 1 / E1
    S[2, 2] = 1 / E3
    S[0, 1] = S[1, 0] = -nu / E1
    S[0, 2] = S[2, 0] = S[1, 2] = S[2, 1] = -nu / E1
    S[3, 3] = S[4, 4] = 1 / G13
    S[5, 5] = 2 * (1 + nu) / E1
    return np.linalg.inv(S)


def stiffness(mat, layer_dir=None, layered=False):
    """6x6 Voigt stiffness (MPa). Isotropic unless `layered` (and the material is a layered print material and a layer
    direction is given): then transversely isotropic about `layer_dir` (7B)."""
    E, nu = float(mat["E"]), float(mat["nu"])
    Ez = float(mat.get("Ez") or E)
    if not (layered and mat.get("layered") and layer_dir is not None) or abs(Ez - E) < 1e-9 * E:
        return iso_matrix(E, nu)
    Cl = transverse_matrix(E, Ez, nu)
    Q = layer_frame(layer_dir)
    T = np.einsum("ia,jb,kc,ld,abcd->ijkl", Q, Q, Q, Q, _c4(Cl))
    C = _voigt(T)
    return 0.5 * (C + C.T)


# infill pattern -> stiffness exponent n (Gibson-Ashby: stretch-dominated lattices ~ 1, bending-dominated ~ 2)
INFILL_EXPONENT = {"grid": 1.3, "lines": 1.6, "triangles": 1.1, "cubic": 1.2, "gyroid": 1.3, "honeycomb": 1.6,
                   "concentric": 1.5}
INFILL_DEFAULT = "gyroid"


def infill_factors(infill, pattern=None):
    """(stiffness factor, strength factor) of an infill core of `infill` percent (rho^n, rho^(n+0.3)); 100 -> (1, 1)."""
    rho = max(0.01, min(1.0, float(infill) / 100.0))
    if rho >= 0.9999:
        return 1.0, 1.0
    n = INFILL_EXPONENT.get(str(pattern or INFILL_DEFAULT).lower(), 1.3)
    return rho ** n, rho ** (n + 0.3)


def public_table(project=None):
    """The table for the UI / API (7A / 7B): {name: values incl. `source`}, TPU listed as refused. Project overrides
    (`project["materials"]`) are merged in (`source` "project"; `overrides` lists the changed keys)."""
    out = {k: dict(v) for k, v in MATERIALS.items()}
    for name, ent in ((project or {}).get("materials") or {}).items():
        if not isinstance(ent, dict):
            continue
        try:
            m = get(name, None, project)
        except SimError as exc:
            out[name] = {"refused": str(exc)}
            continue
        m["overrides"] = [k for k in ent if k in OVERRIDE_KEYS]
        out[name] = m
    for k, why in NONLINEAR.items():
        out[k] = {"refused": why}
    return out
