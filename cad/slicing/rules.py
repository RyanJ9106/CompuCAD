"""Automatic print settings: what to change on the chosen preset, with a reason for each change.

`compute(project, state, base, goal)` is called with the rebuilt model (under the geometry lock) and returns a list of

    {"key": slicer key (keys.KEYS, or any scalar / number array key of the preset),
     "value": number | bool | text (validated by keys.validate; "x0.8" = factor on an array key),
     "reason": one short sentence for the user,
     "scope": "plate" (default) | body id}          # a body id needs a key whose level is "part" or "object"
    {"note": text}                                  # nothing to change, but the user should know (goes to the payload's notes)

`base` is a `presets.Base`: `base.value(key)` / `base.scalar(key)` = the preset's value, `base.machine / process / filament /
plateType` = the chosen names, `base.sources[...]` = why ("project" = picked in this project), `base.processes()` /
`base.filaments("PETG")` = what else fits the printer, `base.parts["filament"]` = all settings of one preset.

To start from another preset return `{"key": "process" | "filament" | "plateType", "value": name, "reason": ...}` with
scope "plate". It is used unless the project names one itself; `compute` is then called once more with the new base (return
the same switch again, or none: it stays). A change equal to the base value is dropped, an invalid one becomes a note.
The user's own values are laid over these afterwards, so a rule never needs to look at them.

How the rules work
- The preset is the starting point and is trusted: a rule only speaks up when the part gives a reason. The goal moves walls,
  infill, shells and layer height; supports, brim and print-in-place safety are the same for every goal.
- The process preset is never switched: another preset would throw away everything the user tuned in their own one. A
  different layer height is set inside it (within the printer's limits, shells kept equally thick).
- Every part gets its own wishes (`_part`); a wish all parts share goes on the plate, the others on the part (`_merge`).
- The numbers are in T. The measurements are in facts.py.
"""
from __future__ import annotations

import math
import re
import sys

from . import SliceError

SWITCH = ("process", "filament", "plateType")

# Every threshold of the rules (mm, mm2, cm3, percent). Layer heights are fractions of the nozzle (0.4 mm nozzle in brackets).
T = {
    # goals: walls / infill are floors (strong) or ceilings (fast, least) on the preset's own values
    "strong_walls": 5, "strong_infill": 40,
    "strong_solid": 10.0,           # cm3: a strong part up to this volume is simply printed solid (a few grams)
    "fast_walls": 3, "fast_infill": 15,
    "least_walls": 2, "least_infill": 10,
    "least_top": 1.0, "least_bottom": 0.6,      # shell thickness, mm (= 5 / 3 layers of 0.2)
    "big_core": 250.0, "big_infill": 15,        # balanced: a core of this many cm3 does not need more infill than this
    "insert_walls": 4,              # walls around heat-set inserts and printed threads, for every goal
    # layer height
    "fast_layer": 0.7,              # x nozzle (0.28)
    "fast_height": 8.0,             # a lower part gains nothing from coarse layers
    "fast_volume": 5.0,             # cm3: smaller parts are all detail
    "fast_thickness": 4.5,          # with "combine infill layers" on, coarse layers only help parts thinner than this on average
    "fine_layer": 0.4,              # x nozzle (0.16) for gently sloping tops
    "slope_area": 150.0, "slope_share": 0.10,   # sloping area that shows steps: at least this and this share of the outline
    "relief_length": 20.0,          # total length of low steps (engraving, text) that must keep two layers
    "thread_layers": 5,             # layers per turn of a printed thread
    "inplace_layer": 0.5,           # x nozzle (0.2): coarsest layer of a print-in-place joint
    # supports
    "support_area": 5.0,            # one overhanging spot from this size on needs support
    "support_span": 1.5,            # ... when it is wider than this
    "lying_hole": 12.0,             # the roof of a lying hole up to this diameter prints without
    "ceiling_area": 600.0, "ceiling_span": 20.0,    # big flat ceiling: straight supports instead of a tree
    # brim
    "brim_contact": 50.0, "brim_height": 15.0,      # a first layer smaller than this under a part taller than this
    "brim_ratio": 6.0,              # height / sqrt(contact)
    "brim_slender": 6.0,            # height / narrow side of the first layer (same height limit)
    "warp_size": 60.0,              # ABS / ASA / PC / nylon parts longer than this
    "brim_width": 5.0, "brim_width_warp": 8.0,
    # print in place
    "gap_ok": 0.2, "gap_tight": 0.25,           # below: note; below: slower outer walls
    "tight_speed": 100, "foot": 0.15,
    # thin walls and looks
    "thin_area": 2.0,               # mm2 of a wall thinner than two lines that counts
    "round_size": 8.0,              # diameter from which a round part shows its seam
    "iron_top": 2500.0,             # flat top from which ironing is suggested
}
WARPING = ("ABS", "ASA", "PC", "PA")
FILAMENT_OF = {"PLA": "PLA", "PETG": "PETG", "ABS": "ABS", "ASA": "ASA", "PC": "PC", "TPU": "TPU", "NYLON": "PA", "PA": "PA"}
FLAT_PATTERNS = ("line", "zig-zag", "zigzag", "crosszag", "lockedzag", "alignedrectilinear", "lightning", "concentric", "hilbertcurve",
                 "archimedeanchords", "octagramspiral")      # strong in one plane only / not at all
