"""3MF project files for Bambu Studio: the print layout (cad/printing.py) with presets and settings inside.

Files: `3D/3dmodel.model` (one mesh per part; one object per print item, built from its parts), `Metadata/project_settings.config`
(the whole flattened configuration, JSON) and `Metadata/model_settings.config` (names, per-object / per-part settings, which
object is on which plate). The slicer only reads the settings when the model's Application metadata is "BambuStudio-<version>".

Parts that print in place are ONE object with several parts: their gaps can't change when the user arranges the plate. Values
of level "object" (keys.py) go to the object, level "part" to the part.

Positions: our layout is centred on the PRINT tab's bed. The slicer's plate may be wider (two nozzles): everything is put
around the plate centre when it stays inside the area every nozzle reaches, else our bed is laid on the first nozzle's area.
Extra plates: our plates are a row along +X, the slicer's a grid with 1/5 plate gaps (`plate_origin`).
"""
from __future__ import annotations

import hashlib
import json
import math
import os
import re
import zipfile
from pathlib import Path

import numpy as np

from . import keys as K, settings as S

_CT = ('<?xml version="1.0" encoding="UTF-8"?>\n<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">\n'
       ' <Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>\n'
       ' <Default Extension="model" ContentType="application/vnd.ms-package.3dmanufacturing-3dmodel+xml"/>\n'
       ' <Default Extension="config" ContentType="text/xml"/>\n</Types>\n')
_RELS = ('<?xml version="1.0" encoding="UTF-8"?>\n<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">\n'
         ' <Relationship Target="/3D/3dmodel.model" Id="rel-1" Type="http://schemas.microsoft.com/3dmanufacturing/2013/01/3dmodel"/>\n</Relationships>\n')
PLATE_GAP = 0.2       # gap between the slicer's plates, as a fraction of the plate


def esc(s) -> str:
    s = "".join(c for c in str(s) if c >= " " or c in "\t\n")
    return s.replace("&", "&amp;").replace('"', "&quot;").replace("<", "&lt;").replace(">", "&gt;").replace("\n", " ")


def _area(v):
    """[x0, y0, x1, y1] of an area setting (list of "XxY" points, or one comma separated text)."""
    pts = v if isinstance(v, list) else str(v or "").split(",")
    xy = [tuple(float(c) for c in re.split(r"[x,]", p.strip())[:2]) for p in pts if "x" in str(p)]
    if len(xy) < 3:
        return None
    a = np.array(xy)
    return [float(x) for x in (*a.min(0), *a.max(0))]


def plate_areas(cfg: dict, bed) -> tuple:
    """(plate rectangle, [rectangle per nozzle]) of the printer preset; the PRINT tab's bed when it has none."""
    whole = _area(cfg.get("printable_area")) or [0.0, 0.0, float(bed[0]), float(bed[1])]
    per = cfg.get("extruder_printable_area")
    per = [a for a in (_area(x) for x in (per if isinstance(per, list) else [])) if a]
    return whole, per or [whole]


