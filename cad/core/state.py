"""Rebuild state, evaluation context and the feature error type."""
from __future__ import annotations

import math
import re

import cadquery as cq
from OCP.TopAbs import TopAbs_SOLID
from OCP.TopExp import TopExp
from OCP.TopTools import TopTools_IndexedMapOfShape

from ..params import evaluate


class FeatureError(Exception):
    pass


# OCCT exception class -> plain words (the class name is kept only in the trace)
_OCCT_REASONS = {
    "StdFail_NotDone": "the geometry kernel could not complete the operation",
    "Standard_ConstructionError": "the geometry could not be constructed from these values",
    "Standard_DomainError": "a value is outside the range the geometry kernel accepts",
    "Standard_NullObject": "an input geometry is empty",
    "Standard_NoSuchObject": "a referenced geometry does not exist",
    "Standard_OutOfRange": "a value is out of range",
    "Standard_RangeError": "a value is out of range",
    "Standard_DimensionError": "the inputs have mismatched dimensions",
    "Standard_TypeMismatch": "an input has the wrong geometry type",
    "Standard_NumericError": "a numeric error occurred (check for zero or extreme values)",
    "Standard_DivideByZero": "a division by zero occurred (check for zero values)",
    "BRepExtrema_UnCompatibleShape": "the shapes cannot be measured against each other",
    "Standard_Failure": "the geometry kernel failed",
}
_PY_INTERNAL = (TypeError, KeyError, AttributeError, IndexError, NameError, UnboundLocalError,
                AssertionError, RecursionError)


def feature_label(ftype):
    """'press_pull' -> 'Press pull' (for messages)."""
    t = str(ftype or "Feature").replace("_", " ").strip()
    return (t[:1].upper() + t[1:]) if t else "Feature"


def _occt_class(exc):
    names = [c.__name__ for c in type(exc).__mro__]
    for n in names:
        if n in _OCCT_REASONS:
            return n
    m = re.search(r"\b(StdFail_\w+|Standard_\w+|BRep\w*_\w+|Geom\w*_\w+)\b", str(exc) or "")
    return m.group(1) if m else None


def friendly_error(ftype, exc):
    """Message for a non-FeatureError exception raised by a feature handler: '<Type> failed: <short reason>'.

    Raw OCCT class names and Python internals (NoneType, KeyError, ...) are not shown; the full traceback
    is kept separately by the caller.
    """
    label = feature_label(ftype)
    occ = _occt_class(exc)
    if occ:
        reason = _OCCT_REASONS.get(occ, "the geometry kernel failed")
    elif isinstance(exc, ZeroDivisionError):
        reason = "a division by zero occurred (check for zero values)"
    elif isinstance(exc, (OverflowError, FloatingPointError)):
        reason = "a value is too large"
    elif isinstance(exc, MemoryError):
        reason = "out of memory"
    elif isinstance(exc, _PY_INTERNAL):
        reason = "a required input is missing or has the wrong form (internal error – see the details)"
    else:
        txt = (str(exc) or "").strip().splitlines()
        reason = txt[0].strip() if txt else ""
        if len(reason) > 160:
            reason = reason[:157].rstrip() + "..."
        if not reason or "pyparsing" in reason or "Traceback" in reason:
            reason = "unexpected error (see the details)"
    return f"{label} failed: {reason}"


class State:
    def __init__(self):
        self.bodies: list[dict] = []
        self.sketches: dict = {}
        self.planes: dict = {}
        self.axes: dict = {}
        self.points: dict = {}     # construction points: fid -> np.array([x, y, z])
        self.cdisplay: dict = {}   # construction display frames (plane rect / axis segment): fid -> dict
        self.tools: dict = {}
        self.feat_comp: dict = {}  # Stage 5.0: feature id -> component id (core/assembly.py; empty without components)
        self.joint_origins: dict = {}  # Stage 5A: joint_origin feature id -> {frame} (cad/assembly/joints.py)
        self.counter = 0
        self.cur_hash = ""
        self.warnings: list = []
        self.feature: dict | None = None   # the feature being rebuilt (set by rebuild(), not copied)

    def copy(self):
        s = State()
        s.bodies = [dict(b) for b in self.bodies]
        s.sketches = dict(self.sketches)
        s.planes = dict(self.planes)
        s.axes = dict(self.axes)
        s.points = dict(self.points)
        s.cdisplay = dict(self.cdisplay)
        s.tools = dict(self.tools)
        s.feat_comp = dict(self.feat_comp)
        s.joint_origins = dict(self.joint_origins)
        s.counter = self.counter
        return s

    def body(self, bid):
        for b in self.bodies:
            if b["id"] == bid or b["name"] == bid:
                return b
        raise FeatureError(f"Body '{bid}' not found")

    def new_body(self, shape, base_id):
        self.counter += 1
        bid = base_id
        existing = {b["id"] for b in self.bodies}
        k = 1
        while bid in existing:
            k += 1
            bid = f"{base_id}.{k}"
        b = {"id": bid, "name": f"Body{self.counter}", "shape": shape, "key": f"{self.cur_hash}:{bid}"}
        self.bodies.append(b)
        return b

    def set_shape(self, b, shape):
        b["shape"] = shape
        b["key"] = f"{self.cur_hash}:{b['id']}"

    def set_shape_split(self, b, shape):
        """Store `shape` on body `b` keeping the one-solid-per-body rule.

        The biggest solid stays on `b`; every other solid becomes a new body `<id>.k` named `<name> (k)`,
        appended to the body list. Returns `[b, *new bodies]`. Raises FeatureError when `shape` holds no solid.
        """
        sol = _solids(shape) if shape is not None else []
        if not sol:
            raise FeatureError(f"The result for body {b['name']} has no solid geometry")
        if len(sol) == 1:
            self.set_shape(b, sol[0])
            return [b]
        order = sorted(range(len(sol)), key=lambda i: -_safe_volume(sol[i]))   # stable: ties keep OCCT order
        sol = [sol[i] for i in order]
        self.set_shape(b, sol[0])
        existing = {x["id"] for x in self.bodies}
        names = {x["name"] for x in self.bodies}
        out = [b]
        k = 1
        for s in sol[1:]:
            k += 1
            while f"{b['id']}.{k}" in existing or f"{b['name']} ({k})" in names:
                k += 1
            nid = f"{b['id']}.{k}"
            nb = {"id": nid, "name": f"{b['name']} ({k})", "shape": s, "key": f"{self.cur_hash}:{nid}"}
            existing.add(nid)
            names.add(nb["name"])
            self.bodies.append(nb)
            out.append(nb)
        return out


