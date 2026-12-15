"""Linked components, instances and the bill of materials (Stage 5C).

Project format (on top of the Stage 5.0 `components`; every key optional):

    "components": {
      "c1": {"name": "Tray", "source": {"file": "projects/Tray.cadproj.json", "parameters": {"w": "40"}},
             "position": {...}},                          # linked component
      "c2": {"name": "Tray (2)", "instanceOf": "c1", "position": {...}}   # instance: same geometry, own placement
    }

Linked component
- `source.file` is a project file (relative to the repository root like the `import` feature, or absolute). Its
  visible bodies (hidden components / bodies left out; components of the source are placed as in the source) are
  built with `source.parameters` (name -> expression) overriding the source's parameters. The result is cached by
  (content hash of the file and of every file it links, overrides), so an unchanged file is built once per process.
- The bodies are added to the state AFTER the timeline (`finish`, called at the end of `model.rebuild`): no feature
  can target them (read-only), but placements, interference, export, joints and measure see them like any body.
  Body id = `<cid>:<source body id>`, named like the source body, component = `<cid>`, one valid solid each.
- A missing / unreadable / failing source gives the component an error status (`state.comp_status`, payload
  `components[i].status` / `message`) and no bodies; the rest of the model builds as usual.

Instance
- `instanceOf: <cid>` (an in-project or linked component; chains are followed to the first non-instance). After the
  timeline and after the linked bodies are added, every body of the original is copied: id `<instance cid>:<local id>`
  where the local id is the original's body id without its own `<cid>:` prefix, same OCCT shape, same naming tags,
  same `key` (so the mesh, the volume statistics and the client's mesh cache are shared), `comp` = the instance.
  Editing the original updates all instances. An instance whose original is missing / is itself part of a cycle gets an
  error status.

Bill of materials (`bom`): one row per original component (and per body outside any component), `count` = 1 + its
instances, volume / mass of ONE unit (density from MATERIALS: component `material`, else the source's material, else the
project's), `totalMass`, source file. CSV via `bom_csv`.

Break link (`break_link`): copies the current bodies of a linked component into BREP files under `imports/` and
replaces the link by `import` features owned by the component (instances keep working: they now copy those bodies).
"""
from __future__ import annotations

import hashlib
import json
from collections import OrderedDict
from pathlib import Path

from ..core import assembly
from ..core.analysis import MATERIALS, _solid_volume

ROOT = Path(__file__).resolve().parents[2]

_BUILDS: "OrderedDict[str, dict]" = OrderedDict()
_BUILDS_MAX = 24
BUILD_COUNT = {"n": 0}      # number of source builds performed (tests: instances share one build)
_STACK: list = []            # source files being built (circular links)


class LinkedError(Exception):
    """A linked component's source can't be used (message shown on the component)."""


# --------------------------------------------------------------------------- paths / keys

def resolve_path(file) -> Path:
    p = Path(str(file))
    return p if p.is_absolute() else ROOT / p


def derived(comps) -> dict:
    """{cid: component} of the components that are linked or instances."""
    return {cid: c for cid, c in comps.items() if c.get("source") or c.get("instanceOf")}


def _read_project(path: Path):
    if not path.exists():
        raise LinkedError(f"Source file not found: {path.name}")
    try:
        raw = path.read_bytes()
        data = json.loads(raw.decode("utf-8"))
    except Exception as exc:  # noqa: BLE001
        raise LinkedError(f"Source file can't be read: {path.name} ({exc.__class__.__name__})") from exc
    if not isinstance(data, dict) or not isinstance(data.get("features", []), list):
        raise LinkedError(f"Source file is not a project: {path.name}")
    return raw, data


def _overrides(src) -> dict:
    ov = src.get("parameters") if isinstance(src, dict) else None
    return {str(k): str(v) for k, v in ov.items()} if isinstance(ov, dict) else {}