SLOW_PATTERNS = ("gyroid", "honeycomb", "3dhoneycomb", "crosshatch", "hilbertcurve", "archimedeanchords", "octagramspiral")
OBJECT_KEYS = ("layer_height", "enable_support", "support_type", "support_style", "brim_type", "brim_width", "seam_position",
               "elefant_foot_compensation", "wall_generator")     # one value for all parts of a print-in-place group


def compute(project: dict, state, base, goal: str) -> list[dict]:
    from . import facts
    fx = facts.of(project, state)
    if not fx["parts"]:
        return []
    out, mat = _filament(project, base)
    ctx = _Ctx(base, goal, mat)
    checks = _strength(project, state, mat, ctx, out)
    wishes = {p["id"]: _part(ctx, p, checks.get(p["id"]) or checks.get(p["body"])) for p in fx["parts"]}
    plate = _in_place(ctx, fx, wishes, out)
    out += _merge(ctx, fx["parts"], wishes)
    out += plate
    _tips(ctx, fx, out)
    return out


# ------------------------------------------------------------------ helpers

class _Ctx:
    """The preset's values as numbers, and the goal."""

    def __init__(self, base, goal, material):
        self.base, self.goal, self.material = base, goal, material
        self.nozzle = self.num("nozzle_diameter") or 0.4
        self.layer = self.num("layer_height") or 0.2
        self.lo = self.num("min_layer_height") or 0.2 * self.nozzle
        self.hi = self.num("max_layer_height") or 0.7 * self.nozzle
        self.walls = int(self.num("wall_loops") or 0)
        self.infill = self.num("sparse_infill_density") or 0.0
        self.pattern = str(base.scalar("sparse_infill_pattern"))
        self.line = self.num("inner_wall_line_width") or 1.1 * self.nozzle
        self.combine = str(base.scalar("infill_combination")) in ("1", "true")

    def num(self, key):
        try:
            return float(str(self.base.scalar(key)).strip().rstrip("%"))
        except ValueError:
            return None

    def clamp(self, lh):
        """A layer height the printer takes, in steps of 0.04 below / 0.01 of its limits."""
        return round(min(self.hi, max(self.lo, lh)), 3)


def _n(x, d=1):
    """Short number text."""
    return f"{x:.{d}f}".rstrip("0").rstrip(".") if d else f"{x:.0f}"


def _area(a):
    return f"{a / 100:.0f} cm²" if a >= 1000 else f"{a:.0f} mm²"


class _Wish(dict):
    """{key: (value, reason, about this part: bool)} of one part."""

    def set(self, key, value, reason, own=True):
        self[key] = (value, reason, own)

    def value(self, key, default):
        return self[key][0] if key in self else default


# ------------------------------------------------------------------ one part

def _part(c: _Ctx, p: dict, check: dict | None) -> _Wish:
    w = _Wish()
    _strength_settings(c, p, w, check)
    _layer(c, p, w)
    _shells(c, w)
    _quality(c, p, w)
    if not p["group"]:          # print-in-place groups: see _in_place
        _supports(c, p, w)
        _brim(c, p, w)
    return w


