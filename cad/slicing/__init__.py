"""Automatic print settings (Stage 9): start from one of the slicer's presets, change a few keys, prove they arrived.

Works with Bambu Studio (installed on this computer; its profiles are read from there, never copied into the app).
Modules: `presets` (installed / user presets, flattening, default base), `keys` (the settings we may change + validation),
`rules` (automatic changes), `settings` (precedence preset < rule < user, the settings payload, the final config),
`bambu3mf` (3MF project writer), `slicer` (background test slice, result parser, echo check), `prefs` (choices kept on
this computer).

Project block (only choices are stored, computed values never are):

    "print": {"autoSettings": true,
              "slicing": {"goal": "strong" | "balanced" | "fast" | "least",
                          "machine": name?, "process": name?, "filament": name?, "plateType": "Textured PEI Plate"?,
                          "overrides": {"plate": {key: value}, "bodies": {body id: {key: value}}}}}

`autoSettings` absent / false: nothing here runs, the 3MF is the plain one. An absent preset name = the default base
(`presets.resolve_base`: project > this computer's preference > last used in the slicer > the printer's default).

Settings payload (`settings.payload`, POST /api/slicing/settings), the contract of the rules and the panel:

    {"available": true, "message": "",            # false: reason (no slicer, unknown printer ...); then no "settings"
     "goal", "base": {"machine", "process", "filament", "plateType",
                      "sources": {<the same four>: "project" | "rule" | "preference" | "last used" | "printer default"}},
     "plateTypes": [{"value", "label", "filamentOk", "default"}],   # for this printer and the chosen filament
     "settings": [item ...], "bodies": [{"id", "name", "group"?}],
     "invalid": [{"scope", "key", "value", "message"}],     # stored overrides that were refused (not used)
     "notes": [text ...], "changed": number of items whose source is not "preset"}

    item = {"key", "label", "group",              # group: Quality | Strength | Support | Adhesion | Speed | Filament | Plate
            "value", "base",                      # slicer strings ("4", "25%", "1"); base = the chosen preset's value
            "source": "preset" | "rule" | "user", "reason": text ("" for preset / user),
            "rule": {"value", "reason"}?,         # on a user item: what the rule had chosen ("back to automatic")
            "scope": "plate" | <body id>,         # scope <body id>: only present when that part differs from the plate
            "plate": value?,                      # on a body item: the plate's effective value
            "level": "part" | "object" | "plate", # finest scope the slicer allows ("plate" = not per part;
                                                  # "object" = one value for a whole print-in-place group)
            "type": "int" | "float" | "percent" | "bool" | "enum" | "text" | "array",
            "unit", "choices": [[value, label] ...]?, "min"?, "max"?, "editable": bool, "main": bool}

Array keys (one value per nozzle variant: speeds, temperatures) show the first entry; they take one value for all entries
or a factor "x0.8" applied to every entry. Overrides are written to `print.slicing.overrides.plate[key]` /
`.bodies[body id][key]` as typed; deleting the key = back to automatic; the base value itself = pinned to the preset.

Rules hook: `rules.compute(project, state, base, goal)` -> `[{"key", "value", "reason", "scope": "plate" | body id}]`
(see rules.py: the `base` object, preset switches through the keys "process" / "filament" / "plateType", `{"note": text}`).
"""
from __future__ import annotations

GOALS = ("strong", "balanced", "fast", "least")


class SliceError(Exception):
    """A plain message for the user (no slicer, preset not found, slice failed)."""