def source_key(file, overrides=None, _stack=()) -> str:
    """Cache key: sha1 over the file's bytes, the overrides and the keys of everything it links."""
    path = resolve_path(file)
    h = hashlib.sha1()
    try:
        raw, data = _read_project(path)
    except LinkedError as exc:
        return "err:" + hashlib.sha1(str(exc).encode()).hexdigest()
    h.update(raw)
    h.update(json.dumps(overrides or {}, sort_keys=True).encode())
    if str(path) in _stack:
        return h.hexdigest()
    for cid, c in sorted(assembly.components_of(data).items()):
        if isinstance(c.get("source"), dict) and c["source"].get("file"):
            h.update(cid.encode())
            h.update(source_key(c["source"]["file"], _overrides(c["source"]), _stack + (str(path),)).encode())
    return h.hexdigest()


def linked_files(project, _seen=None) -> list:
    """Every file the project's linked components read (recursively), as absolute Paths (live-link watcher)."""
    seen = _seen if _seen is not None else set()
    out = []
    for c in assembly.components_of(project).values():
        src = c.get("source")
        if not (isinstance(src, dict) and src.get("file")):
            continue
        p = resolve_path(src["file"])
        if p in seen:
            continue
        seen.add(p)
        out.append(p)
        try:
            _raw, data = _read_project(p)
        except LinkedError:
            continue
        out.extend(linked_files(data, seen))
    return out


# --------------------------------------------------------------------------- building a source

def build_source(file, overrides=None) -> dict:
    """The visible bodies of the project `file` as {key, material, name, bodies: [{id, name, shape, naming, color}],
    warnings: [...]}. Cached; raises LinkedError."""
    from .. import model
    path = resolve_path(file)
    overrides = overrides or {}
    key = source_key(file, overrides)
    hit = _BUILDS.get(key)
    if hit is not None:
        _BUILDS.move_to_end(key)
        return hit
    if str(path) in _STACK:
        raise LinkedError(f"Circular link: {path.name} links itself")
    _raw, data = _read_project(path)
    warnings = []
    if overrides:
        params = data.setdefault("parameters", {})
        for k, v in overrides.items():
            if k not in params:
                warnings.append(f"Source has no parameter '{k}'")
            old = params.get(k)
            params[k] = {**old, "expr": v} if isinstance(old, dict) else {"expr": v}
    _STACK.append(str(path))
    try:
        state, statuses, values, perrs = model.rebuild(data)
    finally:
        _STACK.pop()
    BUILD_COUNT["n"] += 1
    nerr = sum(1 for s in statuses if s.get("status") == "error")
    if nerr:
        first = next(s for s in statuses if s.get("status") == "error")
        warnings.append(f"{nerr} feature{'s' if nerr > 1 else ''} of the source failed ({first.get('message', 'error')})")
    if perrs:
        warnings.append("Source parameters have errors")
    for ccid, cs in (getattr(state, "comp_status", {}) or {}).items():   # a part linked by the source itself
        if cs.get("status") == "error":
            warnings.append(f"Source component {ccid}: {cs['message']}")
    comps = assembly.components_of(data)
    appearance = data.get("bodies", {}) if isinstance(data.get("bodies"), dict) else {}
    bmap = assembly.body_components(data, state) if comps else {}
    try:
        mats = assembly.placements(data, values, state) if comps else {}
    except Exception:  # noqa: BLE001
        mats = {}
    bodies = []
    for b in state.bodies:
        ap = appearance.get(b["id"], {})
        cid = bmap.get(b["id"])
        if ap.get("visible", True) is False or (cid and comps.get(cid, {}).get("visible", True) is False):
            continue
        shape, naming = b["shape"], b.get("naming")
        M = mats.get(cid) if cid else None
        if M is not None and not assembly.is_identity(M):
            from ..core import naming as nm
            tags = nm.body_tags(b)
            shape = assembly.placed_shape(shape, M)
            naming = (shape, tags) if tags is not None else None
        bodies.append({"id": b["id"], "name": ap.get("name") or b["name"], "shape": shape, "naming": naming,
                       "color": ap.get("color")})
    if not bodies:
        warnings.append("Source has no visible bodies")
    out = {"key": key, "file": str(file), "name": data.get("name") or path.stem, "bodies": bodies, "warnings": warnings,
           "material": data.get("material", "PLA")}
    _BUILDS[key] = out
    while len(_BUILDS) > _BUILDS_MAX:
        _BUILDS.popitem(last=False)
    return out


