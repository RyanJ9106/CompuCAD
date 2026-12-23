"""The slicer settings we show and change: one table, plus validation of values (user overrides and rules).

`level`: finest scope the slicer accepts: "part" (walls, infill, shells: also inside a multi-part object), "object"
(supports, brim, layer height, seam) or "plate" (whole print: first layer height, print order, temperatures).
`owner`: which preset the key lives in ("process" | "filament"). Values are always the slicer's own strings.
"""
from __future__ import annotations

import re

from . import SliceError

_E = {
    "wall_generator": [["classic", "Classic"], ["arachne", "Arachne"]],
    "sparse_infill_pattern": [[k, k[0].upper() + k[1:]] for k in (
        "gyroid", "grid", "line", "cubic", "triangles", "tri-hexagon", "honeycomb", "adaptivecubic", "alignedrectilinear", "3dhoneycomb",
        "hilbertcurve", "archimedeanchords", "octagramspiral", "supportcubic", "lightning", "crosshatch", "concentric", "zig-zag",
        "zigzag", "crosszag", "lockedzag")],
    "surface": [["monotonic", "Monotonic"], ["monotonicline", "Monotonic line"], ["zig-zag", "Rectilinear"],
                ["alignedrectilinear", "Aligned rectilinear"], ["concentric", "Concentric"], ["hilbertcurve", "Hilbert curve"],
                ["archimedeanchords", "Archimedean chords"], ["octagramspiral", "Octagram spiral"]],
    "support_type": [["tree(auto)", "Tree (auto)"], ["normal(auto)", "Normal (auto)"], ["tree(manual)", "Tree (painted only)"],
                     ["normal(manual)", "Normal (painted only)"]],
    "support_style": [["default", "Default"], ["grid", "Grid"], ["snug", "Snug"], ["tree_slim", "Tree slim"], ["tree_strong", "Tree strong"],
                      ["tree_hybrid", "Tree hybrid"], ["tree_organic", "Tree organic"]],
    "brim_type": [["auto_brim", "Auto"], ["outer_only", "Outer"], ["inner_only", "Inner"], ["outer_and_inner", "Outer and inner"],
                  ["brim_ears", "Ears (painted)"], ["no_brim", "None"]],
    "ironing_type": [["no ironing", "None"], ["top", "All top surfaces"], ["topmost", "Topmost surface"], ["solid", "All solid layers"]],
    "seam_position": [["aligned", "Aligned"], ["back", "Back"], ["nearest", "Nearest"], ["random", "Random"]],
    "seam_slope_type": [["none", "None"], ["external", "Outer walls"], ["all", "Outer and hole walls"]],
    "wall_sequence": [["inner wall/outer wall", "Inner / outer"], ["outer wall/inner wall", "Outer / inner"],
                      ["inner-outer-inner wall", "Inner / outer / inner"]],
    "print_sequence": [["by layer", "By layer"], ["by object", "One part after the other"]],
}


def _k(label, group, type_, default, level="part", unit="", lo=None, hi=None, choices=None, main=False, owner="process"):
    d = {"label": label, "group": group, "type": type_, "default": default, "level": level, "unit": unit, "min": lo, "max": hi,
         "main": main, "owner": owner}
    if choices:
        d["choices"] = _E[choices]
    return d


