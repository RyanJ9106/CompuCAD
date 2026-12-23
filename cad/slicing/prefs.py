"""Print setting choices kept on this computer (never in the project or in the app's code): `.printprefs.json` in the app
folder (gitignored; FORGE_PRINT_PREFS = another file, used by tests).

    {"process": name, "filament": name, "plateType": name, "machine": name, "goal": goal, "autoSettings": bool}
All optional; a preset that does not fit the project's printer is skipped (presets.resolve_base)."""
from __future__ import annotations

import json
import os
from pathlib import Path

from . import GOALS, SliceError

ROOT = Path(__file__).resolve().parent.parent.parent
TEXT_KEYS = ("machine", "process", "filament", "plateType")


def path() -> Path:
    return Path(os.environ.get("FORGE_PRINT_PREFS") or ROOT / ".printprefs.json")


def load() -> dict:
    try:
        d = json.loads(path().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}
    return _clean(d) if isinstance(d, dict) else {}


def _clean(d):
    out = {k: str(d[k]) for k in TEXT_KEYS if isinstance(d.get(k), str) and d[k].strip()}
    if d.get("goal") in GOALS:
        out["goal"] = d["goal"]
    if isinstance(d.get("autoSettings"), bool):
        out["autoSettings"] = d["autoSettings"]
    return out


def save(changes: dict) -> dict:
    """Merge `changes` (null removes a key) and write the file; returns the stored preferences."""
    bad = [k for k in changes if k not in TEXT_KEYS + ("goal", "autoSettings")]
    if bad:
        raise SliceError(f"Unknown preference '{bad[0]}'")
    d = load()
    for k, v in changes.items():
        if v is None or v == "":
            d.pop(k, None)
        elif k == "goal" and v not in GOALS:
            raise SliceError(f"Unknown goal '{v}'")
        elif k == "autoSettings" and not isinstance(v, bool):
            raise SliceError("autoSettings is true or false")
        elif k in TEXT_KEYS and not isinstance(v, str):
            raise SliceError(f"{k}: a preset name is needed")
        else:
            d[k] = v
    p = path()
    tmp = p.with_name(p.name + ".tmp")
    tmp.write_text(json.dumps(d, indent=1, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, p)
    return d
