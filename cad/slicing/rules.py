"""Automatic print settings: what to change on the chosen preset, with a reason for each change.

`compute(project, state, base, goal)` is called with the rebuilt model (under the geometry lock) and returns a list of

    {"key": slicer key (keys.KEYS, or any scalar / number array key of the preset),
     "value": number | bool | text (validated by keys.validate; "x0.8" = factor on an array key),
     "reason": one short sentence for the user,
     "scope": "plate" (default) | body id}          # a body id needs a key whose level is "part" or "object"

`base` is a `presets.Base`: `base.value(key)` / `base.scalar(key)` = the preset's value, `base.machine / process / filament /
plateType` = the chosen names, `base.sources[...]` = why ("project" = picked in this project), `base.processes()` /
`base.filaments("PETG")` = what else fits the printer, `base.parts["filament"]` = all settings of one preset.

To start from another preset return `{"key": "process" | "filament" | "plateType", "value": name, "reason": ...}` with
scope "plate". It is used unless the project names one itself; `compute` is then called once more with the new base (return
the same switch again, or none: it stays). A change equal to the base value is dropped, an invalid one becomes a note.
The user's own values are laid over these afterwards, so a rule never needs to look at them.
"""
from __future__ import annotations

SWITCH = ("process", "filament", "plateType")


def compute(project: dict, state, base, goal: str) -> list[dict]:
    """No automatic changes yet: the preset is used as it is."""
    return []