def _strength_settings(c, p, w, check):
    """Walls, infill, pattern: the goal, then what must not be undercut (inserts, threads, a passed strength check)."""
    walls, infill, pattern = c.walls, c.infill, c.pattern
    why_w = why_i = why_p = ""
    own_w = own_i = own_p = False
    if c.goal == "strong":
        if walls < T["strong_walls"]:
            walls, why_w = T["strong_walls"], "Strong: the walls carry most of the load"
        vol = p["volume"] / 1000
        if infill < 100 and vol <= T["strong_solid"]:
            infill, why_i, own_i = 100, f"Strong: a small part ({_n(vol)} cm³), so solid inside costs little", True
        elif infill < T["strong_infill"]:
            infill, why_i = T["strong_infill"], f"Strong: denser inside than the preset's {_n(c.infill)} %"
        if pattern in FLAT_PATTERNS and infill < 100:
            pattern, why_p = "gyroid", "Strong: equally strong in every direction"
    elif c.goal == "fast":
        if walls > T["fast_walls"]:
            walls, why_w = T["fast_walls"], f"Fast: {T['fast_walls']} walls are enough for normal use"
        if infill > T["fast_infill"]:
            infill, why_i = T["fast_infill"], "Fast: less infill to print"
        if pattern in SLOW_PATTERNS:
            pattern, why_p = "cubic", f"Fast: straight infill lines print quicker than {c.pattern}"
    elif c.goal == "least":
        if walls > T["least_walls"]:
            walls, why_w = T["least_walls"], f"Least filament: {T['least_walls']} walls"
        if infill > T["least_infill"]:
            infill, why_i = T["least_infill"], f"Least filament: {T['least_infill']} % only carries the top layers"
        if pattern not in ("adaptivecubic", "lightning", "supportcubic"):
            pattern, why_p = "adaptivecubic", "Least filament: open in the middle, denser near the walls"
    else:
        core = _core(p, walls * c.line)
        if core >= T["big_core"] and infill > T["big_infill"]:
            infill, why_i, own_i = T["big_infill"], f"Big part ({core:.0f} cm³ inside the walls): {T['big_infill']} % is stiff enough at this size", True

    def floor_walls(n, reason):
        nonlocal walls, why_w, own_w
        if walls < n:
            walls, why_w, own_w = n, reason, True
    if p["insert"]:
        floor_walls(T["insert_walls"], "Heat-set inserts need solid plastic around their holes")
    if p["thread"]:
        floor_walls(T["insert_walls"], "The printed thread needs solid plastic behind it")
    if check:       # never weaker than what the strength check passed with
        tail = f"the strength check '{check['name']}' passed with {check['walls']} walls and {_n(check['infill'])} % infill (safety {_n(check['sf'])})"
        floor_walls(check["walls"], "Not fewer: " + tail)
        if infill < check["infill"]:
            infill, why_i, own_i = check["infill"], "Not less: " + tail, True
        if why_p and c.goal in ("fast", "least") and _weaker(pattern, check["pattern"]) and check["pattern"] in _patterns():
            pattern, why_p, own_p = check["pattern"], "As in the strength check that passed", True
    if infill >= 100:
        if pattern not in SOLID_PATTERNS:
            pattern, why_p, own_p = "zig-zag", "Solid parts are filled with straight lines", True
    if walls != c.walls:
        w.set("wall_loops", walls, why_w, own_w)
    if abs(infill - c.infill) > 1e-6:
        w.set("sparse_infill_density", infill, why_i, own_i)
    if pattern != c.pattern:
        w.set("sparse_infill_pattern", pattern, why_p, own_p)


SOLID_PATTERNS = ("zig-zag", "alignedrectilinear", "concentric", "hilbertcurve", "archimedeanchords", "octagramspiral")


def _patterns():
    from .keys import _E
    return [v for v, _l in _E["sparse_infill_pattern"]]


def _weaker(pattern, than):
    from ..sim.materials import INFILL_EXPONENT as E
    return pattern == "adaptivecubic" or E.get(pattern, 1.3) > E.get(str(than), 1.3)


def _core(p, wall):
    """Rough volume inside the walls, cm3."""
    return max(0.0, p["volume"] - p["area"] * wall) / 1000.0


