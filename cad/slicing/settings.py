"""Preset < rule < user: the settings payload (contract in the package docstring) and the final slicer configuration."""
from __future__ import annotations

from dataclasses import dataclass, field

from . import GOALS, SliceError, keys as K, prefs, presets as P, rules


@dataclass
class Resolved:
    """Everything the 3MF writer and the echo check need."""
    base: P.Base
    goal: str
    plate: dict = field(default_factory=dict)     # {key: value text} changed for the whole plate
    bodies: dict = field(default_factory=dict)    # {body id: {key: value text}} changed for one part
    rules: dict = field(default_factory=dict)     # {(scope, key): {"value", "reason"}}
    switches: dict = field(default_factory=dict)  # {"process" | ...: reason}
    user: set = field(default_factory=set)        # {(scope, key)}
    invalid: list = field(default_factory=list)
    notes: list = field(default_factory=list)
    names: list = field(default_factory=list)     # [{"id", "name", "group"?}]


def options(project: dict) -> dict:
    sl = (project.get("print") or {}).get("slicing")
    return sl if isinstance(sl, dict) else {}


def enabled(project: dict) -> bool:
    return bool((project.get("print") or {}).get("autoSettings"))


def printed_bodies(project, state) -> list[dict]:
    """[{id, name, group?}] of what the plate holds (one row per occurrence; `group` = print-in-place group id)."""
    from .. import printing
    occs = printing.print_occurrences(project, state)
    grp = {m: g["id"] for g in printing.inplace_groups(project, state, occs) for m in g["members"]}
    out = []
    for o in occs:
        r = {"id": o["id"], "name": o["name"]}
        if o["body"] != o["id"]:
            r["of"] = o["body"]
        if o["id"] in grp:
            r["group"] = grp[o["id"]]
        out.append(r)
    return out


def resolve(project: dict, state, compute=None) -> Resolved:
    """Base presets, rule changes and the user's overrides of a project (needs the rebuilt model for the rules)."""
    compute = compute or rules.compute
    sl = options(project)
    goal = sl.get("goal") or prefs.load().get("goal") or "balanced"
    if goal not in GOALS:
        goal = "balanced"
    names = printed_bodies(project, state)
    ids = {n["id"] for n in names} | {n["of"] for n in names if "of" in n}
    base = P.resolve_base(project)
    changes = list(compute(project, state, base, goal) or [])
    switch, why = {}, {}
    for c in changes:
        if c.get("key") in rules.SWITCH and not sl.get(c["key"]):
            switch[c["key"]], why[c["key"]] = c["value"], str(c.get("reason") or "")
    if switch:
        base = P.resolve_base(project, switch=switch)
        changes = list(compute(project, state, base, goal) or [])
        why = {k: v for k, v in why.items() if base.sources.get(k) == "rule"}
    r = Resolved(base, goal, switches=why, notes=list(base.notes), names=names)
    for c in changes:
        if c.get("note"):
            r.notes.append(str(c["note"]))
            continue
        key, scope = c.get("key"), c.get("scope") or "plate"
        if key in rules.SWITCH:
            continue
        try:
            if scope != "plate" and scope not in ids:
                raise SliceError(f"unknown part '{scope}'")
            v = K.validate(key, c.get("value"), scope, base.config)
        except SliceError as exc:
            r.notes.append(f"An automatic setting was left out: {exc}")
            continue
        if scope == "plate":
            if _same(base, key, v):
                continue
            r.plate[key] = v
        else:
            r.bodies.setdefault(scope, {})[key] = v
        r.rules[(scope, key)] = {"value": v, "reason": str(c.get("reason") or "")}
    ov = sl.get("overrides") if isinstance(sl.get("overrides"), dict) else {}

    def user(scope, d):
        for key, value in (d.items() if isinstance(d, dict) else ()):
            try:
                v = K.validate(key, value, scope, base.config)
            except SliceError as exc:
                r.invalid.append({"scope": scope, "key": key, "value": value, "message": str(exc)})
                continue
            (r.plate if scope == "plate" else r.bodies.setdefault(scope, {}))[key] = v
            r.user.add((scope, key))
    user("plate", ov.get("plate"))
    for bid, d in (ov.get("bodies") or {}).items() if isinstance(ov.get("bodies"), dict) else ():
        if bid in ids:           # a deleted / hidden body keeps its values in the file, they just do nothing
            user(bid, d)
    for bid, d in r.bodies.items():      # the user's value for the plate also beats a rule's value for one part
        for key in [k for k in d if ("plate", k) in r.user and (bid, k) not in r.user]:
            d.pop(key)
            r.rules.pop((bid, key), None)
    _groups(r)
    _solid(r)
    return r