def _linked_body(cid, sb, src):
    b = {"id": f"{cid}:{sb['id']}", "name": sb["name"], "shape": sb["shape"], "key": f"lk:{src['key'][:20]}:{sb['id']}",
         "comp": cid, "linked": True, "local": sb["id"]}
    if sb.get("naming") is not None:
        b["naming"] = sb["naming"]
    if sb.get("color"):
        b["color"] = sb["color"]
    return b


def root_of(comps, cid):
    """The original component an instance chain ends at (cid itself when it is no instance); None on a cycle / dangling."""
    seen = set()
    cur = cid
    while comps.get(cur, {}).get("instanceOf"):
        if cur in seen:
            return None
        seen.add(cur)
        cur = str(comps[cur]["instanceOf"])
        if cur not in comps:
            return None
    return cur


def finish(project, state, values, asm):
    """End of `rebuild()`: add the bodies of linked components and instances (see the module docstring)."""
    comps = asm.comps
    status = {}
    for cid, c in comps.items():
        src = c.get("source")
        if c.get("instanceOf") or not isinstance(src, dict):
            continue
        if not src.get("file"):
            status[cid] = {"status": "error", "message": "Linked component has no source file"}
            continue
        try:
            built = build_source(src["file"], _overrides(src))
        except LinkedError as exc:
            status[cid] = {"status": "error", "message": str(exc)}
            continue
        except Exception as exc:  # noqa: BLE001
            status[cid] = {"status": "error", "message": f"Source failed: {exc.__class__.__name__}: {str(exc)[:120]}"}
            continue
        for sb in built["bodies"]:
            state.bodies.append(_linked_body(cid, sb, built))
        if built["warnings"]:
            status[cid] = {"status": "warning", "message": "; ".join(built["warnings"])}
    # instances: copies of the original's bodies (snapshot after the linked bodies were added)
    snap = {}
    for cid, c in comps.items():
        if not c.get("instanceOf"):
            continue
        root = root_of(comps, cid)
        if root is None:
            status[cid] = {"status": "error", "message": "Instance of a missing or circular component"}
            continue
        if root not in snap:
            snap[root] = [b for b in state.bodies if assembly.comp_of(asm, b) == root and not b.get("inst")]
        rst = status.get(root)
        if rst and rst["status"] == "error":
            status[cid] = {"status": "error", "message": "Original has no geometry: " + rst["message"]}
            continue
        existing = {b["id"] for b in state.bodies}
        for ob in snap[root]:
            local = ob["id"][len(root) + 1:] if ob["id"].startswith(root + ":") else ob["id"]
            bid = f"{cid}:{local}"
            if bid in existing:
                continue
            nb = dict(ob)
            nb.update({"id": bid, "comp": cid, "inst": root, "local": local, "origId": ob["id"]})
            nb.pop("linked", None)
            state.bodies.append(nb)
        if not snap[root]:
            status[cid] = {"status": "warning", "message": "The original has no bodies yet"}
    state.comp_status = status


# --------------------------------------------------------------------------- bill of materials

def _material(project, comps, cid, built_cache):
    c = comps.get(cid, {}) if cid else {}
    if c.get("material"):
        return str(c["material"])
    src = c.get("source")
    if isinstance(src, dict) and src.get("file"):
        try:
            return build_source(src["file"], _overrides(src))["material"]
        except Exception:  # noqa: BLE001
            pass
    return project.get("material", "PLA")


