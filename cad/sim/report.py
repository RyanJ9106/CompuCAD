"""One-page PDF report of a strength check (Stage 7C): colour map picture, the answer, key numbers, the inputs (material,
print settings, supports, loads, mesh, safety target, date) and, when the load case has one, its latest sweep chart.

The PDF goes through the same matplotlib setup as the drawing export (`cad/drawing/export.py` `_rc`: TrueType text
embedded, so the text can be selected / searched). The picture is drawn here with numpy + matplotlib from the
result's boundary mesh (flat-shaded, depth sorted): no OpenGL window, so it also works inside the server and the CLI.
"""
from __future__ import annotations

import datetime
import io
import math
import textwrap

import numpy as np

# colour map as in the viewer (viewer/sim.js): blue -> cyan -> green -> yellow -> red
_STOPS = [(0.0, (0x2f, 0x5b, 0xff)), (0.25, (0x22, 0xc4, 0xe8)), (0.5, (0x3f, 0xd2, 0x5c)), (0.75, (0xf2, 0xd3, 0x3c)), (1.0, (0xe5, 0x34, 0x2b))]
MAPS = {"vm": ("von Mises stress", "MPa"), "sf": ("Safety factor", ""), "dispMag": ("Deflection", "mm"),
        "layer": ("Stress across the layers", "MPa"), "strain": ("Largest strain", "%")}


def colors(t):
    t = np.clip(np.nan_to_num(np.asarray(t, float), nan=1.0), 0, 1)
    xs = [s[0] for s in _STOPS]
    out = np.zeros(t.shape + (3,))
    for c in range(3):
        out[..., c] = np.interp(t, xs, [s[1][c] for s in _STOPS]) / 255.0
    return out


def map_range(result, field):
    sm = result.get("summary") or {}
    v = np.asarray(result["surface"]["fields"][field], float)
    if field == "sf":
        t = float(sm.get("target") or 2.0)
        return 1.0, 1.0 + 4.0 * max(t - 1.0, 0.25), True
    return 0.0, max(float(v.max()), 1e-9), False


def draw_map(ax, result, field="vm", view=(1.0, -1.2, 0.9)):
    """Flat-shaded colour map of the boundary mesh in an isometric-like view, depth sorted."""
    from matplotlib.collections import PolyCollection
    s = result["surface"]
    P = np.asarray(s["p"], float).reshape(-1, 3)
    tri = np.asarray(s["tri"], np.int64).reshape(-1, 3)
    vals = np.asarray(s["fields"][field], float)
    lo, hi, inv = map_range(result, field)
    t = (vals - lo) / (hi - lo)
    if inv:
        t = 1.0 - t
    d = np.asarray(view, float)
    d /= np.linalg.norm(d)
    up = np.array([0.0, 0.0, 1.0])
    r = np.cross(up, d)
    r /= np.linalg.norm(r)
    u = np.cross(d, r)
    c = P.mean(0)
    Q = P - c
    xy = np.stack([Q @ r, Q @ u], 1)
    depth = Q @ d
    A, B, C = (P[tri[:, i]] for i in range(3))
    n = np.cross(B - A, C - A)
    n /= np.maximum(np.linalg.norm(n, axis=1), 1e-12)[:, None]
    facing = n @ d
    keep = facing > -0.02                              # back faces are hidden behind front ones anyway
    order = np.argsort(depth[tri].mean(1)[keep])       # far first
    idx = np.flatnonzero(keep)[order]
    tm = t[tri[idx]].mean(1)
    shade = 0.55 + 0.45 * np.clip(np.abs(n[idx] @ (d * 0.6 + r * 0.3 + u * 0.7)), 0, 1)
    col = colors(tm) * shade[:, None]
    pc = PolyCollection(xy[tri[idx]], facecolors=col, edgecolors=col, linewidths=0.2)
    ax.add_collection(pc)
    ax.set_xlim(xy[:, 0].min(), xy[:, 0].max())
    ax.set_ylim(xy[:, 1].min(), xy[:, 1].max())
    ax.set_aspect("equal")
    ax.axis("off")
    return lo, hi, inv


def draw_colorbar(ax, lo, hi, inv, label, note=""):
    grad = np.linspace(1, 0, 64)[:, None]
    ax.imshow(colors(grad if not inv else 1 - grad), aspect="auto", extent=(0, 1, lo, hi))
    ax.set_xticks([])
    ax.yaxis.tick_right()
    ax.tick_params(labelsize=6.5)
    ax.set_title(label, fontsize=7, loc="left")
    if note:
        ax.set_xlabel(note, fontsize=6)


def _fmt_item(kind, x, ids):
    faces = (x.get("faces") or {}) if isinstance(x.get("faces"), dict) else {}
    items = faces.get("items") or []
    tags = [i.get("tag") for i in items if i.get("tag")]
    where = ", ".join(tags[:3]) + (f" +{len(tags) - 3}" if len(tags) > 3 else "") if tags else (
        "all inner faces" if faces.get("inner") else (f"{len(items)} face(s)" if items else ""))
    val = x.get("value")
    d = x.get("dir")
    s = x.get("kind", kind)
    if kind == "load":
        s = {"gravity": "gravity (own weight)"}.get(s, s)
        if val not in (None, ""):
            s += f" {val}"
        if d:
            s += f" ({d if isinstance(d, str) else 'direction ' + str(d)})"
    return f"{s}" + (f" on {where}" if where else "") + (" [off]" if x.get("suppressed") else "")