def _layer(c, p, w):
    """Finer where the part needs it; coarser for Fast where nothing is lost."""
    need = []
    if p["thread"]:
        lh = p["thread"] / T["thread_layers"]
        need.append((lh, f"Printed thread with {_n(p['thread'], 2)} mm pitch: {T['thread_layers']} layers per turn"))
    for h, length in _relief(p):
        if h < 2 * c.layer - 0.02 and h / 2 >= c.lo - 1e-9:
            need.append((h / 2, f"Shallow detail {_n(h, 2)} mm high (engraving or small steps): two layers instead of one"))
            break
    fine = T["fine_layer"] * c.nozzle
    foot = p["size"][0] * p["size"][1]
    sloped = p["shallow"] >= max(T["slope_area"], T["slope_share"] * foot)
    if sloped and c.goal != "fast":
        need.append((fine, f"{_area(p['shallow'])} of gently sloping top: finer layers make the steps less visible"))
    if p["group"]:
        need.append((T["inplace_layer"] * c.nozzle, "Prints in place: thin layers keep the gap of the joint open"))
    need = [(_step(c, lh), why) for lh, why in need]
    need = [x for x in need if x[0] < c.layer - 0.005]
    if need:
        lh, why = min(need, key=lambda x: x[0])
        w.set("layer_height", lh, why)
        return
    if c.goal != "fast" or p["group"] or p["thread"] or sloped or _relief(p):
        return
    lh = c.clamp(T["fast_layer"] * c.nozzle)
    if lh > c.layer + 0.005 and p["height"] >= T["fast_height"] and p["volume"] >= 1000 * T["fast_volume"] \
            and not (c.combine and p["thickness"] > T["fast_thickness"]):
        w.set("layer_height", lh, f"Fast: {math.ceil(p['height'] / lh)} layers instead of {math.ceil(p['height'] / c.layer)}", True)


def _step(c, lh):
    """Down to a usual layer height (multiples of a tenth of the nozzle: 0.08, 0.12, 0.16 ...)."""
    s = 0.1 * c.nozzle
    return c.clamp(math.floor(lh / s + 1e-6) * s)


def _relief(p):
    """Low steps [(height, length)] long enough to matter, lowest first."""
    return [(h, n) for h, n in p["relief"] if n >= T["relief_length"] and h < 0.6]


def _thin(c, p):
    """Walls thinner than two lines (real ones: not the sharp edge of a slope)."""
    return [t for t in p["thin"] if t["t"] >= 0.5 * c.nozzle and t["area"] >= T["thin_area"]]


def _shells(c, w):
    """Top / bottom layers: the preset's thickness is kept when the layer height changes; Least filament thins them."""
    lh = w.value("layer_height", c.layer)
    for key, limit, side in (("top_shell_layers", T["least_top"], "top"), ("bottom_shell_layers", T["least_bottom"], "bottom")):
        n = int(c.num(key) or 0)
        if n <= 0:
            continue
        thick, why, own = n * c.layer, f"The same {_n(n * c.layer, 2)} mm {side} with {_n(lh, 2)} mm layers", True
        if c.goal == "least" and thick > limit + 1e-6:
            thick, why, own = limit, f"Least filament: {_n(limit)} mm {side} is still closed", False
        new = max(2, math.ceil(thick / lh - 0.05))
        if new != n and (abs(lh - c.layer) > 1e-6 or c.goal == "least"):
            w.set(key, new, why, own)


def _quality(c, p, w):
    thin = _thin(c, p)
    if thin and str(c.base.scalar("wall_generator")) == "classic":
        t = min(x["t"] for x in thin)
        w.set("wall_generator", "arachne", f"Walls down to {_n(t, 2)} mm: line width adapts instead of leaving gaps")
    seam = str(c.base.scalar("seam_position"))
    if not p["group"] and p["round"] >= T["round_size"] and seam in ("aligned", "nearest"):
        w.set("seam_position", "back", f"Round outside (Ø{_n(p['round'])} mm) with no corner to hide the seam: one line at the back")


def needs_support(r):
    """An overhanging spot of the check that does not print by itself."""
    return r["kind"] == "overhang" and r["a"] >= T["support_area"] and r["span"] >= T["support_span"] \
        and not (r.get("hole") and r["hole"] <= T["lying_hole"])


def _need(p):
    """The spots that need slicer supports: all of them, or what break-away fins leave over."""
    from .. import fins
    return fins.unheld(p.get("fins"), p["regions"])