def plate_origin(k: int, count: int, w: float, d: float) -> tuple:
    """Lower left corner of plate k: a grid of ceil-ish sqrt(count) columns, rows going down (-Y)."""
    r = math.sqrt(count)
    cols = int(round(r)) + (1 if r > round(r) else 0)
    return (k % cols) * w * (1 + PLATE_GAP), -(k // cols) * d * (1 + PLATE_GAP)


# the fins are two lines wide: walls only, closed at the foot
FIN_SETTINGS = {"wall_loops": "3", "sparse_infill_density": "0%", "top_shell_layers": "2", "bottom_shell_layers": "3", "ironing_type": "no ironing"}


def print_items(project, state, bodies=None, tol=0.01, ang=0.1, layers=None):
    """(items, layout): items = [{"name", "plate", "parts": [{"id", "body", "name", "V" (layout mm, on its plate), "T"}], "fins"?: {"V", "T",
    "blockers", "enforcers": (V, T), "bridges": [((V, T), degrees)]}}]. `layers`: layer heights the fins are made for (cad/fins.py)."""
    from .. import fins, printing
    sel = printing.print_occurrences(project, state, bodies)
    if not sel:
        raise ValueError("No visible bodies to print")
    meshes = {}
    for o in sel:
        if o["body"] not in meshes:
            meshes[o["body"]] = printing.body_mesh(o["shape"], tol, ang)
    fp = fins.plan(project, state, layers)
    lay = printing.layout(project, state, meshes, fp)
    at = fins.placed(fp, lay)
    step = lay["bed"][0] + lay["plateGap"]
    items, groups = [], {}
    gname = {g["id"]: " + ".join(g["names"].get(m, m) for m in g["members"]) for g in lay.get("inPlace", [])}
    for o in sel:
        e = lay["bodies"].get(o["id"])
        if e is None:
            continue
        M = np.array(e["m"]).reshape(4, 4)
        V, T = meshes[o["body"]]
        V = V @ M[:3, :3].T + M[:3, 3] - np.array([e["plate"] * step, 0.0, 0.0])
        part = {"id": o["id"], "body": o["body"], "name": o["name"], "V": V, "T": T}
        g = e.get("inPlace")
        if g is not None and g in groups:
            groups[g]["parts"].append(part)
            continue
        it = {"name": gname.get(g, o["name"]) if g is not None else o["name"], "plate": e["plate"], "parts": [part]}
        if g is not None:
            groups[g] = it
        key = g if g is not None else o["id"]
        if key in at:
            f, d = fp["items"][key], at[key] - np.array([e["plate"] * step, 0.0, 0.0])
            it["fins"] = {"V": f["V"] + d, "T": f["F"], "blockers": _moved(fins._join(f["blockers"]), d), "enforcers": _moved(fins._join(f["enforcers"]), d),
                          "bridges": [(_moved(m, d), deg) for m, deg in f["bridges"]]}
        items.append(it)
    return items, lay


def _moved(mesh, d):
    return mesh[0] + d, mesh[1]


def _extras(it, supports, manual):
    """What travels with the parts of an item: [(name, subtype, V, T, settings)]: the fins, the only places where the slicer adds supports of
    its own (or, when the user wants them automatic, the places where it must not), and the direction of the bridge lines over fins where the slicer could choose another one."""
    f = it.get("fins")
    if f is None:
        return []
    out = [("Break-away fins", "normal_part", f["V"], f["T"], FIN_SETTINGS)]
    if supports and not manual and len(f["blockers"][1]):
        out.append(("No supports at the fins", "support_blocker", *f["blockers"], {}))
    if supports and manual and len(f["enforcers"][1]):
        out.append(("Supports where no fin fits", "support_enforcer", *f["enforcers"], {}))
    out += [("Lines across the fins", "modifier_part", *m, {"bridge_angle": f"{deg if deg > 0.5 else 180:.1f}"}) for m, deg in f["bridges"]]
    return out


def _solids(it):
    """Everything of an item that is printed."""
    return it["parts"] + ([it["fins"]] if "fins" in it else [])


def build(items, lay, r: S.Resolved) -> tuple:
    """(files {name in the zip: text}, info) of the project file. info: {config, expected, objects: [{name, plate, settings,
    parts: [{id, name, settings}]}], shift, plates}."""
    cfg = S.config_of(r)
    bed = lay["bed"]
    whole, per = plate_areas(cfg, bed)
    pw, pd = whole[2] - whole[0], whole[3] - whole[1]
    every = [max(a[0] for a in per), max(a[1] for a in per), min(a[2] for a in per), min(a[3] for a in per)]
    lo = np.min([p["V"].min(0) for it in items for p in _solids(it)], axis=0)
    hi = np.max([p["V"].max(0) for it in items for p in _solids(it)], axis=0)
    c = np.array([(whole[0] + whole[2]) / 2, (whole[1] + whole[3]) / 2])
    if lo[0] + c[0] < every[0] - 1e-6 or hi[0] + c[0] > every[2] + 1e-6:       # too wide for all nozzles: the first one's area
        c[0] = (per[0][0] + per[0][2]) / 2
    count = max(1, lay["plates"])
    mod = ['<?xml version="1.0" encoding="UTF-8"?>\n<model unit="millimeter" xml:lang="en-US" '
           'xmlns="http://schemas.microsoft.com/3dmanufacturing/core/2015/02" xmlns:BambuStudio="http://schemas.bambulab.com/package/2021">\n'
           f' <metadata name="Application">BambuStudio-{esc(r.base.version)}</metadata>\n <metadata name="BambuStudio:3mfVersion">1</metadata>\n <resources>\n']
    ms, build_, objs = ['<?xml version="1.0" encoding="UTF-8"?>\n<config>\n'], [], []
    plates = {k: [] for k in range(count)}
    nid = 0
    for n, it in enumerate(items, 1):
        lo, hi = np.min([p["V"].min(0) for p in _solids(it)], axis=0), np.max([p["V"].max(0) for p in _solids(it)], axis=0)
        mid = (lo + hi) / 2
        own, comps, pinfo, pxml = {}, [], [], []

        def mesh(V, T):
            V = np.asarray(V - mid, float)
            mod.append(f'  <object id="{nid}" type="model">\n   <mesh>\n    <vertices>\n')
            mod.append(('     <vertex x="%.5f" y="%.5f" z="%.5f"/>\n' * len(V)) % tuple(V.ravel().tolist()))
            mod.append("    </vertices>\n    <triangles>\n")
            mod.append(('     <triangle v1="%d" v2="%d" v3="%d"/>\n' * len(T)) % tuple(np.asarray(T).ravel().tolist()))
            mod.append("    </triangles>\n   </mesh>\n  </object>\n")
            comps.append(f'    <component objectid="{nid}" transform="1 0 0 0 1 0 0 0 1 0 0 0"/>\n')

        def part(name, sub, settings):
            pxml.append(f'  <part id="{nid}" subtype="{sub}">\n   <metadata key="name" value="{esc(name)}"/>\n'
                        '   <metadata key="matrix" value="1 0 0 0 0 1 0 0 0 0 1 0 0 0 0 1"/>\n   <metadata key="extruder" value="1"/>\n'
                        + "".join(f'   <metadata key="{esc(k)}" value="{esc(v)}"/>\n' for k, v in settings.items()) + "  </part>\n")
        for p in it["parts"]:
            nid += 1
            mesh(p["V"], p["T"])
            mine, single = {}, len(it["parts"]) == 1
            for key, v in S.body_values(r, p["id"], p["body"]).items():
                if single or K.spec_of(key, r.base.config)["level"] == "object":
                    own.setdefault(key, v)
                else:
                    mine[key] = v
            pinfo.append({"id": p["id"], "name": p["name"], "settings": mine})
            part(p["name"], "normal_part", mine)
        def value(key):
            return str(own.get(key, cfg.get(key)))
        for name, sub, V, T, sett in _extras(it, value("enable_support") in ("1", "true"), "manual" in value("support_type")):
            nid += 1
            mesh(V, T)
            part(name, sub, sett)
            pinfo.append({"id": it["parts"][0]["id"], "name": name, "settings": dict(sett), "extra": sub})
        nid += 1
        ox, oy = plate_origin(it["plate"], count, pw, pd)
        t = [mid[0] + c[0] + ox, mid[1] + c[1] + oy, mid[2]]
        mod.append(f'  <object id="{nid}" type="model" name="{esc(it["name"])}">\n   <components>\n' + "".join(comps) + "   </components>\n  </object>\n")
        build_.append(f'  <item objectid="{nid}" transform="1 0 0 0 1 0 0 0 1 {t[0]:.5f} {t[1]:.5f} {t[2]:.5f}" printable="1"/>\n')
        ms.append(f' <object id="{nid}">\n  <metadata key="name" value="{esc(it["name"])}"/>\n  <metadata key="extruder" value="1"/>\n'
                  + "".join(f'  <metadata key="{esc(k)}" value="{esc(v)}"/>\n' for k, v in own.items()) + "".join(pxml) + " </object>\n")
        plates[it["plate"]].append((nid, n))
        objs.append({"oid": nid, "name": it["name"], "plate": it["plate"], "settings": own, "parts": pinfo, "at": [round(float(x), 5) for x in t]})
    mod.append(" </resources>\n <build>\n" + "".join(build_) + " </build>\n</model>\n")
    for k in range(count):
        ms.append(f' <plate>\n  <metadata key="plater_id" value="{k + 1}"/>\n  <metadata key="plater_name" value=""/>\n  <metadata key="locked" value="false"/>\n'
                  + "".join(f'  <model_instance>\n   <metadata key="object_id" value="{o}"/>\n   <metadata key="instance_id" value="0"/>\n'
                            f'   <metadata key="identify_id" value="{n}"/>\n  </model_instance>\n' for o, n in plates[k]) + " </plate>\n")
    ms.append("</config>\n")
    files = {"[Content_Types].xml": _CT, "_rels/.rels": _RELS, "3D/3dmodel.model": "".join(mod),
             "Metadata/project_settings.config": json.dumps(cfg, indent=1, ensure_ascii=False), "Metadata/model_settings.config": "".join(ms)}
    info = {"config": cfg, "expected": S.expected(r, cfg), "objects": objs, "shift": [float(x) for x in c], "plates": count,
            "density": _float(cfg.get("filament_density")), "diameter": _float(cfg.get("filament_diameter"))}
    return files, info


def _float(v):
    try:
        return float(v[0] if isinstance(v, list) else v)
    except (TypeError, ValueError, IndexError):
        return None


def content_key(files: dict, version: str = "") -> str:
    h = hashlib.sha1(version.encode())
    for n in sorted(files):
        h.update(n.encode() + b"\0" + files[n].encode("utf-8") + b"\0")
    return h.hexdigest()


def write(path, files: dict) -> str:
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".tmp")
    with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED, compresslevel=1) as z:
        for n, text in files.items():
            z.writestr(n, text)
    os.replace(tmp, path)
    return str(path)
