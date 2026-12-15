"""Strength check (Stage 7): linear static finite elements on a body.

Modules (all loaded lazily: importing `cad` or starting the server never imports netgen / scikit-fem):
- `materials.py`  material table (E, nu, strengths, density, allowed strain; typical values) + stiffness tensor
- `mesh.py`       quadratic tetrahedral mesh of a BREP with netgen (gmsh fallback when importable)
- `fea.py`        assembly / solve / stresses (Tet10, vectorised numpy + scipy sparse; quadrature from scikit-fem)
- `loads.py`      load case -> job (faces by name, units, directions) in the app process; job -> nodal loads / supports
- `worker.py`     worker process (progress, cancel, time limit), result cache, job registry used by the API / CLI
"""
from __future__ import annotations

INSTALL_HINT = "pip install netgen-mesher scikit-fem"


class SimError(Exception):
    """A load case problem with a plain message (shown to the user as is)."""


def check_deps():
    """Raise SimError naming the pip command when the solver libraries are missing."""
    missing = []
    try:
        import netgen  # noqa: F401
        import netgen.occ  # noqa: F401
    except ImportError:
        missing.append("netgen-mesher")
    try:
        import skfem  # noqa: F401
    except ImportError:
        missing.append("scikit-fem")
    try:
        import scipy.sparse  # noqa: F401
    except ImportError:
        missing.append("scipy")
    if missing:
        raise SimError("The strength check needs " + " and ".join(missing) + " (not installed). Install with: "
                       + "pip install " + " ".join(missing) + " (in the app's Python environment), then restart.")
