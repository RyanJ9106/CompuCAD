"""Several sheets per drawing (Stage 6D): add / delete / rename / reorder sheets, change a sheet's size, copy / move views
between sheets. Pure data edits on a drawing dict (project["drawings"][i]); the model is never touched.

  add_sheet(drawing, size?, orientation?, name?)      new empty sheet (size / orientation / title of the first sheet)
  delete_sheet / rename_sheet / move_sheet(drawing, sid, ...)
  resize_sheet(drawing, sid, size, orientation, bboxes)   views keep their place; one that would fall off the new frame
                                                          is moved just far enough to lie inside it (`bboxes` = sheet-mm
                                                          boxes of the views, from the view results)
  transfer_view(drawing, from_sid, to_sid, vid, copy)     a view moves / is copied together with its whole family (the
                                                          root view and every view derived from it: projected, section,
                                                          detail, isometric) and the annotations attached to those views
Sheet "name" is optional (default "Sheet n").
"""
from __future__ import annotations

import copy as _copy

from . import model as dm


def sheet_of(drawing, sid):
    s = next((x for x in drawing.get("sheets") or [] if x.get("id") == sid), None)
    if s is None:
        raise dm.DrawingError(f"Sheet '{sid}' not found")
    return s


def sheet_name(drawing, sheet):
    sheets = drawing.get("sheets") or []
    k = next((i for i, s in enumerate(sheets) if s is sheet or s.get("id") == sheet.get("id")), 0)
    return sheet.get("name") or f"Sheet {k + 1}"


def add_sheet(drawing, size=None, orientation=None, name=None, index=None):
    sheets = drawing.setdefault("sheets", [])
    first = sheets[0] if sheets else {}
    title = _copy.deepcopy(first.get("title") or dm.DEFAULT_TITLE)
    new = {"id": dm.next_id(sheets, "s"), "size": size or first.get("size") or "A3",
           "orientation": orientation or first.get("orientation") or "landscape", "title": title, "views": [],
           "annotations": []}
    if name:
        new["name"] = name
    if index is None or index >= len(sheets):
        sheets.append(new)
    else:
        sheets.insert(max(0, index), new)
    return new


def delete_sheet(drawing, sid):
    sheets = drawing.get("sheets") or []
    if len(sheets) <= 1:
        raise dm.DrawingError("A drawing needs at least one sheet")
    sheets.remove(sheet_of(drawing, sid))


def rename_sheet(drawing, sid, name):
    s = sheet_of(drawing, sid)
    if name and str(name).strip():
        s["name"] = str(name).strip()
    else:
        s.pop("name", None)
    return s


def move_sheet(drawing, sid, index):
    sheets = drawing.get("sheets") or []
    s = sheet_of(drawing, sid)
    sheets.remove(s)
    sheets.insert(max(0, min(int(index), len(sheets))), s)


# --------------------------------------------------------------------------- resize
def resize_sheet(drawing, sid, size=None, orientation=None, bboxes=None):
    """Change a sheet's size / orientation. Views stay where they are (sheet mm from the bottom left); a view whose box
    (`bboxes[vid]` = [x0, y0, x1, y1], sheet mm) would leave the new frame is shifted into it (its free coordinates; a
    projected view in line with its parent only along the free axis). Returns {vid: new at} of the moved views."""
    s = sheet_of(drawing, sid)
    if size:
        if str(size).upper() not in dm.SHEETS:
            raise dm.DrawingError(f"Unknown sheet size '{size}'")
        s["size"] = str(size).upper()
    if orientation:
        s["orientation"] = orientation
    x0, y0, x1, y1 = dm.frame_rect(s)
    views = dm.views_by_id(s)
    moved = {}
    for v in s.get("views") or []:
        bb = (bboxes or {}).get(v.get("id"))
        if not bb:
            continue
        w, h = bb[2] - bb[0], bb[3] - bb[1]
        dx = dy = 0.0
        if w <= x1 - x0:
            dx = max(x0 - bb[0], 0.0) + min(x1 - bb[2], 0.0)
        else:
            dx = x0 - bb[0]
        if h <= y1 - y0:
            dy = max(y0 - bb[1], 0.0) + min(y1 - bb[3], 0.0)
        else:
            dy = y0 - bb[1]
        if dm.is_aligned(v):
            if v.get("side") in ("right", "left"):
                dy = 0.0
            else:
                dx = 0.0
        if abs(dx) < 1e-9 and abs(dy) < 1e-9:
            continue
        at = list(v.get("at") or dm.at_of(v, views))
        v["at"] = [round(at[0] + dx, 2), round(at[1] + dy, 2)]
        moved[v["id"]] = v["at"]
    return moved


# --------------------------------------------------------------------------- views between sheets
def family(sheet, vid):
    """Ids of the view's root and everything derived from it (file order)."""
    views = dm.views_by_id(sheet)
    if vid not in views:
        raise dm.DrawingError(f"View '{vid}' not found")
    root = dm.root_of(views[vid], views)["id"]
    out, grow = {root}, True
    while grow:
        grow = False
        for v in sheet.get("views") or []:
            if v.get("parent") in out and v["id"] not in out:
                out.add(v["id"])
                grow = True
    return [v["id"] for v in sheet.get("views") or [] if v["id"] in out]


def transfer_view(drawing, from_sid, to_sid, vid, copy=False):
    """Move (or copy) a view with its family and attached annotations to another sheet. Positions (`at`) are kept.
    Ids that exist on the target sheet are renumbered. Returns {"views": {old id: new id}, "annotations": [new ids]}."""
    if from_sid == to_sid:
        raise dm.DrawingError("Pick another sheet")
    src, dst = sheet_of(drawing, from_sid), sheet_of(drawing, to_sid)
    fam = family(src, vid)
    used = {v.get("id") for v in dst.get("views") or []}
    vmap = {old: old for old in fam if old not in used}
    used |= set(vmap)
    for old in fam:
        if old not in vmap:
            k = 1
            while f"v{k}" in used:
                k += 1
            vmap[old] = f"v{k}"
            used.add(vmap[old])
    taken = {a.get("id") for a in dst.get("annotations") or []}
    moved_views = [v for v in src.get("views") or [] if v["id"] in vmap]
    anns = []
    for a in src.get("annotations") or []:
        view = a.get("view") or (a.get("leader") or {}).get("view")
        if view in vmap:
            anns.append(a)
    new_anns = []
    for a in anns:
        b = _copy.deepcopy(a)
        if b.get("view") in vmap:
            b["view"] = vmap[b["view"]]
        if (b.get("leader") or {}).get("view") in vmap:
            b["leader"]["view"] = vmap[b["leader"]["view"]]
        if b.get("id") in taken:
            k = 1
            while f"a{k}" in taken:
                k += 1
            b["id"] = f"a{k}"
        taken.add(b["id"])
        new_anns.append(b)
    for v in moved_views:
        nv = _copy.deepcopy(v)
        nv["id"] = vmap[v["id"]]
        if nv.get("parent") in vmap:
            nv["parent"] = vmap[nv["parent"]]
        dst.setdefault("views", []).append(nv)
    dst.setdefault("annotations", []).extend(new_anns)
    if not copy:
        src["views"] = [v for v in src.get("views") or [] if v["id"] not in vmap]
        gone = {id(a) for a in anns}
        src["annotations"] = [a for a in src.get("annotations") or [] if id(a) not in gone]
    return {"views": vmap, "annotations": [a["id"] for a in new_anns]}