def _supports(c, p, w):
    """On when the check finds a real overhang; an enabled preset stays on (nothing is printed where nothing is needed)."""
    need = _need(p)
    f = p.get("fins")
    fam = str(c.base.scalar("support_type")).split("(")[0]
    if f and f["fins"] and not need:
        # painted only: nothing is printed, and the slicer (which can't know what the fins are) does not ask for supports
        why = f"{f['fins']} break-away fin{'s hold' if f['fins'] != 1 else ' holds'} the overhangs instead of supports"
        if str(c.base.scalar("enable_support")) not in ("1", "true"):
            w.set("enable_support", True, why + ": on, but only for places you paint in the slicer")
        w.set("support_type", f"{fam}(manual)", why + ": supports only where you paint them in the slicer")
        return
    if not need:
        return
    big = max(need, key=lambda r: r["a"])
    on = str(c.base.scalar("enable_support")) in ("1", "true")
    kind = str(c.base.scalar("support_type"))
    if not on:
        w.set("enable_support", True, f"{_area(sum(r['a'] for r in need))} of overhang would print in the air (largest spot {_area(big['a'])}, "
              f"{_n(big['z'])} mm above the bed)")
    ceiling = big["flat"] > 0.9 * big["a"] and big["a"] >= T["ceiling_area"] and big["span"] >= T["ceiling_span"]
    want, why = kind, ""
    if ceiling:
        want, why = "normal(auto)", f"Flat ceiling of {_area(big['a'])}, {_n(big['span'], 0)} mm across: straight supports hold it more evenly than a tree"
    elif not on and not kind.startswith("tree"):
        want, why = "tree(auto)", "Single spots: a tree touches the part less and comes off easier"
    elif kind.endswith("(manual)"):
        want, why = kind.replace("(manual)", "(auto)"), "The preset only supports painted areas, and nothing is painted"
    if f and f["fins"]:         # the file marks the places the fins leave over (support enforcers): nothing is built at the fins
        want = want.replace("(auto)", "(manual)")
        why = f"{f['fins']} break-away fins hold most of it; only the {_area(sum(r['a'] for r in need))} they can't reach gets supports" + (f". {why}" if ceiling else "")
    if want != kind:
        w.set("support_type", want, why)
        style = str(c.base.scalar("support_style"))
        if style != "default" and style.startswith("tree") != want.startswith("tree"):
            w.set("support_style", "default", "The preset's style belongs to the other support type")


def _brim(c, p, w):
    h, contact = p["height"], p["contact"]
    side = p["base_width"]
    width, why = T["brim_width"], ""
    warp = c.material in WARPING and max(p["size"][:2]) >= T["warp_size"]
    if warp:
        width, why = T["brim_width_warp"], f"{c.material} pulls its corners up, and the part is {max(p['size'][:2]):.0f} mm long"
    elif contact < 1:
        return          # nothing for a brim to hold on to: see the note in _tips
    elif contact < T["brim_contact"] and h >= T["brim_height"]:
        why = f"Only {_n(contact, 0)} mm² touches the bed under a {_n(h, 0)} mm tall part"
    elif h >= T["brim_height"] and h / math.sqrt(max(contact, 1e-6)) >= T["brim_ratio"]:
        why = f"Tall for its base: {_n(h, 0)} mm on {_n(contact, 0)} mm²"
    elif h >= T["brim_height"] and side > 0 and h / side >= T["brim_slender"]:
        why = f"Tall and narrow: {_n(h, 0)} mm on a {_n(side)} mm wide base"
    if not why:
        return
    if str(c.base.scalar("brim_type")) not in ("outer_only", "outer_and_inner"):
        w.set("brim_type", "outer_only", why)
    if (c.num("brim_width") or 0) < width:
        w.set("brim_width", width, why)


# ------------------------------------------------------------------ print in place