def _solid(r: Resolved):
    """100 % infill only exists with straight lines: the slicer refuses the whole file with a pattern such as gyroid. A
    pattern the user typed for the same scope is left alone (with a note)."""
    from .rules import SOLID_PATTERNS
    dk, pk, why = "sparse_infill_density", "sparse_infill_pattern", "Solid parts are filled with straight lines"
    base = r.base.scalar

    def fix(scope, d, density, pattern):
        if not K.same_value(density, "100%") or pattern in SOLID_PATTERNS:
            return
        if (scope, pk) in r.user:
            r.notes.append(f"100 % infill does not work with the pattern {_words(pk, pattern)}: choose Zig-zag")
            return
        d[pk] = "zig-zag"
        r.rules[(scope, pk)] = {"value": "zig-zag", "reason": why}
    fix("plate", r.plate, r.plate.get(dk, base(dk)), r.plate.get(pk, base(pk)))
    for bid, d in r.bodies.items():
        if dk in d or pk in d:
            fix(bid, d, d.get(dk, r.plate.get(dk, base(dk))), d.get(pk, r.plate.get(pk, base(pk))))


def _groups(r: Resolved):
    """Print-in-place group = one object in the slicer: an "object" level value of one part holds for all of them."""
    groups = {}
    for n in r.names:
        if n.get("group"):
            groups.setdefault(n["group"], []).append(n)
    for members in groups.values():
        seen = {}
        for n in members:
            for key, v in list(r.bodies.get(n["id"], {}).items()):
                if (K.spec_of(key, r.base.config) or {}).get("level") != "object":
                    continue
                if key in seen and not K.same_value(seen[key][0], v):
                    r.notes.append(f"{K.KEYS[key]['label']}: {n['name']} prints in place with {seen[key][1]}, so both use {_words(key, seen[key][0])}")
                    r.bodies[n["id"]].pop(key)
                else:
                    seen.setdefault(key, (v, n["name"]))


def _words(key, v):
    spec = K.KEYS.get(key) or {}
    if spec.get("type") == "bool":
        return "on" if v == "1" else "off"
    return next((label for c, label in spec.get("choices") or [] if c == v), v)


def _same(base, key, value):
    """The change leaves the preset's value as it is."""
    old = base.value(key)
    return K.same_value(K.apply_value(old, value, K.spec_of(key, base.config)), old)


def body_values(r: Resolved, occ_id: str, body_id: str) -> dict:
    """Own settings of one occurrence (an instance follows its original unless it has values of its own)."""
    out = dict(r.bodies.get(body_id, {}))
    if occ_id != body_id:
        out.update(r.bodies.get(occ_id, {}))
    return out


def layer_heights(r: Resolved) -> dict:
    """{occurrence id: layer height, "first": first layer height} the parts will print with."""
    def num(v):
        try:
            return float(str(v[0] if isinstance(v, list) else v))
        except (TypeError, ValueError, IndexError):
            return 0.2
    plate = r.plate.get("layer_height", r.base.scalar("layer_height"))
    out = {n["id"]: num(body_values(r, n["id"], n.get("of", n["id"])).get("layer_height", plate)) for n in r.names}
    return dict(out, first=num(r.plate.get("initial_layer_print_height", r.base.scalar("initial_layer_print_height"))))


def items(r: Resolved) -> list[dict]:
    base, out = r.base, []

    def shown(v):
        return str((v[0] if v else "") if isinstance(v, list) else v)

    def item(key, scope, value):
        spec = K.spec_of(key, base.config)
        old = base.value(key)
        rule = r.rules.get((scope, key))
        source = "user" if (scope, key) in r.user else "rule" if rule else "preset"
        it = {"key": key, "label": spec["label"], "group": spec["group"],
              "value": shown(K.apply_value(old, value, spec)) if value is not None else shown(old), "base": shown(old), "source": source,
              "reason": rule["reason"] if source == "rule" else "", "scope": scope, "level": spec["level"], "type": spec["type"],
              "unit": spec["unit"], "editable": True, "main": spec["main"]}
        if spec["type"] == "array" and value is not None and value.startswith("x"):
            it["factor"] = value
        if source == "user" and rule:
            it["rule"] = {"value": shown(K.apply_value(old, rule["value"], spec)), "reason": rule["reason"]}
        for k in ("choices", "min", "max"):
            if spec.get(k) is not None:
                it[k] = spec[k]
        if scope != "plate":
            it["plate"] = shown(K.apply_value(old, r.plate[key], spec)) if key in r.plate else shown(old)
        return it
    for key in K.KEYS:
        out.append(item(key, "plate", r.plate.get(key)))
    for key in r.plate:
        if key not in K.KEYS:
            out.append(item(key, "plate", r.plate[key]))
    for bid, d in r.bodies.items():
        for key, v in d.items():
            out.append(item(key, bid, v))
    return out


