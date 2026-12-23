"""Presets of the installed Bambu Studio: where they are, flattening, compatibility, and the default base of a print.

Reads only: `<install>/resources/profiles/BBL/{machine,process,filament}` (system presets), the user's own presets
`<config>/user/*/{machine,process,filament}/*.json`, and from `<config>/BambuStudio.conf` the keys `presets`,
`curr_bed_type` and `version`. Nothing else is looked at, kept or logged; nothing is ever written there.

A system preset = its `inherits` parent, then the `include`d templates, then its own keys. A user preset holds only
the differences from a system preset; in its arrays "nil" means "as the parent", and arrays with one entry per nozzle
variant are matched by variant, so a preset saved before a new variant existed still lands on the right entries.

Test hooks: FORGE_BBL_PROFILES (folder that holds `BBL/`), FORGE_BBL_CONFIG (config folder), FORGE_BBL_EXE (slicer
program, a .py file is run with this Python; "none" = not installed).
"""
from __future__ import annotations

import json
import os
import platform
import re
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from pathlib import Path

from . import SliceError, keys as K, prefs

KINDS = ("machine", "process", "filament")
# PRINT tab printer -> printer models of the slicer (several: the last used one, else the first)
MODELS = {
    "Bambu Lab H2D": ["Bambu Lab H2D"],
    "Bambu Lab H2D (two-nozzle print)": ["Bambu Lab H2D"],
    "Bambu Lab A1": ["Bambu Lab A1"],
    "Bambu Lab A1 mini": ["Bambu Lab A1 mini"],
    "Bambu Lab P1S / P1P / X1C": ["Bambu Lab P1S", "Bambu Lab X1 Carbon", "Bambu Lab P1P"],
}
_META = ("inherits", "include", "from", "instantiation", "setting_id", "type", "name", "description", "user_id", "base_id", "updated_time",
         "filament_id", "url", "sync_info")
_VARIANT = {"machine": ("printer_extruder_id", "printer_extruder_variant"), "process": ("print_extruder_id", "print_extruder_variant"),
            "filament": (None, "filament_extruder_variant")}
ID_KEY = {"machine": "printer_settings_id", "process": "print_settings_id", "filament": "filament_settings_id"}
_LOCK = threading.RLock()


# ------------------------------------------------------------------ the installation