def _in_place(c, fx, wishes, out):
    """Hinges and other joints printed assembled: nothing may fill their gap. Object settings are shared by the whole
    group (it is one object in the slicer). Returns the plate-wide changes."""
    plate, groups = [], {}
    for p in fx["parts"]:
        if p["group"]:
            groups.setdefault(p["group"], []).append(p)
    for gid, parts in groups.items():
        gap = fx["gaps"].get(gid)
        g = f"{_n(gap, 2)} mm gap" if gap else "gap"
        own = _Wish()
        if str(c.base.scalar("enable_support")) in ("1", "true"):
            own.set("enable_support", False, f"Prints in place: supports inside the {g} would weld the joint", False)
        if str(c.base.scalar("brim_type")) != "no_brim":
            own.set("brim_type", "no_brim", f"Prints in place: a brim would bridge the {g} between the parts", False)
        if (c.num("elefant_foot_compensation") or 0) < T["foot"] - 1e-9:
            own.set("elefant_foot_compensation", T["foot"], f"Prints in place: the squeezed first layer must not close the {g}", False)
        if str(c.base.scalar("seam_position")) == "random":
            own.set("seam_position", "aligned", "Prints in place: scattered seam blobs would rub in the joint", False)
        for key in OBJECT_KEYS:         # one value for all parts of the object: the strictest wish
            got = [wishes[p["id"]][key] for p in parts if key in wishes[p["id"]]]
            if key not in own and got:
                own[key] = min(got, key=lambda x: x[0]) if key == "layer_height" else got[0]
        for p in parts:
            wishes[p["id"]].update(own)
        names = " + ".join(p["name"] for p in parts)
        if gap is not None and gap < T["gap_ok"]:
            out.append({"note": f"{names}: only {_n(gap, 2)} mm between the parts that print in place; they may fuse. 0.2 to 0.4 mm prints free"})
        if gap is not None and gap < T["gap_tight"]:
            speed = c.num("outer_wall_speed")
            if speed and speed > T["tight_speed"]:
                plate.append({"key": "outer_wall_speed", "value": T["tight_speed"], "scope": "plate",
                              "reason": f"{names}: slower outer walls keep the {g} clean"})
        need = sum(r["a"] for p in parts for r in _need(p))
        if need:
            out.append({"note": f"{names}: {_area(need)} of overhang gets no support, because supports could weld the joint that prints in place"})
    return plate


# ------------------------------------------------------------------ per-part wishes -> plate and part changes

def _merge(c, parts, wishes):
    """The same wish for every part goes on the plate; else each part that differs from the preset gets its own value.
    Instances share their original's values when they agree."""
    out = []
    keys = sorted({k for w in wishes.values() for k in w}, key=_order)
    many = len(parts) > 1
    for key in keys:
        got = [(p, wishes[p["id"]].get(key)) for p in parts]
        vals = {str(x[0]) if x else None for _p, x in got}
        if len(vals) == 1:
            own = [(p, x) for p, x in got if x[2]]
            p, x = (own or got)[0]
            why = x[1]
            if own and many:        # say which part it is about
                more = len(own) - 1
                why = f"{p['name']}: {why}" + (f" (and {more} more part{'s' if more > 1 else ''})" if more else "")
            out.append({"key": key, "value": x[0], "reason": why, "scope": "plate"})
            continue
        by = {}
        for p, x in got:
            by.setdefault(p["body"], []).append((p, x))
        for bid, rows in by.items():
            same = len({str(x[0]) if x else None for _p, x in rows}) == 1
            for p, x in rows[:1] if same else rows:
                if x:
                    out.append({"key": key, "value": x[0], "reason": x[1], "scope": bid if same else p["id"]})
    return out


def _order(key):
    from .keys import KEYS
    ks = list(KEYS)
    return ks.index(key) if key in KEYS else len(ks)


# ------------------------------------------------------------------ filament and plate type

def _fits(ftype, want):
    """A filament type counts as the material ("PLA-CF" is a PLA, "PA6-CF" a nylon; "PCTG" is no PC)."""
    f = str(ftype).upper()
    return f == want or f.startswith(want + "-") or (want == "PA" and re.match(r"^PA(HT|\d*)(-|$)", f) is not None)


