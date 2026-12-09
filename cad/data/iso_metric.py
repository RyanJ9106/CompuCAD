"""ISO metric screw threads (ISO 68-1 / ISO 261 / ISO 262) and clearance holes (ISO 273), M1.6 – M64.

Read-only data shared by the Hole and Thread features and served to the UI by `GET /api/threads`.

Per size (all mm):
  D        nominal (major) diameter
  P        coarse pitch;  fine: the common ISO 262 fine pitches
  D1       basic minor diameter of the internal thread  = D - 1.082532 P   (5/8 H deep)
  d3       minor diameter of the external thread        = D - 1.226869 P   (17/24 H deep)
  tap      standard tap drill (≈ D - P, rounded to a stock drill)
  fine_c / medium_c / coarse_c   ISO 273 clearance holes (fine / medium / coarse series)
  cbD, cbH counterbore for an ISO 4762 socket head cap screw (head ⌀ + clearance, head height + clearance)
  csD      countersink diameter for an ISO 10642 countersunk screw (90°)
  insert   typical heat-set insert hole (only the common small sizes; check the insert datasheet)
"""
from __future__ import annotations

import math

H_FACTOR = math.sqrt(3) / 2          # fundamental triangle height H = 0.866025 P
D1_FACTOR = 1.082532                 # D1 = D - 1.082532 P   (5/8 H)
D3_FACTOR = 1.226869                 # d3 = D - 1.226869 P   (17/24 H)

# size: (D, coarse P, fine pitches, ISO 273 fine, medium, coarse, cbD, cbH, csD, insert)
_ROWS = [
    ("M1.6", 1.6, 0.35, [0.2], 1.7, 1.8, 2.0, 3.5, 1.8, 3.5, None),
    ("M2", 2.0, 0.4, [0.25], 2.2, 2.4, 2.6, 4.4, 2.2, 4.4, 3.2),
    ("M2.5", 2.5, 0.45, [0.35], 2.7, 2.9, 3.1, 5.5, 2.7, 5.5, 3.6),
    ("M3", 3.0, 0.5, [0.35], 3.2, 3.4, 3.6, 6.5, 3.3, 6.6, 4.0),
    ("M4", 4.0, 0.7, [0.5], 4.3, 4.5, 4.8, 8.0, 4.4, 8.8, 5.6),
    ("M5", 5.0, 0.8, [0.5], 5.3, 5.5, 5.8, 10.0, 5.4, 10.6, 6.4),
    ("M6", 6.0, 1.0, [0.75], 6.4, 6.6, 7.0, 11.0, 6.5, 12.8, 8.0),
    ("M8", 8.0, 1.25, [1.0, 0.75], 8.4, 9.0, 10.0, 15.0, 8.6, 17.6, 9.6),
    ("M10", 10.0, 1.5, [1.25, 1.0, 0.75], 10.5, 11.0, 12.0, 18.0, 10.8, 21.5, 12.0),
    ("M12", 12.0, 1.75, [1.5, 1.25, 1.0], 13.0, 13.5, 14.5, 20.0, 12.8, 25.5, 14.0),
    ("M14", 14.0, 2.0, [1.5, 1.25, 1.0], 15.0, 15.5, 16.5, 24.0, 14.5, 28.8, None),
    ("M16", 16.0, 2.0, [1.5, 1.0], 17.0, 17.5, 18.5, 26.0, 16.5, 33.6, None),
    ("M18", 18.0, 2.5, [2.0, 1.5, 1.0], 19.0, 20.0, 21.0, 30.0, 18.5, 37.0, None),
    ("M20", 20.0, 2.5, [2.0, 1.5, 1.0], 21.0, 22.0, 24.0, 33.0, 21.0, 40.4, None),
    ("M22", 22.0, 2.5, [2.0, 1.5, 1.0], 23.0, 24.0, 26.0, 36.0, 22.5, 44.0, None),
    ("M24", 24.0, 3.0, [2.0, 1.5, 1.0], 25.0, 26.0, 28.0, 40.0, 25.0, 48.0, None),
    ("M27", 27.0, 3.0, [2.0, 1.5, 1.0], 28.0, 30.0, 32.0, 44.0, 28.5, 54.0, None),
    ("M30", 30.0, 3.5, [2.0, 1.5, 1.0], 31.0, 33.0, 35.0, 48.0, 32.0, 60.0, None),
    ("M33", 33.0, 3.5, [2.0, 1.5], 34.0, 36.0, 38.0, 54.0, 34.5, 66.0, None),
    ("M36", 36.0, 4.0, [3.0, 2.0, 1.5], 37.0, 39.0, 42.0, 57.0, 38.0, 72.0, None),
    ("M39", 39.0, 4.0, [3.0, 2.0, 1.5], 40.0, 42.0, 45.0, 63.0, 41.0, 78.0, None),
    ("M42", 42.0, 4.5, [3.0, 2.0, 1.5], 43.0, 45.0, 48.0, 66.0, 44.0, 84.0, None),
    ("M45", 45.0, 4.5, [3.0, 2.0, 1.5], 46.0, 48.0, 52.0, 72.0, 47.0, 90.0, None),
    ("M48", 48.0, 5.0, [3.0, 2.0, 1.5], 50.0, 52.0, 56.0, 76.0, 50.0, 96.0, None),
    ("M52", 52.0, 5.0, [4.0, 3.0, 2.0], 54.0, 56.0, 62.0, 82.0, 54.0, 104.0, None),
    ("M56", 56.0, 5.5, [4.0, 3.0, 2.0], 58.0, 62.0, 66.0, 87.0, 58.0, 112.0, None),
    ("M60", 60.0, 5.5, [4.0, 3.0, 2.0], 62.0, 66.0, 70.0, 93.0, 62.0, 120.0, None),
    ("M64", 64.0, 6.0, [4.0, 3.0, 2.0], 66.0, 70.0, 74.0, 98.0, 66.0, 128.0, None),
]