def find_install() -> dict | None:
    """{exe, profiles, config, version} of Bambu Studio on this computer, or None."""
    exe = os.environ.get("FORGE_BBL_EXE")
    if exe == "none":
        return None
    if not exe:
        from ..printing import find_slicers
        s = next((s for s in find_slicers() if s["key"] == "bambu"), None)
        if s is None and not os.environ.get("FORGE_BBL_PROFILES"):
            return None
        exe = s["path"] if s else ""
    system = platform.system()
    p = Path(exe) if exe else None
    if p is not None and p.suffix == ".app":
        prof, prog = p / "Contents/Resources/profiles", next(iter(sorted((p / "Contents/MacOS").glob("*"))), p)
        for cand in ("BambuStudio", "bambu-studio"):
            if (p / "Contents/MacOS" / cand).exists():
                prog = p / "Contents/MacOS" / cand
    else:
        prog = p
        cands = [] if p is None else [p.parent / "resources/profiles", p.resolve().parent / "resources/profiles",
                                      p.resolve().parent.parent / "resources/profiles", p.resolve().parent.parent / "share/BambuStudio/profiles"]
        prof = next((c for c in cands if c.is_dir()), cands[0] if cands else None)
    if os.environ.get("FORGE_BBL_PROFILES"):
        prof = Path(os.environ["FORGE_BBL_PROFILES"])
    if os.environ.get("FORGE_BBL_CONFIG"):
        conf = Path(os.environ["FORGE_BBL_CONFIG"])
    elif system == "Windows":
        conf = Path(os.environ.get("APPDATA") or Path.home() / "AppData/Roaming") / "BambuStudio"
    elif system == "Darwin":
        conf = Path.home() / "Library/Application Support/BambuStudio"
    else:
        conf = Path(os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config") / "BambuStudio"
    return {"exe": str(prog) if prog else "", "profiles": prof, "config": conf}


def _exe_version(exe: str) -> str:
    """File version of the program ("02.09.02.65"), "" when it can't be read."""
    try:
        if platform.system() == "Windows" and exe.lower().endswith(".exe"):
            import ctypes
            v = ctypes.windll.version
            n = v.GetFileVersionInfoSizeW(exe, None)
            if not n:
                return ""
            buf = ctypes.create_string_buffer(n)
            v.GetFileVersionInfoW(exe, 0, n, buf)
            p, ln = ctypes.c_void_p(), ctypes.c_uint()
            if not v.VerQueryValueW(buf, "\\", ctypes.byref(p), ctypes.byref(ln)) or ln.value < 16:
                return ""
            f = ctypes.cast(p, ctypes.POINTER(ctypes.c_uint32))
            parts = (f[2] >> 16, f[2] & 0xFFFF, f[3] >> 16, f[3] & 0xFFFF)
            return ".".join(f"{x:02d}" for x in parts) if any(parts) else ""
        if ".app/" in exe:
            import plistlib
            d = plistlib.loads((Path(exe.split(".app/")[0] + ".app") / "Contents/Info.plist").read_bytes())
            return str(d.get("CFBundleShortVersionString") or d.get("CFBundleVersion") or "")
    except Exception:  # noqa: BLE001
        pass
    return ""


def last_used(inst: dict) -> dict:
    """{machine, process, filament, plateType, version}: what the slicer had selected last (missing = absent)."""
    try:
        text = (Path(inst["config"]) / "BambuStudio.conf").read_text(encoding="utf-8")
        d, _ = json.JSONDecoder().raw_decode(text.lstrip("\ufeff"))
        app = d.get("app") if isinstance(d.get("app"), dict) else {}
        pr = d.get("presets") if isinstance(d.get("presets"), dict) else {}
        pick = {"machine": pr.get("machine"), "process": pr.get("process"), "filaments": pr.get("filaments"),
                "bed": d.get("curr_bed_type", app.get("curr_bed_type")), "version": d.get("version", app.get("version"))}
        del d, app, pr, text
    except (OSError, ValueError, AttributeError):
        return {}
    out = {k: pick[k] for k in ("machine", "process", "version") if isinstance(pick[k], str) and pick[k]}
    f = pick["filaments"]
    f = f[0] if isinstance(f, list) and f else f
    if isinstance(f, str) and f:
        out["filament"] = f
    for name, (num, _p) in K.PLATE_TYPES.items():
        if str(pick["bed"]) in (str(num), name):
            out["plateType"] = name
    return out


# ------------------------------------------------------------------ preset files

class Store:
    """The preset files of one installation (system files cached until the profile bundle changes; user files are
    read again every time: they are few and change while the app runs)."""

    def __init__(self, inst):
        self.inst = inst
        self.root = Path(inst["profiles"]) / "BBL" if inst.get("profiles") else None
        if self.root is None or not self.root.is_dir():
            raise SliceError("The presets of Bambu Studio were not found on this computer")
        self.files = {k: {} for k in KINDS}
        for k in KINDS:
            for p in sorted((self.root / k).rglob("*.json")):
                self.files[k].setdefault(p.stem, p)
        self._flat, self._raw, self._compat = {}, {}, {}
        self.reload_user()

    def reload_user(self):
        user, bad = {k: {} for k in KINDS}, 0
        base = Path(self.inst["config"]) / "user"
        for k in KINDS:
            try:
                paths = sorted(base.glob(f"*/{k}/*.json"), key=lambda p: p.stat().st_mtime)
            except OSError:
                paths = []
            for p in paths:             # the same name in two folders: the newest file wins
                try:
                    d = json.loads(p.read_text(encoding="utf-8-sig"))
                    user[k][str(d.get("name") or p.stem)] = d
                except (OSError, ValueError, AttributeError):
                    bad += 1
        self.user, self.unreadable = user, bad      # replaced at once: other threads may be reading

    def raw(self, kind, name):
        key = (kind, name)
        if key not in self._raw:
            p = self.files[kind].get(name)
            if p is None:
                raise SliceError(f"Preset '{name}' was not found in Bambu Studio")
            try:
                self._raw[key] = json.loads(p.read_text(encoding="utf-8-sig"))
            except (OSError, ValueError) as exc:
                raise SliceError(f"Preset '{name}' could not be read") from exc
        return self._raw[key]

    def has(self, kind, name):
        return bool(name) and (name in self.user[kind] or name in self.files[kind])

    def is_user(self, kind, name):
        return name in self.user[kind]

    def system(self, kind, name, _seen=()):
        """Flattened system preset (own keys over included templates over the parent)."""
        key = (kind, name)
        if key in self._flat:
            return self._flat[key]
        if name in _seen:
            raise SliceError(f"Preset '{name}' inherits from itself")
        d = self.raw(kind, name)
        seen = _seen + (name,)
        out = dict(self.system(kind, d["inherits"], seen)) if d.get("inherits") else {}
        inc = d.get("include") or []
        for i in inc if isinstance(inc, list) else [inc]:
            out.update({k: v for k, v in self.system(kind, i, seen).items() if k not in _META})
        out.update(d)
        self._flat[key] = out
        return out

    def parent_of(self, kind, name, _depth=0):
        """Name of the system preset a preset stands on (a system preset: itself; "" for a user preset without one)."""
        if name not in self.user[kind]:
            return name
        up = str(self.user[kind][name].get("inherits") or "")
        if up and up in self.user[kind] and up != name and _depth < 8:
            return self.parent_of(kind, up, _depth + 1)
        return up

    def flat(self, kind, name, _depth=0):
        """Full settings of a preset (user or system), without bookkeeping keys."""
        if name in self.user[kind]:
            d = self.user[kind][name]
            up = str(d.get("inherits") or "")
            if up and up != name and _depth < 8:
                if not self.has(kind, up):
                    raise SliceError(f"Preset '{name}' stands on '{up}', which this Bambu Studio does not have")
                out = merge_user(kind, self.flat(kind, up, _depth + 1), d)
            else:
                out = {k: v for k, v in d.items() if k not in _META}
        else:
            out = {k: v for k, v in self.system(kind, name).items() if k not in _META}
        return out

    # -------------------------------------------------------------- lists
    def system_names(self, kind, machine=None):
        """Selectable system presets of a kind (compatible with `machine`)."""
        ck = (kind, machine)
        if ck in self._compat:
            return self._compat[ck]
        out = []

        def read(p):
            try:
                return p.read_text(encoding="utf-8-sig")
            except (OSError, ValueError):
                return ""
        # ~2000 small files: read side by side (the first time after a start the disk / virus scanner is slow)
        with ThreadPoolExecutor(16) as ex:
            texts = list(ex.map(read, self.files[kind].values()))
        for name, text in zip(self.files[kind], texts):
            if not re.search(r'"instantiation"\s*:\s*"true"', text):
                continue
            if machine is not None:
                if '"compatible_printers"' in text and json.dumps(machine, ensure_ascii=False) not in text and \
                        not re.search(r'"compatible_printers"\s*:\s*\[\s*\]', text):
                    continue
                try:
                    comp = self.system(kind, name).get("compatible_printers")
                except SliceError:
                    continue
                if comp and machine not in comp:
                    continue
            out.append(name)
        self._compat[ck] = sorted(out)
        return self._compat[ck]

    def compatible(self, kind, name, machine):
        """A process / filament preset fits a printer preset (a user printer counts as the system one it stands on)."""
        if not self.has(kind, name):
            return False
        try:
            comp = self.flat(kind, name).get("compatible_printers")
        except SliceError:
            return False
        return not comp or machine in comp or self.parent_of("machine", machine) in comp

    def names(self, kind, machine):
        """[(name, is_user)]: the user's own presets first."""
        sysm = self.parent_of("machine", machine)
        return [(n, True) for n in sorted(self.user[kind]) if self.compatible(kind, n, machine)] + \
               [(n, False) for n in self.system_names(kind, sysm) if n not in self.user[kind]]


def merge_user(kind, parent, child):
    """User preset (differences) on its flattened parent."""
    idk, vk = _VARIANT[kind]

    def variants(d):
        v = d.get(vk) if isinstance(d.get(vk), list) else None
        i = d.get(idk) if idk and isinstance(d.get(idk), list) else None
        if v is None:
            return None
        return list(zip(i, v)) if i is not None and len(i) == len(v) else [(None, x) for x in v]
    pv, cv = variants(parent), variants(child)
    if pv and cv and (pv[0][0] is None) != (cv[0][0] is None):    # one side has no extruder ids: match by variant name
        pv, cv = [(None, v) for _i, v in pv], [(None, v) for _i, v in cv]
    remap = pv is not None and cv is not None and pv != cv
    out = dict(parent)
    for k, v in child.items():
        if k in _META or (remap and k in (idk, vk)):
            continue
        old = parent.get(k)
        if isinstance(v, list) and isinstance(old, list) and old:
            if remap and len(v) > 1 and len(v) % len(cv) == 0 and len(old) % len(pv) == 0 and len(v) // len(cv) == len(old) // len(pv):
                s, new = len(v) // len(cv), list(old)
                for i, var in enumerate(cv):
                    for j, pvar in enumerate(pv):
                        if pvar == var:
                            for q in range(s):
                                if v[i * s + q] != "nil":
                                    new[j * s + q] = v[i * s + q]
                out[k] = new
                continue
            if "nil" in v:
                v = [(old[i] if i < len(old) else old[-1]) if x == "nil" else x for i, x in enumerate(v)]
        out[k] = v
    return out


_STORE: Store | None = None
_STORE_KEY = None


def store() -> Store:
    """The preset store of this computer; SliceError when there is no Bambu Studio or its presets can't be read."""
    global _STORE, _STORE_KEY
    with _LOCK:
        inst = find_install()
        if inst is None:
            raise SliceError("Bambu Studio was not found on this computer")
        idx = Path(inst["profiles"]) / "BBL.json" if inst.get("profiles") else None
        try:
            stamp = idx.stat().st_mtime_ns if idx is not None else 0
        except OSError:
            stamp = 0
        key = (inst["exe"], str(inst["profiles"]), str(inst["config"]), stamp)
        if _STORE is None or _STORE_KEY != key:
            inst["version"] = os.environ.get("FORGE_BBL_VERSION") or _exe_version(inst["exe"]) or last_used(inst).get("version") or "02.00.00.00"
            _STORE, _STORE_KEY = Store(inst), key
        else:
            _STORE.reload_user()
        return _STORE


# ------------------------------------------------------------------ the printer and the default base

def machines_for(st: Store, printer: dict) -> list[str]:
    """Printer presets (user's own first) of the PRINT tab's printer and nozzle."""
    models = MODELS.get(str(printer.get("name") or ""))
    if not models:
        raise SliceError(f"Automatic print settings need a Bambu Lab printer (the project's printer is '{printer.get('name')}')")
    noz = float(printer.get("nozzle") or 0.4)
    out = []

    def fits(name):
        d = st.flat("machine", name)
        nd = d.get("nozzle_diameter") or []
        try:
            return d.get("printer_model") in models and abs(float(nd[0]) - noz) < 1e-6
        except (ValueError, IndexError):
            return False
    rank = {m: i for i, m in enumerate(models)}
    names = list(st.user["machine"]) + st.system_names("machine")
    for n in names:
        try:
            if fits(n):
                out.append(n)
        except SliceError:
            continue
    out.sort(key=lambda n: (not st.is_user("machine", n), rank.get(st.flat("machine", n).get("printer_model"), 9), n))
    if not out:
        raise SliceError(f"Bambu Studio has no {K.num(noz)} mm nozzle preset for {models[0]}")
    return out


def plate_types(st: Store, machine: str, filament_config: dict | None = None) -> list[dict]:
    """[{value, label, filamentOk}] of the build plates a printer takes (filamentOk: the filament has a bed temperature for it)."""
    try:
        model = st.system("machine", st.flat("machine", machine).get("printer_model") or "")
    except SliceError:
        model = {}
    no = {x.strip() for x in str(model.get("not_support_bed_type") or "").split(";")}
    out = []
    for name, (_n, pre) in K.PLATE_TYPES.items():
        if name in no:
            continue
        ok = True
        if filament_config is not None and pre + "_temp" in filament_config:
            t = filament_config[pre + "_temp"]
            t = t[0] if isinstance(t, list) and t else t
            ok = str(t) not in ("0", "")
        out.append({"value": name, "label": K.PLATE_LABELS.get(name, name), "filamentOk": ok, "default": name == model.get("default_bed_type")})
    return out


@dataclass
class Base:
    """The chosen presets of a print with their full settings. `value(key)` = the preset's value (the slicer's default when
    no preset names the key); `sources` tells where each choice came from."""
    machine: str
    process: str
    filament: str
    plateType: str
    sources: dict
    config: dict = field(repr=False)                      # machine + process + filament settings in one dict
    parts: dict = field(repr=False)                       # {"machine" | "process" | "filament": its own flattened settings}
    parents: dict = field(default_factory=dict)           # {kind: system preset it stands on ("" = none)}
    system: dict = field(default_factory=dict, repr=False)   # {kind: flattened system parent}
    notes: list = field(default_factory=list)
    version: str = ""
    store: Store | None = field(default=None, repr=False)

    def value(self, key):
        if key in self.config:
            return self.config[key]
        return K.KEYS[key]["default"] if key in K.KEYS else None

    def scalar(self, key):
        v = self.value(key)
        return (v[0] if v else None) if isinstance(v, list) else v

    def filaments(self, material=None):
        """[(name, is_user)] of the filaments that fit the printer; `material` ("PETG") = only of that type."""
        out = self.store.names("filament", self.machine)
        if material is None:
            return out
        return [(n, u) for n, u in out if filament_type(self.store, n).upper() == str(material).upper()]

    def processes(self):
        """[(name, is_user)] of the process presets that fit the printer."""
        return self.store.names("process", self.machine)


def filament_type(st, name):
    v = st.flat("filament", name).get("filament_type")
    return str((v[0] if v else "") if isinstance(v, list) else v or "")


def resolve_base(project: dict, printer: dict | None = None, switch: dict | None = None) -> Base:
    """The presets a print starts from. For each of machine / process / filament / plate type the first that exists and
    fits the printer: project (`print.slicing`) > `switch` (a rule's choice) > this computer's preference > last used in
    the slicer > the printer's default. A named choice that can't be used is skipped with a note."""
    from ..printing import printer_of
    with _LOCK:
        st = store()
        sl = (project.get("print") or {}).get("slicing") or {}
        pref, last = prefs.load(), last_used(st.inst)
        switch = switch or {}
        notes, src = [], {}
        cands = machines_for(st, printer or printer_of(project))

        def choose(kind, fits, default, label):
            for v, s in ((sl.get(kind), "project"), (switch.get(kind), "rule"), (pref.get(kind), "preference"), (last.get(kind), "last used")):
                if not v or not isinstance(v, str):
                    continue
                if fits(v):
                    src[kind] = s
                    return v
                if s in ("project", "rule"):
                    notes.append(f"{label} '{v}' is not available for this printer: another one is used")
                elif s == "preference":
                    notes.append(f"Your default {label.lower()} does not fit this printer: another one is used")
            src[kind] = "printer default"
            return default()
        machine = choose("machine", lambda v: v in cands, lambda: next((c for c in cands if not st.is_user("machine", c)), cands[0]), "Printer preset")
        mflat = st.flat("machine", machine)

        def first(kind, *names):
            for n in names:
                if n and st.compatible(kind, n, machine):
                    return n
            ns = st.names(kind, machine)
            if not ns:
                raise SliceError(f"Bambu Studio has no {kind} preset for {machine}")
            return next((n for n, u in ns if not u), ns[0][0])
        process = choose("process", lambda v: st.compatible("process", v, machine), lambda: first("process", mflat.get("default_print_profile")), "Process preset")
        dfp = mflat.get("default_filament_profile")
        filament = choose("filament", lambda v: st.compatible("filament", v, machine),
                          lambda: first("filament", *(dfp if isinstance(dfp, list) else [dfp])), "Filament preset")
        parts = {"machine": mflat, "process": st.flat("process", process), "filament": st.flat("filament", filament)}
        plates = plate_types(st, machine, parts["filament"])
        ok = [p["value"] for p in plates]
        plate = choose("plateType", lambda v: v in ok, lambda: next((p["value"] for p in plates if p["default"]), ok[0] if ok else "Textured PEI Plate"), "Plate type")
        if any(p["value"] == plate and not p["filamentOk"] for p in plates):
            notes.append(f"The filament has no bed temperature for the {K.PLATE_LABELS.get(plate, plate)}: choose another plate type")
        parents = {k: st.parent_of(k, n) for k, n in (("machine", machine), ("process", process), ("filament", filament))}
        system = {k: ({q: v for q, v in st.system(k, p).items() if q not in _META} if p else {}) for k, p in parents.items()}
        cfg = {}
        for k in KINDS:
            cfg.update({q: v for q, v in parts[k].items() if not q.startswith("compatible_")})
        if st.unreadable:
            notes.append(f"{st.unreadable} of your preset files could not be read")
        return Base(machine, process, filament, plate, src, cfg, parts, parents, system, notes, st.inst["version"], st)


def listing(project: dict) -> dict:
    """What the preset pickers show (GET / POST /api/slicing/presets)."""
    from ..printing import printer_of
    base = resolve_base(project)      # the lists are built without the lock: a slow first read must not hold up a slice
    st = base.store

    def rows(kind):
        out = []
        for n, u in st.names(kind, base.machine):
            r = {"name": n, "user": u}
            if kind == "filament":
                r["material"] = filament_type(st, n)
            else:
                r["layerHeight"] = st.flat(kind, n).get("layer_height")
            out.append(r)
        return out
    return {"available": True, "message": "", "version": base.version,
            "machines": [{"name": n, "user": st.is_user("machine", n)} for n in machines_for(st, printer_of(project))],
            "processes": rows("process"), "filaments": rows("filament"),
            "plateTypes": plate_types(st, base.machine, base.parts["filament"]),
            "base": {"machine": base.machine, "process": base.process, "filament": base.filament, "plateType": base.plateType,
                     "sources": base.sources},
            "lastUsed": {k: v for k, v in last_used(st.inst).items() if k != "version"},
            "prefs": prefs.load(), "notes": base.notes}


def warm_up():
    """Read the preset lists once in the background (server start), so the first look at them is quick."""
    try:
        listing({})
        return True
    except Exception:  # noqa: BLE001
        return False