def _filament(project, base):
    """([changes, notes], filament type that will print)."""
    from . import presets as P
    out = []
    mats = {str(project.get("material") or "PLA")}
    for cp in (project.get("components") or {}).values():
        if isinstance(cp, dict) and cp.get("material"):
            mats.add(str(cp["material"]))
    name = str(project.get("material") or "PLA")
    want = FILAMENT_OF.get(name.upper())
    now = str(base.scalar("filament_type") or "")
    flat, chosen = base.parts["filament"], base.filament
    if want is None:
        out.append({"note": f"There is no filament for the material {name}: '{base.filament}' stays"})
    elif not _fits(now, want):
        if base.sources.get("filament") == "project":
            out.append({"note": f"The part's material is {name}, the chosen filament is {now}"})
        else:
            pick = _pick(base, want)
            if pick:
                out.append({"key": "filament", "value": pick, "reason": f"The part's material is {name} (the preset filament was {now})"})
                chosen, flat = pick, base.store.flat("filament", pick)
                now = want
            else:
                out.append({"note": f"No {name} filament preset fits this printer: '{base.filament}' stays"})
    if len(mats) > 1:
        out.append({"note": f"The parts have different materials ({', '.join(sorted(mats))}); one filament prints them all: {chosen}"})
    # the plate must have a bed temperature for the filament
    try:
        plates = P.plate_types(base.store, base.machine, flat)
    except SliceError:
        plates = []
    bad = next((x for x in plates if x["value"] == base.plateType and not x["filamentOk"]), None)
    good = sorted((x for x in plates if x["filamentOk"]), key=lambda x: not x["default"])
    if bad and good and base.sources.get("plateType") != "project":
        out.append({"key": "plateType", "value": good[0]["value"],
                    "reason": f"{now or 'This filament'} does not print on the {bad['label']}: put the {good[0]['label']} on"})
    mat = next((m for m in ("PLA", "PETG", "ABS", "ASA", "PC", "TPU", "PA") if _fits(now, m)), now.upper())
    return out, mat


def _pick(base, want):
    """The user's own preset of that type, else the generic one, else the first plain one."""
    rows = base.filaments(want)
    own = [n for n, user in rows if user]
    sysn = [n for n, user in rows if not user and "support" not in n.lower()]
    generic = sorted((n for n in sysn if n.lower().startswith("generic " + want.lower())), key=len)
    return next(iter(own + generic + sysn), None)


# ------------------------------------------------------------------ strength check

def _strength(project, state, mat, c, out):
    """{body id: {"name", "walls", "infill", "pattern", "sf"}} of the load cases that already have a result for exactly this
    model, load case and material, and passed. Nothing is ever calculated here."""
    worker = sys.modules.get("cad.sim.worker")
    sims = [s for s in project.get("simulations") or [] if isinstance(s, dict)]
    if worker is None or not sims or not worker._CACHE:
        return {}
    from .. import printing
    from ..sim import SimError, loads
    found, values = {}, printing.param_values(project)
    for s in sims:
        try:
            job = loads.prepare(project, s, state, values)
        except (SimError, ValueError, KeyError, TypeError):
            continue
        hit = worker._CACHE.get(job["key"])
        if not hit:
            continue
        sm = hit["summary"]
        pr, name = sm.get("print") or {}, str(s.get("name") or s.get("id"))
        if FILAMENT_OF.get(str((sm.get("material") or {}).get("name")).upper()) != mat:
            continue
        if sm.get("verdict") != "ok":
            out.append({"note": f"The strength check '{name}' did not pass: these settings do not make up for that"})
            continue
        sf = (sm.get("minSafety") or {}).get("value") or 0
        infill, walls = float(pr.get("infill") or 100), math.ceil(float(pr.get("walls") or 2))
        if infill >= 100:
            if c.infill < 100:
                out.append({"note": f"The strength check '{name}' assumed a solid part; run it with the print's infill to be sure"})
            continue
        for bid in hit.get("bodies") or job.get("bodies") or []:
            old = found.get(bid)
            new = {"name": name, "walls": walls, "infill": infill, "pattern": pr.get("pattern") or "gyroid", "sf": sf}
            if old is None or (new["infill"], new["walls"]) > (old["infill"], old["walls"]):     # several cases: the most demanding print
                found[bid] = dict(new, walls=max(walls, old["walls"]) if old else walls)
    return found


# ------------------------------------------------------------------ suggestions

def _tips(c, fx, out):
    """Advice without a setting: a part that lies badly, and ironing (it costs time, so it is only suggested)."""
    for p in fx["parts"]:
        if p["contact"] < 1 and not p["group"]:
            out.append({"note": f"{p['name']} has no flat face on the bed: better turn it first (Auto orient or Lay flat)"})
    if c.goal in ("fast", "least") or str(c.base.scalar("ironing_type")) != "no ironing":
        return
    p = max(fx["parts"], key=lambda x: x["top"])
    if p["top"] < T["iron_top"]:
        return
    rate = (c.num("ironing_spacing") or 0.15) * (c.num("ironing_speed") or 30)
    out.append({"note": f"Tip: {p['name']} has a flat top of {_area(p['top'])}; Ironing would make it smoother, for about {p['top'] / rate / 60:.0f} min more (off)"})