def bom(project, state=None, values=None) -> dict:
    """{rows: [{component, name, count, material, volume, mass, totalMass, source, status?, bodies}], totals}."""
    from .. import model
    if state is None:
        state, _st, values, _e = model.rebuild(project)
    comps = assembly.components_of(project)
    asm = assembly.Assembly(project, values or {}) if comps else None
    appearance = project.get("bodies", {})
    inst = {}
    for cid in comps:
        if comps[cid].get("instanceOf"):
            r = root_of(comps, cid)
            if r:
                inst.setdefault(r, []).append(cid)
    status = getattr(state, "comp_status", {}) or {}
    rows = []
    for cid, c in comps.items():
        if c.get("instanceOf"):
            continue
        bs = [b for b in state.bodies if assembly.comp_of(asm, b) == cid]
        mat = _material(project, comps, cid, None)
        dens = MATERIALS.get(mat, 1.24)
        vol = sum(_solid_volume(b["shape"]) for b in bs)
        src = c.get("source") if isinstance(c.get("source"), dict) else {}
        row = {"component": cid, "name": c.get("name") or cid, "count": 1 + len(inst.get(cid, [])), "material": mat,
               "volume": round(vol, 3), "mass": round(vol / 1000.0 * dens, 3), "source": src.get("file") or "",
               "bodies": len(bs), "instances": inst.get(cid, [])}
        if cid in status:
            row["status"] = status[cid]["status"]
            row["message"] = status[cid]["message"]
        rows.append(row)
    dens = MATERIALS.get(project.get("material", "PLA"), 1.24)
    for b in state.bodies:
        if assembly.comp_of(asm, b):
            continue
        vol = _solid_volume(b["shape"])
        ap = appearance.get(b["id"], {})
        rows.append({"component": "", "name": ap.get("name") or b["name"], "count": 1, "material": project.get("material", "PLA"),
                     "volume": round(vol, 3), "mass": round(vol / 1000.0 * dens, 3), "source": "", "bodies": 1, "instances": [],
                     "bodyId": b["id"]})
    for r in rows:
        r["totalMass"] = round(r["mass"] * r["count"], 3)
    return {"rows": rows, "totals": {"count": sum(r["count"] for r in rows), "mass": round(sum(r["totalMass"] for r in rows), 3),
                                     "volume": round(sum(r["volume"] * r["count"] for r in rows), 3)}}


def bom_csv(data) -> str:
    def q(v):
        s = str(v)
        return '"' + s.replace('"', '""') + '"' if any(ch in s for ch in ',"\n') else s
    lines = ["Component,Count,Material,Volume (mm3),Mass each (g),Total mass (g),Source"]
    for r in data["rows"]:
        lines.append(",".join(q(x) for x in (r["name"], r["count"], r["material"], r["volume"], r["mass"], r["totalMass"], r["source"])))
    t = data["totals"]
    lines.append(",".join(q(x) for x in ("Total", t["count"], "", t["volume"], "", t["mass"], "")))
    return "\r\n".join(lines) + "\r\n"


# --------------------------------------------------------------------------- break link

def break_link(project, cid, name_hint=None) -> dict:
    """A copy of `project` where linked component `cid` no longer has a source: its current bodies are written as
    BREP files into `imports/` and added as `import` features of the component."""
    from .. import model
    out = json.loads(json.dumps(project))
    comps = assembly.components_of(out)
    c = comps.get(cid)
    if c is None:
        raise ValueError(f"Component '{cid}' not found")
    src = c.get("source")
    if not (isinstance(src, dict) and src.get("file")):
        raise ValueError(f"Component '{cid}' is not linked")
    built = build_source(src["file"], _overrides(src))
    if not built["bodies"]:
        raise ValueError("The linked source has no bodies to copy")
    imp = ROOT / "imports"
    imp.mkdir(exist_ok=True)
    stem = "".join(ch for ch in Path(str(src["file"])).name.split(".")[0] if ch.isalnum() or ch in "-_") or "linked"
    feats = out.setdefault("features", [])
    used = {f.get("id") for f in feats}
    ids = []
    for sb in built["bodies"]:
        fname = f"linked_{stem}_{built['key'][:8]}_{''.join(ch for ch in sb['id'] if ch.isalnum()) or 'b'}.brep"
        sb["shape"].exportBrep(str(imp / fname))
        k = 1
        while f"{cid}_imp{k}" in used:
            k += 1
        fid = f"{cid}_imp{k}"
        used.add(fid)
        feats.append({"id": fid, "name": sb["name"], "type": "import", "file": f"imports/{fname}", "component": cid})
        ids.append(fid)
    del c["source"]
    c["bodies"] = ids
    return out