# default = the slicer's own value when no preset in the chain names the key
KEYS = {
    "layer_height": _k("Layer height", "Quality", "float", "0.2", "object", "mm", 0.04, 1.0, main=True),
    "initial_layer_print_height": _k("First layer height", "Quality", "float", "0.2", "plate", "mm", 0.04, 1.0),
    "seam_position": _k("Seam", "Quality", "enum", "aligned", "object", choices="seam_position", main=True),
    "seam_slope_type": _k("Scarf seam", "Quality", "enum", "none", choices="seam_slope_type"),
    "wall_generator": _k("Wall generator", "Quality", "enum", "classic", "object", choices="wall_generator", main=True),
    "wall_sequence": _k("Wall order", "Quality", "enum", "inner wall/outer wall", choices="wall_sequence"),
    "ironing_type": _k("Ironing", "Quality", "enum", "no ironing", choices="ironing_type"),
    "precise_outer_wall": _k("Precise outer wall", "Quality", "bool", "0"),
    "elefant_foot_compensation": _k("First layer shrink (elephant foot)", "Quality", "float", "0", "object", "mm", 0, 1.0),
    "xy_hole_compensation": _k("Hole size compensation", "Quality", "float", "0", "object", "mm", -2, 2),
    "xy_contour_compensation": _k("Outline compensation", "Quality", "float", "0", "object", "mm", -2, 2),
    "outer_wall_line_width": _k("Outer wall line width", "Quality", "float", "0", "part", "mm", 0, 2),
    "inner_wall_line_width": _k("Inner wall line width", "Quality", "float", "0", "part", "mm", 0, 2),
    "wall_loops": _k("Walls", "Strength", "int", "2", lo=0, hi=1000, main=True),
    "alternate_extra_wall": _k("Extra wall every other layer", "Strength", "bool", "0"),
    "top_shell_layers": _k("Top layers", "Strength", "int", "4", lo=0, hi=1000, main=True),
    "bottom_shell_layers": _k("Bottom layers", "Strength", "int", "3", lo=0, hi=1000, main=True),
    "top_shell_thickness": _k("Top thickness (min)", "Strength", "float", "0.6", unit="mm", lo=0, hi=50),
    "bottom_shell_thickness": _k("Bottom thickness (min)", "Strength", "float", "0", unit="mm", lo=0, hi=50),
    "top_surface_pattern": _k("Top pattern", "Strength", "enum", "monotonicline", choices="surface"),
    "bottom_surface_pattern": _k("Bottom pattern", "Strength", "enum", "monotonic", choices="surface"),
    "sparse_infill_density": _k("Infill", "Strength", "percent", "15%", unit="%", lo=0, hi=100, main=True),
    "sparse_infill_pattern": _k("Infill pattern", "Strength", "enum", "grid", choices="sparse_infill_pattern", main=True),
    "infill_wall_overlap": _k("Infill / wall overlap", "Strength", "percent", "15%", unit="%", lo=0, hi=100),
    "infill_combination": _k("Combine infill layers", "Strength", "bool", "0"),
    "sparse_infill_line_width": _k("Infill line width", "Strength", "float", "0", unit="mm", lo=0, hi=2),
    "enable_support": _k("Supports", "Support", "bool", "0", "object", main=True),
    "support_type": _k("Support type", "Support", "enum", "tree(auto)", "object", choices="support_type", main=True),
    "support_style": _k("Support style", "Support", "enum", "default", "object", choices="support_style"),
    "support_threshold_angle": _k("Support below angle", "Support", "int", "30", "object", "°", 0, 90),
    "support_on_build_plate_only": _k("Supports on the plate only", "Support", "bool", "0", "object"),
    "support_top_z_distance": _k("Gap to the part above", "Support", "float", "0.2", "object", "mm", 0, 5),
    "support_object_xy_distance": _k("Side gap to the part", "Support", "float", "0.35", "object", "mm", 0, 10),
    "support_interface_top_layers": _k("Interface layers", "Support", "int", "2", "object", lo=-1, hi=50),
    "support_interface_spacing": _k("Interface spacing", "Support", "float", "0.5", "object", "mm", 0, 10),
    "brim_type": _k("Brim", "Adhesion", "enum", "auto_brim", "object", choices="brim_type", main=True),
    "brim_width": _k("Brim width", "Adhesion", "float", "5", "object", "mm", 0, 100),
    "brim_object_gap": _k("Brim gap to the part", "Adhesion", "float", "0.1", "object", "mm", 0, 2),
    "raft_layers": _k("Raft layers", "Adhesion", "int", "0", "object", lo=0, hi=100),
    "skirt_loops": _k("Skirt loops", "Adhesion", "int", "0", "plate", lo=0, hi=20),
    "print_sequence": _k("Print order", "Plate", "enum", "by layer", "plate", choices="print_sequence"),
    "outer_wall_speed": _k("Outer wall speed", "Speed", "array", "60", "plate", "mm/s", 1, 1000),
    "inner_wall_speed": _k("Inner wall speed", "Speed", "array", "80", "plate", "mm/s", 1, 1000),
    "sparse_infill_speed": _k("Infill speed", "Speed", "array", "100", "plate", "mm/s", 1, 1000),
    "top_surface_speed": _k("Top surface speed", "Speed", "array", "50", "plate", "mm/s", 1, 1000),
    "initial_layer_speed": _k("First layer speed", "Speed", "array", "30", "plate", "mm/s", 1, 1000),
    "initial_layer_infill_speed": _k("First layer infill speed", "Speed", "array", "60", "plate", "mm/s", 1, 1000),
    "nozzle_temperature": _k("Nozzle temperature", "Filament", "array", "200", "plate", "°C", 150, 350, owner="filament"),
    "nozzle_temperature_initial_layer": _k("Nozzle temperature, first layer", "Filament", "array", "200", "plate", "°C", 150, 350, owner="filament"),
    "filament_max_volumetric_speed": _k("Max volumetric speed", "Filament", "array", "2", "plate", "mm³/s", 0.1, 200, owner="filament"),
    "filament_flow_ratio": _k("Flow ratio", "Filament", "array", "1", "plate", "", 0.5, 1.5, owner="filament"),
}