def inputs_of(project, sim, result):
    sm = result.get("summary") or {}
    mat = sm.get("material") or {}
    mesh = result.get("mesh") or {}
    pi = sm.get("print") or {}
    rows = []
    rows.append(("Part", ", ".join(map(str, result.get("bodies") or sim.get("bodies") or [])) or "-"))
    rows.append(("Material", f"{mat.get('name', '?')}: E {mat.get('E', 0):g} MPa, strength {mat.get('strength', 0):g} MPa"
                 + (f" ({mat['strengthZ']:g} across layers)" if pi.get("layered") and mat.get("strengthZ") else "")
                 + f", density {mat.get('density', 0):g} g/cm3 [{mat.get('source', 'typical')} values]"))
    if pi.get("layered"):
        ld = ", ".join(f"{x:.2f}" for x in pi.get("layerDir") or [0, 0, 1])
        rows.append(("Printing", f"layers along ({ld}) from {pi.get('layerSource') or 'Z'}; "
                     + (f"{pi.get('infill'):g} % {pi.get('pattern') or ''} infill, {pi.get('walls')} walls" if (pi.get("infill") or 100) < 99.99 else "solid")
                     + (" (approximate)" if pi.get("approximate") else "")))
    for i, x in enumerate(sim.get("supports") or []):
        rows.append(("Support" if i == 0 else "", _fmt_item("support", x, None)))
    for i, x in enumerate(sim.get("loads") or []):
        rows.append(("Load" if i == 0 else "", _fmt_item("load", x, None)))
    rows.append(("Mesh", f"{result.get('level') or mesh.get('level', '?')}: {mesh.get('ne', '?')} elements, {mesh.get('nn', '?')} nodes, "
                 f"element size {mesh.get('h', '?')} mm"))
    rows.append(("Safety target", f"{sm.get('target', 2):g}"))
    return rows


def key_numbers(result):
    sm = result.get("summary") or {}
    out = []
    ms = sm.get("minSafety") or {}
    out.append(("Safety factor at the applied load", "very high" if ms.get("value") is None else f"{ms['value']:.3g}" + (f" ({ms.get('mode')})" if ms.get("mode") else "")))
    ml = sm.get("maxLoad") or {}
    if ml.get("text"):
        out.append(("Load it holds", ml["text"]))
    if ml.get("pressure"):
        out.append(("Pressure it holds", ml["pressure"]["text"]))
    if ml.get("torque"):
        out.append(("Torque it holds", ml["torque"]["text"]))
    out.append(("Maximum stress", f"{sm['maxStress']['value']:.4g} MPa (von Mises)"))
    out.append(("Maximum deflection", f"{sm['maxDeflection']['value']:.4g} mm"))
    if (sm.get("mass") or {}).get("g") is not None:
        out.append(("Mass (solid)", f"{sm['mass']['g']:.4g} g"))
    sn = sm.get("snap")
    if sn:
        out.append(("Root strain", f"{sn['strainPercent']:.2f} % = {sn['percent']:.0f} % of the {100 * sn['allowed']:.1f} % allowed"))
        out.append(("Force to deflect", f"{sn['force']['text']} for {sn['deflection']:.3g} mm"))
    if ms.get("tag"):
        out.append(("Weakest spot", ms["tag"]))
    return out


def sweep_chart(ax, sw):
    pts = [p for p in sw["points"] if not p.get("error")]
    x = [p["value"] for p in pts]
    key = {"sf": "sf", "maxLoad": "maxLoadN", "deflection": "deflection"}.get(sw.get("metric") or "sf", "sf")
    ys = [(p.get("sf") if key == "sf" else (p.get("maxLoad") or {}).get("N") if key == "maxLoadN" else p.get("deflection")) for p in pts]
    ax.plot(x, [y if y is not None else float("nan") for y in ys], "o-", color="#2f5bff", ms=3, lw=1.2)
    if key == "sf" and sw.get("target"):
        ax.axhline(sw["target"], color="#d08a00", ls="--", lw=0.8)
        ax.text(x[0], sw["target"], f" target {sw['target']:g}", fontsize=6, va="bottom", color="#d08a00")
    th = sw.get("threshold")
    if th and key == "sf":
        ax.axvline(th["value"], color="#2a9d4f", lw=0.8)
    ax.set_xlabel(sw["param"], fontsize=7)
    ax.set_ylabel({"sf": "safety factor", "maxLoadN": "max load (N)", "deflection": "deflection (mm)"}[key], fontsize=7)
    ax.tick_params(labelsize=6.5)
    ax.grid(True, lw=0.3, alpha=0.6)