def payload(project: dict, state) -> dict:
    """The settings payload; a missing slicer / printer gives {"available": false, "message"}."""
    try:
        r = resolve(project, state)
    except SliceError as exc:
        return {"available": False, "message": str(exc), "enabled": enabled(project)}
    its = items(r)
    b = r.base
    return {"available": True, "message": "", "enabled": enabled(project), "goal": r.goal,
            "base": {"machine": b.machine, "process": b.process, "filament": b.filament, "plateType": b.plateType, "sources": b.sources,
                     "reasons": r.switches},
            "plateTypes": P.plate_types(b.store, b.machine, b.parts["filament"]),
            "settings": its, "bodies": r.names, "invalid": r.invalid, "notes": r.notes,
            "changed": sum(1 for i in its if i["source"] != "preset")}


# ------------------------------------------------------------------ the configuration written into the 3MF

def config_of(r: Resolved) -> dict:
    """The full `project_settings.config` of the 3MF: the flattened presets with the plate changes, named after the
    chosen presets, with the keys that differ from the system presets listed the way the slicer does it itself (so its
    window shows the preset as selected and the changes as modified values)."""
    b = r.base
    cfg = {k: v for k, v in b.config.items() if k not in P._META}
    changed = {"process": set(), "filament": set()}
    for key, v in r.plate.items():
        spec = K.spec_of(key, b.config)
        cfg[key] = K.apply_value(b.value(key) if key in b.config or spec["type"] != "array" else [spec["default"]], v, spec)
        changed["filament" if key in b.parts["filament"] or (key not in b.parts["process"] and spec["owner"] == "filament") else "process"].add(key)

    def differs(kind):
        own, sys_ = b.parts[kind], b.system.get(kind) or {}
        keys = {k for k, v in own.items() if sys_ and k in cfg and not k.startswith("compatible_") and k not in P._VARIANT[kind]
                and k != P.ID_KEY[kind] and k != "version" and not K.same_value(v, sys_.get(k, ""))} | changed.get(kind, set())
        return ";".join(sorted(k for k in keys if k not in sys_ or not K.same_value(cfg[k], sys_[k])))

    def parent(kind, name):
        up = b.parents.get(kind) or ""
        return "" if up == name else up
    cfg.update({
        "from": "project", "name": "project_settings", "version": b.version,
        "printer_settings_id": b.machine, "print_settings_id": b.process, "filament_settings_id": [b.filament],
        "inherits_group": [parent("process", b.process), parent("filament", b.filament), parent("machine", b.machine)],
        "different_settings_to_system": [differs("process"), differs("filament"), differs("machine")],
        "curr_bed_type": b.plateType,
        "print_compatible_printers": list(b.parts["process"].get("compatible_printers") or [b.machine]),
    })
    fid = _filament_id(b)
    if fid:
        cfg["filament_ids"] = [fid]
    cfg.setdefault("filament_colour", ["#00AE42"])
    # which filament each per-variant entry belongs to (one filament): without it the slicer refuses the whole file
    fv = cfg.get("filament_extruder_variant")
    cfg["filament_self_index"] = ["1"] * (len(fv) if isinstance(fv, list) and fv else 1)
    cfg.pop("inherits", None)
    return cfg


def _filament_id(b):
    """The slicer's material code of the filament (from the system preset it stands on)."""
    try:
        for name in (b.filament, b.parents.get("filament")):
            if name and not b.store.is_user("filament", name):
                return b.store.system("filament", name).get("filament_id")
            d = b.store.user["filament"].get(name) if name else None
            if d and d.get("filament_id"):
                return d["filament_id"]
    except SliceError:
        pass
    return None


def expected(r: Resolved, cfg: dict) -> dict:
    """{key: value} the slicer must echo for the plate: the names, the plate type, every changed key, and every key in
    which the chosen presets differ from the system ones."""
    keys = set(r.plate) | {"printer_settings_id", "print_settings_id", "filament_settings_id", "curr_bed_type", "layer_height", "nozzle_diameter"}
    for s in cfg["different_settings_to_system"]:
        keys |= {k for k in s.split(";") if k and "gcode" not in k}
    return {k: cfg[k] for k in sorted(keys) if k in cfg}