class Ctx:
    def __init__(self, values):
        self.values = values

    def ev(self, x, default=None):
        if x is None or x == "":
            if default is None:
                raise FeatureError("Missing value")
            return float(default)
        return evaluate(x, self.values)

    def vec(self, v, default=(0, 0, 0)):
        if v is None:
            return cq.Vector(*default)
        if isinstance(v, str):
            axes = {"X": (1, 0, 0), "Y": (0, 1, 0), "Z": (0, 0, 1), "-X": (-1, 0, 0), "-Y": (0, -1, 0), "-Z": (0, 0, -1)}
            if v.upper() in axes:
                return cq.Vector(*axes[v.upper()])
            raise FeatureError(f"Bad direction '{v}'")
        return cq.Vector(*[self.ev(c) for c in v])


def _solids(shape):
    """The distinct solids of `shape` (cq.Solid wrappers), like `shape.Solids()` but ~100x faster: iterating
    the OCCT shape map from Python (what Shape.Solids does) costs ~1.5 ms per call, and rebuild() calls
    this dozens of times per feature."""
    try:
        w = shape.wrapped
        if w.ShapeType() == TopAbs_SOLID:
            return [cq.Solid(w)]
        m = TopTools_IndexedMapOfShape()
        TopExp.MapShapes_s(w, TopAbs_SOLID, m)
        return [cq.Solid(m.FindKey(i)) for i in range(1, m.Extent() + 1)]
    except Exception:  # noqa: BLE001
        return []


def _safe_volume(shape):
    try:
        return float(shape.Volume())
    except Exception:  # noqa: BLE001
        return 0.0


# --------------------------------------------------------------------------- input checks for handlers

def _empty(v):
    if v is None or v == "" or v == [] or v == {}:
        return True
    if isinstance(v, dict) and "items" in v and not v.get("items") and not v.get("selector"):
        return True   # an empty pick list: {"items": []}
    return False


def require_selection(f, *keys, msg=None):
    """Return the first non-empty `f[key]`; raise FeatureError(msg) when every key is empty.

    "Empty" is None, "", [], {} or a pick dict `{"items": []}` without a selector.
    """
    for k in keys:
        v = f.get(k)
        if not _empty(v):
            return v
    raise FeatureError(msg or f"Select {' or '.join(keys) if keys else 'something'} first")


def require_positive(name, v):
    """Return `v` as a float; raise FeatureError when it is not a finite number > 0."""
    try:
        x = float(v)
    except (TypeError, ValueError):
        raise FeatureError(f"{name} must be a number") from None
    if not math.isfinite(x) or x <= 0:
        raise FeatureError(f"{name} must be greater than 0 (got {x:g})")
    return x


def _model_size(state):
    if not state.bodies:
        return 1000.0
    try:
        # union of the per-body (memoised) optimal boxes: the same box as the compound's, but a body that did
        # not change is never measured again (an optimal box of a big filleted body costs ~0.5 s)
        from OCP.Bnd import Bnd_Box
        from .ops import _bbox
        u = Bnd_Box()
        for b in state.bodies:
            u.Add(_bbox(b["shape"]).wrapped)
        from cadquery.occ_impl.geom import BoundBox
        diag = BoundBox(u).DiagonalLength
    except Exception:  # noqa: BLE001
        diag = cq.Compound.makeCompound([b["shape"] for b in state.bodies]).BoundingBox().DiagonalLength
    return max(diag * 2 + 10, 100.0)