def page(project, sim, result, field=None, sweep=None, when=None):
    """The report page as a matplotlib Figure (A4 portrait)."""
    from matplotlib.figure import Figure
    sm = result.get("summary") or {}
    field = field or ("strain" if sm.get("snap") and "strain" in result["surface"]["fields"] else "sf" if sm.get("burst") else "vm")
    if field not in result["surface"]["fields"]:
        field = "vm"
    when = when or datetime.datetime.now()
    name = sim.get("name") or sim.get("id") or "Load case"
    pname = project.get("name") or "Part"
    LH = 0.0142                                  # line height (figure fraction)
    sw = sweep or ((sim.get("sweeps") or [None])[0])
    sw = sw if sw and sw.get("points") else None
    nums = key_numbers(result)
    rows = [(k, textwrap.wrap(v, 88) or [""]) for k, v in inputs_of(project, sim, result)]
    txt = sm.get("text") or ""
    txt = txt[:1].upper() + txt[1:]
    sum_lines = textwrap.wrap(txt, 95)
    fig = Figure(figsize=(8.27, 11.69), dpi=100)
    fig.patch.set_facecolor("white")
    fig.text(0.07, 0.962, f"Strength check: {name}", fontsize=15, weight="bold", va="center")
    fig.text(0.07, 0.940, f"{pname}  |  {when:%Y-%m-%d %H:%M}  |  estimate (linear, typical material values)", fontsize=7.5,
             color="#555555", va="center")
    verdict = {"ok": ("OK", "#2a9d4f"), "low": ("Below the safety target", "#d08a00"), "fail": ("Breaks", "#d0342c")}.get(sm.get("verdict"), ("", "#333"))
    fig.text(0.93, 0.962, verdict[0], fontsize=11, weight="bold", color=verdict[1], ha="right", va="center")
    y = 0.905
    for line in sum_lines:
        fig.text(0.07, y, line, fontsize=9.5, va="center")
        y -= 0.0155
    top = y - 0.005
    bottom = 0.045 + (0.17 if sw else 0.0)       # footer + sweep area
    text_h = (len(nums) + 1 + sum(len(r[1]) for r in rows) + 1) * LH + 0.04
    pic_h = min(0.40, max(0.22, top - bottom - text_h - 0.02))
    axp = fig.add_axes([0.07, top - pic_h, 0.74, pic_h])
    lo, hi, inv = draw_map(axp, result, field)
    axb = fig.add_axes([0.85, top - pic_h + 0.02, 0.025, pic_h - 0.04])
    mt, unit = MAPS[field]
    draw_colorbar(axb, lo, hi, inv, f"{mt}" + (f" ({unit})" if unit else ""), "red = breaks" if field == "sf" else "")
    y = top - pic_h - 0.006
    fig.text(0.07, y, f"Colour map on the undeformed part: {mt.lower()}", fontsize=6.5, color="#555555", va="center")
    y -= 0.024
    fig.text(0.07, y, "Result", fontsize=9.5, weight="bold", va="center")
    y -= LH * 1.3
    for k, v in nums:
        fig.text(0.07, y, k, fontsize=7.8, color="#444444", va="center")
        fig.text(0.31, y, v, fontsize=7.8, va="center")
        y -= LH
    y -= 0.012
    fig.text(0.07, y, "Inputs", fontsize=9.5, weight="bold", va="center")
    y -= LH * 1.3
    for k, lines in rows:
        fig.text(0.07, y, k, fontsize=7.8, color="#444444", va="center")
        for ln in lines:
            fig.text(0.31, y, ln, fontsize=7.8, va="center")
            y -= LH
    if sw:
        axs = fig.add_axes([0.12, 0.085, 0.38, 0.11])
        sweep_chart(axs, sw)
        fig.text(0.55, 0.19, "Parameter sweep", fontsize=9, weight="bold", va="center")
        for i, ln in enumerate(textwrap.wrap(sw.get("text") or "", 52)):
            fig.text(0.55, 0.165 - 0.0145 * i, ln, fontsize=7.5, va="center")
    fig.text(0.07, 0.022, "Linear static estimate, not a certification. Real printed parts depend on slicer settings, layer adhesion and "
             "temperature. CompuCAD strength check.", fontsize=6, color="#777777", va="center")
    return fig, txt, name


def build_pdf(project, sim, result, field=None, sweep=None, title=None, when=None):
    """PDF bytes (A4 portrait, one page). `result` = a finished run (summary + surface); `sweep` = a stored sweep entry
    (default: the load case's latest)."""
    from ..drawing import export
    with export._rc():
        fig, txt, name = page(project, sim, result, field, sweep, when)
        buf = io.BytesIO()
        fig.savefig(buf, format="pdf", metadata={"Title": title or f"Strength check: {name}", "Creator": "CompuCAD",
                                                 "Subject": txt[:300]})
    return buf.getvalue()


def build_png(project, sim, result, field=None, sweep=None, dpi=110):
    from ..drawing import export
    with export._rc():
        fig, _t, _n = page(project, sim, result, field, sweep)
        buf = io.BytesIO()
        fig.savefig(buf, format="png", dpi=dpi)
    return buf.getvalue()