# slicer name -> (config id in the slicer's own settings, prefix of the filament's `<prefix>_temp` keys)
PLATE_TYPES = {
    "Textured PEI Plate": (4, "textured_plate"),
    "High Temp Plate": (3, "hot_plate"),
    "Cool Plate": (1, "cool_plate"),
    "Engineering Plate": (2, "eng_plate"),
    "Supertack Plate": (5, "supertack_plate"),
}
PLATE_LABELS = {"High Temp Plate": "Smooth PEI / High Temp Plate", "Supertack Plate": "Cool Plate SuperTack"}

_FACTOR = re.compile(r"^[x×*]\s*(\d*\.?\d+)$")
_NUM = re.compile(r"^[+-]?\d*\.?\d+(?:[eE][+-]?\d+)?$")
_TEXT = re.compile(r"^[\w .,+/()#:%-]{1,120}$")
# never editable: identity, structure and everything that runs as g-code / a program
_LOCKED = re.compile(r"gcode|post_process|_settings_id$|^inherits|^different_settings|^compatible|_extruder_id$|_extruder_variant$|filename_format|"
                     r"^(name|from|type|version|setting_id|filament_ids?|print_compatible_printers|curr_bed_type)$")


def num(x: float) -> str:
    """Shortest slicer text of a number ("0.2", "4")."""
    s = f"{float(x):.6f}".rstrip("0").rstrip(".")
    return "0" if s in ("", "-0") else s


def _number(v):
    if isinstance(v, bool):
        return None
    if isinstance(v, (int, float)):
        return float(v) if abs(float(v)) < 1e12 else None     # nan / inf fail the comparison
    s = str(v).strip().replace(",", ".")
    return float(s) if _NUM.match(s) else None


def spec_of(key: str, config: dict | None = None) -> dict | None:
    """Table entry of a key, or one derived from the preset's own value for a key the table does not list."""
    if key in KEYS:
        return KEYS[key]
    if config is None or key not in config or _LOCKED.search(key):
        return None
    v = config[key]
    arr = isinstance(v, list)
    first = str((v or [""])[0] if arr else v)
    if arr:
        if not _NUM.match(first):
            return None
        t = "array"
    elif re.match(r"^\d*\.?\d+%$", first):
        t = "percent"
    else:
        t = "float" if _NUM.match(first) else "text"
    if t == "text" and ("\n" in first or len(first) > 80):
        return None
    return _k(key.replace("_", " ").capitalize(), "Filament" if key.startswith("filament_") else "Other", t, first, "plate",
              owner="filament" if key.startswith("filament_") else "process")