_TAP = {'M1.6': 1.25, 'M2': 1.6, 'M2.5': 2.05, 'M3': 2.5, 'M4': 3.3, 'M5': 4.2, 'M6': 5.0, 'M8': 6.8, 'M10': 8.5, 'M12': 10.2, 'M14': 12.0, 'M16': 14.0, 'M18': 15.5, 'M20': 17.5, 'M22': 19.5, 'M24': 21.0, 'M27': 24.0, 'M30': 26.5, 'M33': 29.5, 'M36': 32.0, 'M39': 35.0, 'M42': 37.5, 'M45': 40.5, 'M48': 43.0, 'M52': 47.0, 'M56': 50.5, 'M60': 54.5, 'M64': 58.0}


def _row(name, D, P, fine, c_fine, c_med, c_coarse, cbD, cbH, csD, insert):
    return {
        "size": name, "D": D, "P": P, "fine": list(fine),
        "D1": round(D - D1_FACTOR * P, 4), "d3": round(D - D3_FACTOR * P, 4), "tap": _TAP.get(name, round(D - P, 2)),
        "fine_c": c_fine, "medium_c": c_med, "coarse_c": c_coarse,
        "cbD": cbD, "cbH": cbH, "csD": csD, "insert": insert,
    }


ISO_METRIC: dict = {r[0]: _row(*r) for r in _ROWS}
SIZES = [r[0] for r in _ROWS]

# hole fits: name -> table key (ISO 273: close = fine series, clearance = medium, loose = coarse)
FITS = {"clearance": "medium_c", "close": "fine_c", "loose": "coarse_c", "tap": "tap", "insert": "insert"}
FIT_LABELS = [("clearance", "Clearance (normal)"), ("close", "Close fit"), ("loose", "Loose fit"),
              ("tap", "Tap drill"), ("insert", "Heat-set insert")]


def normalize_size(size):
    """'m8' / 'M8x1.25' / 8 -> 'M8' (None when it is not a table size)."""
    if size is None:
        return None
    s = str(size).strip().upper().replace(" ", "")
    if not s:
        return None
    if not s.startswith("M"):
        s = "M" + s
    s = s.split("X")[0]
    try:
        v = float(s[1:])
    except ValueError:
        return None
    for k, r in ISO_METRIC.items():
        if abs(r["D"] - v) < 1e-6:
            return k
    return None


def designation_pitch(size):
    """Pitch encoded in a designation 'M8x1' (None when absent)."""
    s = str(size or "").strip().lower().replace(" ", "")
    if "x" in s:
        try:
            return float(s.split("x", 1)[1])
        except ValueError:
            return None
    return None


def hole_diameter(size, fit):
    """Drill diameter of a standard hole, or raise ValueError with a user-readable reason."""
    key = normalize_size(size)
    if key is None:
        raise ValueError(f"Unknown hole size '{size}' (use {SIZES[0]} … {SIZES[-1]})")
    fit = fit or "clearance"
    if fit not in FITS:
        raise ValueError(f"Unknown fit '{fit}' (use {' | '.join(FITS)})")
    d = ISO_METRIC[key][FITS[fit]]
    if d is None:
        raise ValueError(f"No typical heat-set insert hole for {key} – set a custom diameter")
    return float(d)


def tap_drill(size, pitch=None):
    """Tap drill of an ISO thread: the stock drill for the coarse pitch, D - P (rounded to 0.05) for a fine one."""
    r = ISO_METRIC[normalize_size(size)]
    if pitch is None or abs(pitch - r["P"]) < 1e-9:
        return float(r["tap"])
    return round((r["D"] - pitch) * 20) / 20


def detect_size(diameter, internal):
    """Nearest ISO size for a cylindrical face of the given diameter.

    external: the face is the major diameter (nearest D within 15 %), else an undersized shaft at the minor
    diameter (nearest d3 / D1 within 0.15 P). internal: the hole is a tap drill or the minor diameter
    (nearest tap / D1 within 0.25 P). Returns the size name or None.
    """
    d = float(diameter)
    best, best_err = None, None
    if internal:
        for k, r in ISO_METRIC.items():
            err = min(abs(d - r["tap"]), abs(d - r["D1"]))
            if err <= 0.25 * r["P"] + 1e-9 and (best_err is None or err < best_err):
                best, best_err = k, err
        return best
    for k, r in ISO_METRIC.items():
        err = abs(d - r["D"])
        if err <= 0.15 * r["D"] and (best_err is None or err < best_err):
            best, best_err = k, err
    if best is not None and best_err <= 0.25 * ISO_METRIC[best]["P"]:
        return best
    # undersized shaft modelled at the minor diameter (old CompuCAD convention)
    for k, r in ISO_METRIC.items():
        err = min(abs(d - r["d3"]), abs(d - r["D1"]))
        if err <= 0.15 * r["P"] and err < (best_err if best_err is not None else 1e9):
            return k
    return best


def table():
    """JSON-able table for the UI."""
    return {"sizes": [ISO_METRIC[k] for k in SIZES], "fits": [list(x) for x in FIT_LABELS]}
