"""Occurrences: the one place that lists what an export / print contains (Stage 5D).

An *occurrence* is one copy of a body's geometry in the model. Today every body of a state is exactly one
occurrence (id == body id). Linked components / instances (Stage 5C) will add more occurrences of the same
geometry, each with its own placement and an id such as `<cid>:<bodyId>`; they only have to be yielded here
and STEP export, per-component STL / 3MF and the PRINT layout all follow.

Each occurrence is a dict:
  id      unique occurrence id (print layout / print rotation key is `body`)
  body    id of the body whose geometry it is (`print.bodies[body].rot`, appearance)
  name    display name (body name, appearance override)
  cid     component id ("" = root component)
  comp    component name ("" for the root)
  shape   OCCT shape in the COMPONENT frame (unplaced)
  M       4x4 numpy placement component -> assembly (identity for the root)
  color   "#rrggbb" or None (body colour, else component colour)
"""
from __future__ import annotations

import numpy as np

from .core import assembly


def occurrences(project, state, values=None, only=None, hidden="skip"):
    """List occurrences for `state`.

    only    None = every body that is visible (appearance) [and whose component is visible when hidden == "skip"];
            else the body ids / names to take (visibility ignored, as export always did).
    hidden  "skip" drops bodies of hidden components, "keep" ignores component visibility (print)."""
    app = project.get("bodies", {})
    comps = assembly.components_of(project)
    bmap = assembly.body_components(project, state) if comps else {}
    mats = assembly.placements(project, values or {}, state) if comps else {}
    out = []
    for b in state.bodies:
        bid = b["id"]
        cid = bmap.get(bid, "")
        c = comps.get(cid, {}) if cid else {}
        if only is None:
            if app.get(bid, {}).get("visible", True) is False:
                continue
            if hidden == "skip" and c.get("visible", True) is False:
                continue
        elif bid not in only and b["name"] not in only:
            continue
        out.append({
            "id": bid, "body": b.get("origId") or bid,   # 5C: instances share their original's print rotation
             "name": app.get(bid, {}).get("name", b.get("name", bid)),
            "cid": cid, "comp": c.get("name", cid) if cid else "",
            "shape": b["shape"], "M": np.asarray(mats.get(cid, np.eye(4)), float) if cid else np.eye(4),
            "color": app.get(bid, {}).get("color") or c.get("color"),
        })
    return out


def placed(occ):
    """The occurrence's shape in assembly coordinates."""
    return assembly.placed_shape(occ["shape"], occ["M"])


def _rgb(color):
    import cadquery as cq
    try:
        h = str(color).lstrip("#")
        return cq.Color(int(h[0:2], 16) / 255, int(h[2:4], 16) / 255, int(h[4:6], 16) / 255)
    except Exception:
        return None


def build_cq_assembly(occs, name="Assembly"):
    """cq.Assembly: one child per component (name = component name, location = placement), its parts named after the
    bodies. Root-component bodies are direct children. Instances of one component share the component name with a
    numeric suffix added by the caller (name the occurrence group first)."""
    import cadquery as cq
    # every name in a cq.Assembly tree must be unique (a component "Lid" holding a body "Lid" would fail): names
    # that are taken get " (2)", " (3)"...; component names are given out first, so they stay as named
    used = {name}

    def uniq(nm):
        nm = nm or "Part"
        out, k = nm, 2
        while out in used:
            out, k = f"{nm} ({k})", k + 1
        used.add(out)
        return out

    comp_name = {}
    for o in occs:
        key = o.get("group", o["cid"])
        if o["cid"] and key not in comp_name:
            comp_name[key] = uniq(o["comp"])
    root = cq.Assembly(name=name)
    kids = {}
    for o in occs:
        if not o["cid"]:
            root.add(o["shape"], name=uniq(o["name"]), color=_rgb(o["color"]) if o["color"] else None)
            continue
        key = o.get("group", o["cid"])
        if key not in kids:
            kids[key] = (cq.Assembly(name=comp_name[key]), o["M"])
        kids[key][0].add(o["shape"], name=uniq(o["name"]), color=_rgb(o["color"]) if o["color"] else None)
    for sub, M in kids.values():
        root.add(sub, name=sub.name, loc=assembly.to_location(M))
    return root