def _limits(spec, x, unit=""):
    lo, hi = spec.get("min"), spec.get("max")
    if lo is not None and x < lo - 1e-9:
        raise SliceError(f"{spec['label']}: at least {num(lo)}{unit}")
    if hi is not None and x > hi + 1e-9:
        raise SliceError(f"{spec['label']}: at most {num(hi)}{unit}")


def validate(key: str, value, scope: str = "plate", config: dict | None = None) -> str:
    """The value as the slicer writes it; SliceError with a plain message when the key / value / scope is not allowed."""
    spec = spec_of(key, config)
    if spec is None:
        raise SliceError(f"Unknown or locked setting '{key}'")
    if scope != "plate" and spec["level"] == "plate":
        raise SliceError(f"{spec['label']} is one value for the whole plate, not per part")
    if value is None or isinstance(value, (list, dict)) or str(value).strip() == "":
        raise SliceError(f"{spec['label']}: a value is needed")
    t = spec["type"]
    if t == "bool":
        s = str(value).strip().lower()
        if s in ("1", "true", "yes", "on", "1.0"):
            return "1"
        if s in ("0", "false", "no", "off", "0.0"):
            return "0"
        raise SliceError(f"{spec['label']}: on or off")
    if t == "enum":
        s = str(value).strip()
        for c, label in spec["choices"]:
            if s == c or s.lower() == label.lower():
                return c
        raise SliceError(f"{spec['label']}: unknown choice '{s[:40]}'")
    if t == "text":
        s = str(value).strip()
        if not _TEXT.match(s):
            raise SliceError(f"{spec['label']}: not a valid value")
        return s
    if t == "percent":
        x = _number(str(value).strip().rstrip("%").strip())
        if x is None:
            raise SliceError(f"{spec['label']}: a percentage is needed")
        _limits(spec, x, " %")
        return num(x) + "%"
    unit = f" {spec['unit']}" if spec["unit"] else ""
    if t == "array":
        m = _FACTOR.match(str(value).strip())
        if m:
            f = float(m.group(1))
            if not 0.05 <= f <= 5:
                raise SliceError(f"{spec['label']}: the factor must be between 0.05 and 5")
            return "x" + num(f)
    x = _number(value)
    if x is None:
        raise SliceError(f"{spec['label']}: a number is needed")
    if t == "int" and abs(x - round(x)) > 1e-9:
        raise SliceError(f"{spec['label']}: a whole number is needed")
    _limits(spec, x, unit)
    return num(x)


def apply_value(old, value: str, spec: dict | None = None):
    """Config value after a change: a scalar replaces a scalar; on an array one value fills it, "x0.8" scales every
    number in it ("nil" and percent entries keep their form; limits of the table still hold)."""
    if not isinstance(old, list):
        m = _FACTOR.match(value)
        x = _number(old) if m else None
        return num(x * float(m.group(1))) if x is not None else value
    m = _FACTOR.match(value)
    if not m:
        return [value] * max(1, len(old))
    f = float(m.group(1))
    out = []
    for v in old:
        x = _number(v)
        if x is None:
            out.append(v)
            continue
        x *= f
        if spec:
            if spec.get("max") is not None:
                x = min(x, spec["max"])
            if spec.get("min") is not None:
                x = max(x, spec["min"])
        out.append(num(x))
    return out


def same_value(a, b) -> bool:
    """Equal as the slicer reads them (0.20 = 0.2, true = 1)."""
    if isinstance(a, list) or isinstance(b, list):
        la, lb = (x if isinstance(x, list) else [x] for x in (a, b))
        return len(la) == len(lb) and all(same_value(x, y) for x, y in zip(la, lb))
    sa, sb = str(a).strip().strip('"'), str(b).strip().strip('"')
    if sa == sb:
        return True
    if sa.endswith("%") != sb.endswith("%"):
        return False
    x, y = _number(sa.rstrip("%")), _number(sb.rstrip("%"))
    return x is not None and y is not None and abs(x - y) <= 1e-4 * max(1.0, abs(x), abs(y))
