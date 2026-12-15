"""Materials for the strength check: stiffness, strength, density. Typical values, not measured.

FDM plastics are printed parts (not the raw resin): `strength` = tensile strength along the layers (in the layer
plane), `strengthZ` = across the layers (layer adhesion), both MPa; `E` MPa, `nu`, `density` g/cm3, `strain` = allowed
strain for snap fits (7C). Metals: `strength` = yield strength, no layers (`layered` false). Every entry carries
`source: "typical"`: the UI shows them as editable defaults.

`stiffness(mat, layer_dir)` returns the 6x6 Voigt matrix (order xx, yy, zz, yz, xz, xy; engineering shear strains) the
solver uses. Today it is isotropic; 7B adds the transversely isotropic case (layer direction) and the infill core here
without touching the solver (fea.py takes any symmetric 6x6 matrix per body).
"""
from __future__ import annotations

import numpy as np

from . import SimError

MATERIALS = {
    "PLA":       {"E": 3000.0, "nu": 0.35, "strength": 50.0, "strengthZ": 30.0, "density": 1.24, "strain": 0.020, "layered": True},
    "PETG":      {"E": 2000.0, "nu": 0.38, "strength": 45.0, "strengthZ": 28.0, "density": 1.27, "strain": 0.040, "layered": True},
    "ABS":       {"E": 2000.0, "nu": 0.35, "strength": 35.0, "strengthZ": 20.0, "density": 1.04, "strain": 0.030, "layered": True},
    "ASA":       {"E": 2000.0, "nu": 0.35, "strength": 40.0, "strengthZ": 22.0, "density": 1.07, "strain": 0.030, "layered": True},
    "PC":        {"E": 2300.0, "nu": 0.37, "strength": 55.0, "strengthZ": 35.0, "density": 1.20, "strain": 0.040, "layered": True},
    "Nylon":     {"E": 1400.0, "nu": 0.39, "strength": 45.0, "strengthZ": 25.0, "density": 1.14, "strain": 0.060, "layered": True},
    "Resin":     {"E": 2500.0, "nu": 0.35, "strength": 50.0, "strengthZ": 45.0, "density": 1.15, "strain": 0.020, "layered": True},
    "Aluminium": {"E": 69000.0, "nu": 0.33, "strength": 276.0, "strengthZ": 276.0, "density": 2.70, "strain": 0.004, "layered": False},
    "Steel":     {"E": 210000.0, "nu": 0.30, "strength": 250.0, "strengthZ": 250.0, "density": 7.85, "strain": 0.0012, "layered": False},
}
for _k, _v in MATERIALS.items():
    _v["name"] = _k
    _v["source"] = "typical"
ALIASES = {"aluminum": "Aluminium", "al": "Aluminium", "6061": "Aluminium", "aluminium 6061": "Aluminium",
           "aluminium": "Aluminium", "steel": "Steel", "nylon": "Nylon", "pa": "Nylon", "resin": "Resin"}
NONLINEAR = {"TPU": "TPU is a flexible (non-linear) material: the linear strength check can't model it"}


def get(spec, project_material=None):
    """Material dict from a name, an override dict ({"E", "nu", "strength", "strengthZ", base?}) or None (the
    project's material, else PLA). Raises SimError for unknown / non-linear materials."""
    base_name = None
    over = {}
    if isinstance(spec, dict):
        over = {k: v for k, v in spec.items() if k in ("E", "nu", "strength", "strengthZ", "density", "strain")}
        base_name = spec.get("base") or spec.get("name") or project_material
    else:
        base_name = spec or project_material
    name = str(base_name or "PLA")
    if name.upper() in NONLINEAR:
        raise SimError(NONLINEAR[name.upper()])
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
    if mat.get("strengthZ") is None:
        mat["strengthZ"] = mat["strength"]
    E, nu = float(mat["E"]), float(mat["nu"])
    if E <= 0 or not (-0.99 < nu < 0.5) or float(mat["strength"]) <= 0:
        raise SimError("Material values out of range (E > 0, -1 < nu < 0.5, strength > 0)")
    return mat


def stiffness(mat, layer_dir=None):
    """6x6 Voigt stiffness (MPa). Isotropic; `layer_dir` is accepted for the 7B transversely isotropic model."""
    E, nu = float(mat["E"]), float(mat["nu"])
    lam = E * nu / ((1 + nu) * (1 - 2 * nu))
    mu = E / (2 * (1 + nu))
    C = np.zeros((6, 6))
    C[:3, :3] = lam
    C[0, 0] = C[1, 1] = C[2, 2] = lam + 2 * mu
    C[3, 3] = C[4, 4] = C[5, 5] = mu
    return C


def public_table():
    """The table for the UI / API (7A / 7B): {name: values}, TPU listed as refused."""
    out = {k: dict(v) for k, v in MATERIALS.items()}
    for k, why in NONLINEAR.items():
        out[k] = {"refused": why}
    return out
