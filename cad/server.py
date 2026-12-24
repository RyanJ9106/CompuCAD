"""FastAPI web server: serves the UI, runs rebuilds, watches project files for
external edits (e.g. by a script or another editor) and pushes live reloads over a websocket."""
from __future__ import annotations

import asyncio
import base64
import json
import os
import time
import traceback
from collections import deque
from pathlib import Path

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.gzip import GZipMiddleware
from fastapi.responses import FileResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from . import service
from .service import EXPORTS, PROJECTS, ROOT

WEB = ROOT / "web"
STATE_FILE = ROOT / ".cadstate.json"

app = FastAPI(title="CompuCAD")
# compress big JSON answers (rebuild payloads, drawing views) for remote browsers; level 1 keeps it ~10 ms per MB
app.add_middleware(GZipMiddleware, minimum_size=2048, compresslevel=1)


class Hub:
    def __init__(self):
        self.clients: set[WebSocket] = set()
        self.current: Path | None = None
        self.own_writes: deque = deque(maxlen=50)   # file times of our own saves, noted before the file appears
        self.last_mtime = 0.0
        self.pending: dict[str, asyncio.Future] = {}

    async def broadcast(self, msg):
        dead = []
        for ws in list(self.clients):
            try:
                await ws.send_json(msg)
            except Exception:  # noqa: BLE001
                dead.append(ws)
        for ws in dead:
            self.clients.discard(ws)


hub = Hub()


def _resolve(path: str) -> Path:
    p = Path(path)
    if not p.is_absolute():
        p = ROOT / p
    if not p.name.endswith(".cadproj.json"):
        p = p.with_name(p.name + ".cadproj.json") if not p.suffix else p
    return p


def _rel(p: Path) -> str:
    try:
        return str(p.relative_to(ROOT)).replace("\\", "/")
    except ValueError:
        return str(p)


def _set_current(p: Path):
    hub.current = p
    hub.last_mtime = p.stat().st_mtime if p.exists() else 0
    STATE_FILE.write_text(json.dumps({"current": _rel(p)}), encoding="utf-8")


def _json_default(o):
    """Values json.dumps can't write itself (what FastAPI's encoder would have turned them into)."""
    import numpy as np
    if isinstance(o, np.generic):
        return o.item()
    if isinstance(o, np.ndarray):
        return o.tolist()
    if isinstance(o, (set, frozenset)):
        return list(o)
    if isinstance(o, Path):
        return str(o)
    from fastapi.encoders import jsonable_encoder
    return jsonable_encoder(o)


def json_bytes(obj) -> bytes:
    """The bytes JSONResponse(jsonable_encoder(obj)) would send, written in one json.dumps pass (FastAPI's encoder
    walks every value of a big payload in Python first: 100-250 ms for a large part's rebuild payload)."""
    return json.dumps(obj, ensure_ascii=False, allow_nan=False, indent=None, separators=(",", ":"),
                      default=_json_default).encode("utf-8")


class FastJSON(Response):
    media_type = "application/json"

    def render(self, content) -> bytes:
        return json_bytes(content)


def _guard(fn):
    try:
        out = fn()
        if isinstance(out, (dict, list)):
            return FastJSON(out)
        return out
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001
        return JSONResponse({"error": str(exc), "trace": traceback.format_exc(limit=4)}, status_code=500)


# ------------------------------------------------------------------ engineering tables

@app.get("/api/threads")
def threads():
    """ISO metric thread / clearance-hole table (cad/data/iso_metric.py) for the Hole and Thread dialogs."""
    from .data.iso_metric import table
    return table()


# ------------------------------------------------------------------ project files

@app.get("/api/projects")
def projects():
    return {"projects": service.list_projects(), "current": _rel(hub.current) if hub.current else None}


@app.get("/api/project")
def get_project(path: str | None = None):
    p = _resolve(path) if path else hub.current
    if p is None:
        if STATE_FILE.exists():
            cur = json.loads(STATE_FILE.read_text(encoding="utf-8")).get("current")
            if cur and _resolve(cur).exists():
                p = _resolve(cur)
    if p is None:
        lst = service.list_projects()
        if lst:
            p = _resolve(lst[-1]["path"])
    if p is None:
        p = PROJECTS / "Untitled.cadproj.json"
        service.save_project(p, service.new_project("Untitled"))
    if not p.exists():
        raise HTTPException(404, f"{p} not found")
    _set_current(p)
    return {"path": _rel(p), "project": service.load_project(p)}


class SaveReq(BaseModel):
    path: str | None = None
    project: dict


@app.put("/api/project")
def put_project(req: SaveReq):
    p = _resolve(req.path) if req.path else hub.current
    if p is None:
        raise HTTPException(400, "No path")
    # noted before the file is swapped in: a save the watcher takes for an outside change would reload it over newer edits
    service.save_project(p, req.project, before=hub.own_writes.append)
    _set_current(p)
    return {"path": _rel(p), "saved": time.time()}


class NewReq(BaseModel):
    name: str


@app.post("/api/project/new")
def new_project(req: NewReq):
    safe = "".join(c for c in req.name if c.isalnum() or c in " -_").strip() or "Untitled"
    p = PROJECTS / f"{safe}.cadproj.json"
    k = 2
    while p.exists():
        p = PROJECTS / f"{safe} {k}.cadproj.json"
        k += 1
    proj = service.new_project(safe)
    from .slicing import prefs
    if prefs.load().get("autoSettings"):     # Stage 9: the last choice of the checkbox; existing projects are never touched
        proj["print"] = {"autoSettings": True}
    service.save_project(p, proj)
    _set_current(p)
    hub.last_mtime = p.stat().st_mtime
    return {"path": _rel(p), "project": proj}


# ------------------------------------------------------------------ geometry

class RebuildReq(BaseModel):
    project: dict
    have: list[str] | None = None
    upto: int | None = None
    preview: str | None = None  # id of the feature open in a dialog -> payload["preview"]


@app.post("/api/rebuild")
def api_rebuild(req: RebuildReq):
    return _guard(lambda: service.build_payload(req.project, req.have, req.upto, req.preview))


@app.get("/api/timing")
def api_timing(last: int = 0):
    """Timing log of recent rebuilds (2I): p50 / p95 / max for previews and plain rebuilds, plus the last
    `last` records ({total, rebuild, preview, stats, mesh, ... in ms, preview: feature id})."""
    recs = list(service.TIMINGS)
    return {"summary": service.timing_summary(recs), "records": recs[-last:] if last > 0 else []}


class ProjReq(BaseModel):
    project: dict


@app.post("/api/interference")
def api_interference(req: ProjReq):
    return _guard(lambda: service.interference_payload(req.project))


class CollideReq(BaseModel):
    project: dict
    spec: dict


@app.post("/api/motion/collide")
def api_motion_collide(req: CollideReq):
    """Collision stop (5B): drive joints from pose `from` to `to`, stop before the first contact: {hit, t, pairs, poses, stats}."""
    return _guard(lambda: service.motion_collide(req.project, req.spec))


# ------------------------------------------------------------------ linked components, instances, BOM (5C)

@app.post("/api/bom")
def api_bom(req: ProjReq):
    """Bill of materials of the (unsaved) project the client sends: {rows, totals, csv}."""
    return _guard(lambda: service.bom_payload(req.project))


@app.get("/api/bom")
def api_bom_get(path: str | None = None, format: str = "json"):
    """Bill of materials of a project file (default: the current one); `format=csv` returns the CSV text."""
    def run():
        p = _resolve(path) if path else hub.current
        if p is None or not p.exists():
            raise HTTPException(404, "No project")
        data = service.bom_payload(service.load_project(p))
        return Response(content=data["csv"], media_type="text/csv") if format == "csv" else data
    return _guard(run)


class BreakReq(BaseModel):
    project: dict
    component: str


@app.post("/api/component/break_link")
def api_break_link(req: BreakReq):
    return _guard(lambda: service.break_link_payload(req.project, req.component))


# ------------------------------------------------------------------ parts library (5E, cad/assembly/presets.py)

class LibReq(BaseModel):
    project: dict | None = None
    preset: str | None = None
    drop: dict | None = None
    params: dict | None = None
    opts: dict | None = None
    have: list | None = None
    group: str | None = None
    name: str | None = None
    anchor: str | None = None
    exposed: list | None = None
    category: str | None = None
    description: str | None = None
    size: str | None = None
    hole: dict | None = None


def _lib(fn):
    """Preset errors (can't go there, bad value) are answered with 400 + the message."""
    def run():
        out = fn()
        if isinstance(out, dict) and out.get("presetError"):
            return JSONResponse({"error": out["error"]}, status_code=400)
        return out
    return _guard(run)


@app.get("/api/library")
def api_library():
    """Every preset of library/**/*.preset.json: [{id, name, category, kind, anchor, description, params, file, user}]."""
    return _guard(service.library_list)


@app.post("/api/library/defaults")
def api_library_defaults(req: LibReq):
    """Dialog values for a preset dropped at `drop`: {params, info, preset}."""
    return _lib(lambda: service.library_defaults(req.project, req.preset, req.drop, req.params))


@app.post("/api/library/preview")
def api_library_preview(req: LibReq):
    """Drop preview: meshes of the bodies the insert changes / adds (setPreviewBodies format) + status."""
    return _lib(lambda: service.library_preview(req.project, req.preset, req.drop, req.params, req.opts, req.have))


@app.post("/api/library/insert")
def api_library_insert(req: LibReq):
    """The project with the preset inserted: {project, group, added} (the client saves it as one undo step)."""
    return _lib(lambda: service.library_expand(req.project, req.preset, req.drop, req.params, req.opts))


@app.post("/api/library/remove")
def api_library_remove(req: LibReq):
    """The project without preset group `group` (features, joints, parameters, components it added)."""
    return _lib(lambda: service.library_remove(req.project, req.group))


@app.post("/api/library/save")
def api_library_save(req: LibReq):
    """Save the project as a user part preset (library/user/<name>.preset.json)."""
    return _lib(lambda: service.library_save(req.project, req.name, req.anchor, req.exposed, req.category, req.description))


@app.post("/api/library/size")
def api_library_size(req: LibReq):
    """Parameters of a part preset for an ISO size chosen in the dialog."""
    return _lib(lambda: service.library_size(req.preset, req.size, req.hole))


@app.get("/api/source/params")
def api_source_params(file: str):
    """Parameters of a project file (Linked Parameters dialog)."""
    return _guard(lambda: service.source_params(file))


class SolveReq(BaseModel):
    feature: dict
    parameters: dict | None = None
    plane: dict | None = None
    drag: dict | None = None
    check: list | None = None  # constraint ids to test (Stage 4C conflict check)


@app.post("/api/solve")
def api_solve(req: SolveReq):
    return _guard(lambda: service.solve_payload(req.feature, req.parameters, req.plane, req.drag, req.check))


class SketchProjectReq(BaseModel):
    project: dict
    sketch: str
    sources: list


@app.post("/api/sketch/project")
def api_sketch_project(req: SketchProjectReq):
    return _guard(lambda: service.sketch_project_payload(req.project, req.sketch, req.sources))


class ExportReq(BaseModel):
    project: dict
    format: str = "stl"
    bodies: list[str] | None = None
    tolerance: float = 0.01
    angular: float = 0.1
    name: str | None = None
    split: str | None = None        # "component": one file per component (zipped when several)


@app.post("/api/export")
def api_export(req: ExportReq):
    def run():
        name = req.name or req.project.get("name", "export")
        safe = "".join(c for c in name if c.isalnum() or c in " -_").strip() or "export"
        ext = {"step": "step", "stp": "step"}.get(req.format.lower(), req.format.lower())
        out = EXPORTS / f"{safe}.{ext}"
        written = service.export_bodies(req.project, req.format, out, req.bodies, req.tolerance, req.angular,
                                       split=req.split)
        if len(written) > 1:
            import zipfile
            zp = Path(written[0]).with_name(f"{safe}_components.zip")
            with zipfile.ZipFile(zp, "w", zipfile.ZIP_DEFLATED) as z:
                for w in written:
                    z.write(w, Path(w).name)
            written = [str(zp)]
        data = Path(written[0]).read_bytes()
        return Response(content=data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{Path(written[0]).name}"',
                                 "X-Saved-Path": _rel(Path(written[0]))})
    return _guard(run)


# ------------------------------------------------------------------ 3D printing

class PrintReq(BaseModel):
    project: dict
    bodies: list[str] | None = None
    mode: str | None = None
    normal: list[float] | None = None
    axis: str | None = None
    angle: float = 90.0
    slicer: str | None = None
    dry: bool = False          # write the 3MF but don't open the slicer (tests)


def _print_name(project):
    name = project.get("name", "print")
    return "".join(c for c in name if c.isalnum() or c in " -_").strip() or "print"


@app.post("/api/print/layout")
def api_print_layout(req: PrintReq):
    return _guard(lambda: service.print_layout(req.project))


@app.post("/api/print/fins")
def api_print_fins(req: PrintReq):
    return _guard(lambda: service.print_fins(req.project))


@app.post("/api/print/orient")
def api_print_orient(req: PrintReq):
    return _guard(lambda: service.print_orient(req.project, req.mode or "auto", req.bodies, req.normal, req.axis, req.angle))


@app.post("/api/print/check")
def api_print_check(req: PrintReq):
    return _guard(lambda: service.print_check(req.project, req.bodies))


@app.get("/api/print/slicers")
def api_print_slicers():
    from . import printing
    return {"slicers": printing.find_slicers(), "printers": printing.PRINTERS, "default": printing.DEFAULT_PRINTER,
            "fits": [{"name": n, "expr": e, "comment": c} for n, e, c in printing.FITS]}


@app.post("/api/print/3mf")
def api_print_3mf(req: PrintReq):
    def run():
        out = EXPORTS / "print" / f"{_print_name(req.project)}.3mf"
        r = service.print_3mf(req.project, out, req.bodies)
        data = Path(r["path"]).read_bytes()
        return Response(content=data, media_type="application/octet-stream",
                        headers={"Content-Disposition": f'attachment; filename="{Path(r["path"]).name}"',
                                 "X-Saved-Path": _rel(Path(r["path"])), **_auto_headers(r)})
    return _guard(run)


def _auto_headers(r):
    """Automatic settings of a downloaded 3MF: X-Print-Auto 1 | 0 (0 = plain file, reason in X-Print-Note); absent when off."""
    a = r.get("auto")
    if a is None:
        return {}
    note = "".join(c if " " <= c <= "~" else "?" for c in a["message"])[:400]
    return {"X-Print-Auto": "1" if a["used"] else "0", **({"X-Print-Note": note} if note else {})}


@app.post("/api/print/send")
def api_print_send(req: PrintReq):
    def run():
        from . import printing
        pr = printing.printer_of(req.project)
        if req.slicer:
            pr["slicer"] = req.slicer
        sl = printing.pick_slicer(pr)
        if not sl:
            raise ValueError("No slicer found (Bambu Studio, OrcaSlicer, Creality Print, PrusaSlicer or Cura): "
                             "set its program path in Print setup")
        out = EXPORTS / "print" / f"{_print_name(req.project)}.3mf"
        project = req.project
        if req.slicer:         # the file is made for the slicer it is opened in
            pb = dict(project.get("print") or {})
            pb["printer"] = {**(pb.get("printer") or {}), "slicer": req.slicer}
            project = {**project, "print": pb}
        r = service.print_3mf(project, out, req.bodies)
        if not req.dry and os.environ.get("FORGE_NO_SLICER") != "1":
            printing.launch(sl, str(Path(r["path"]).resolve()))
        res = {"path": _rel(Path(r["path"])), "slicer": sl, "bodies": len(r["layout"]["bodies"])}
        if r.get("auto"):
            res["auto"] = r["auto"]      # automatic settings: {used, message, notes, base?, changed?}
        return res
    return _guard(run)


# ------------------------------------------------------------------ automatic print settings (Stage 9, cad/slicing/)

class SlicingReq(BaseModel):
    project: dict
    bodies: list[str] | None = None
    limit: float | None = None       # time limit s (default FORGE_SLICE_LIMIT / 300)
    peek: bool = False               # only a cached result (status "none" without one); never starts a slice


class SliceJobReq(BaseModel):
    id: str


class CompareReq(BaseModel):
    project: dict
    sim: str | None = None           # load case (default: the first usable one)
    level: str | None = None         # strength mesh level (default draft)
    limit: float | None = None       # time limit per test slice, s


def _slicing(fn):
    """Slicer problems (not installed, preset missing, refused plate) -> 400 {error, sliceError: true}."""
    def run():
        from .slicing import SliceError
        try:
            return fn()
        except SliceError as exc:
            return JSONResponse({"error": str(exc), "sliceError": True}, status_code=400)
    return _guard(run)


@app.get("/api/slicing/presets")
def api_slicing_presets_get(printer: str | None = None, nozzle: float | None = None):
    """Presets for a printer of the PRINT tab (default printer without one); {available: false, message} without a slicer."""
    pr = {k: v for k, v in (("name", printer), ("nozzle", nozzle)) if v}
    return _slicing(lambda: service.slicing_presets({"print": {"printer": pr}}))


@app.post("/api/slicing/presets")
def api_slicing_presets(req: SlicingReq):
    return _slicing(lambda: service.slicing_presets(req.project))


@app.get("/api/slicing/prefs")
def api_slicing_prefs_get():
    from .slicing import prefs
    return _slicing(prefs.load)


@app.post("/api/slicing/prefs")
def api_slicing_prefs(req: dict):
    """Choices kept on this computer: any of {machine, process, filament, plateType, goal, autoSettings}; null removes one."""
    from .slicing import prefs
    return _slicing(lambda: prefs.save(req))


@app.post("/api/slicing/settings")
def api_slicing_settings(req: SlicingReq):
    """The settings payload (contract: cad/slicing/__init__.py)."""
    return _slicing(lambda: service.slicing_settings(req.project))


@app.post("/api/slicing/slice")
def api_slicing_slice(req: SlicingReq):
    """Start the background test slice: {id, status queued | running | done | error | cancelled | none, progress, message, result?}."""
    return _slicing(lambda: service.slice_start(req.project, req.bodies, req.limit, peek=req.peek))


@app.get("/api/slicing/status")
def api_slicing_status(id: str):
    return _slicing(lambda: service.slice_status(id))


@app.post("/api/slicing/cancel")
def api_slicing_cancel(req: SliceJobReq):
    return _slicing(lambda: service.slice_cancel(req.id))


@app.post("/api/slicing/compare")
def api_slicing_compare(req: CompareReq):
    """Compare print settings (the goals + the lightest that holds) in the background; rows fill as they finish."""
    return _slicing(lambda: service.compare_start(req.project, req.sim, req.level, req.limit))


@app.get("/api/slicing/compare/status")
def api_slicing_compare_status(id: str):
    return _slicing(lambda: service.compare_status(id))


@app.post("/api/slicing/compare/cancel")
def api_slicing_compare_cancel(req: SliceJobReq):
    return _slicing(lambda: service.compare_cancel(req.id))


# ------------------------------------------------------------------ 2D drawings (Stage 6)

class DrawingReq(BaseModel):
    project: dict
    drawing: str | None = None
    sheet: str | None = None
    views: list[str] | None = None
    format: str | None = None        # export: pdf | dxf | svg | png
    scale: str | None = None         # dxf: paper (default) | model
    dpi: int = 150
    # new drawing
    size: str = "A3"
    orientation: str = "landscape"
    view: str = "front"
    projection: str = "first"
    name: str | None = None
    component: str | None = None     # new drawing of one component, unplaced (6C)
    balloon_view: str | None = None  # auto balloons: the view (6C)


@app.post("/api/drawing/new")
def api_drawing_new(req: DrawingReq):
    return _guard(lambda: service.drawing_new(req.project, req.size, req.orientation, req.view, req.projection, req.name, req.component))


@app.post("/api/drawing/balloons")
def api_drawing_balloons(req: DrawingReq):
    """6C: auto-balloon one view: new balloons (no ids) for every component it shows that has none."""
    return _guard(lambda: service.drawing_balloons(req.project, req.drawing, req.sheet, req.balloon_view))


@app.post("/api/drawing/sheet")
def api_drawing_sheet(req: DrawingReq):
    return _guard(lambda: service.drawing_sheet(req.project, req.drawing, req.sheet))


@app.post("/api/drawing/view")
def api_drawing_view(req: DrawingReq):
    return _guard(lambda: service.drawing_views(req.project, req.drawing, req.sheet, req.views))


class AnnotateReq(BaseModel):
    project: dict
    drawing: str | None = None
    sheet: str | None = None
    extra: list | None = None        # annotations not in the project yet (tool preview)
    asm: bool = False                # 6C: also return the parts info (balloon tool)


@app.post("/api/drawing/annotate")
def api_drawing_annotate(req: AnnotateReq):
    """6B: the sheet's dimensions / centre marks / callouts / notes laid out on the (cached) views."""
    return _guard(lambda: service.drawing_annotations(req.project, req.drawing, req.sheet, req.extra, None, req.asm))


@app.post("/api/drawing/export")
def api_drawing_export(req: DrawingReq):
    def run():
        fmt = (req.format or "pdf").lower()
        data, fname = service.drawing_export(req.project, fmt, req.drawing, req.sheet, req.scale or "paper", req.dpi)
        out = EXPORTS / "drawings" / fname
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        mime = {"pdf": "application/pdf", "svg": "image/svg+xml", "png": "image/png", "dxf": "application/dxf"}.get(fmt, "application/octet-stream")
        return Response(content=data, media_type=mime,
                        headers={"Content-Disposition": f'attachment; filename="{fname}"', "X-Saved-Path": _rel(out)})
    return _guard(run)


class QuickReq(BaseModel):
    project: dict
    size: str | None = None
    orientation: str | None = None
    projection: str = "first"
    name: str | None = None
    view: str | None = None          # main view direction (default: chosen from the silhouettes)


@app.post("/api/drawing/quick")
def api_drawing_quick(req: QuickReq):
    """6D Quick Drawing: {drawing, report} (the client adds the drawing, one undo step)."""
    return _guard(lambda: service.drawing_quick(req.project, req.size, req.orientation, req.projection, req.name, req.view))


class SheetOpReq(BaseModel):
    project: dict
    drawing: str
    op: str                          # add | delete | rename | move | resize | transfer
    args: dict | None = None


@app.post("/api/drawing/sheetop")
def api_drawing_sheetop(req: SheetOpReq):
    """6D sheet edits: returns {drawing (edited copy), result}."""
    return _guard(lambda: service.drawing_sheet_op(req.project, req.drawing, req.op, req.args))


class Dxf2dReq(BaseModel):
    project: dict
    face: dict | None = None         # face item (tag / p / n ...): outline of a flat face
    sketch: str | None = None        # sketch feature id: its non-construction curves


@app.post("/api/export/dxf2d")
def api_export_dxf2d(req: Dxf2dReq):
    """6D flat DXF of a planar face or a sketch at 1:1 (laser cutter / CNC)."""
    def run():
        data, fname = service.export_dxf2d(req.project, req.face, req.sketch)
        out = EXPORTS / "dxf" / fname
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return Response(content=data, media_type="application/dxf",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"', "X-Saved-Path": _rel(out)})
    return _guard(run)


# ------------------------------------------------------------------ live link

# ------------------------------------------------------------------ strength check (Stage 7, cad/sim/)

class SimReq(BaseModel):
    project: dict
    sim: str | dict | None = None     # load case id / name, or the load case itself (not saved yet)
    level: str | None = None          # draft | normal | fine (default: the load case's mesh.level)
    size: float | None = None         # element size mm (overrides the level)
    limit: float | None = None        # time limit s (default FORGE_SIM_LIMIT / 180)
    peek: bool = False                # only a cached result (status "none" without one); never starts a run


class SimJobReq(BaseModel):
    id: str


def _sim(fn):
    """Load case problems (no support, lost face, missing solver libraries) -> 400 {error, simError: true}."""
    def run():
        from .sim import SimError
        try:
            return fn()
        except SimError as exc:
            return JSONResponse({"error": str(exc), "simError": True}, status_code=400)
    return _guard(run)


@app.post("/api/sim/run")
def api_sim_run(req: SimReq):
    """Start a load case in the solver worker: {id, status: queued|running|done|error|cancelled, progress, message, ...}
    (a cached result comes back done at once, with `result`)."""
    return _sim(lambda: service.sim_run(req.project, req.sim, req.level, req.size, req.limit, peek=req.peek))


@app.post("/api/sim/orient")
def api_sim_orient(req: SimReq):
    """Try orientations (7B): runs the load case for the PRINT tab's candidate orientations of its body; poll
    /api/sim/status: result.options best first (`rot` = what to write to print.bodies[result.printKey].rot)."""
    return _sim(lambda: service.sim_orient(req.project, req.sim, req.level, req.size, req.limit))


class SweepReq(BaseModel):
    project: dict
    sim: str | dict | None = None
    param: str
    vfrom: float
    vto: float
    steps: int = 6
    level: str | None = None          # default draft (a sweep is many runs)
    metric: str = "sf"
    confirm: bool = True              # one more run at the interpolated threshold value
    target: float | None = None       # safety target (default the load case's)
    limit: float | None = None


@app.post("/api/sim/sweep")
def api_sim_sweep(req: SweepReq):
    """Parameter sweep (7C): one job, poll /api/sim/status (`points` so far, `step`/`steps`, result.threshold / result.text);
    /api/sim/cancel stops it. The project is never changed."""
    return _sim(lambda: service.sim_sweep(req.project, req.sim, req.param, req.vfrom, req.vto, req.steps, req.level, None,
                                          req.limit, confirm=req.confirm, metric=req.metric, target=req.target))


class SimReportReq(BaseModel):
    project: dict
    sim: str | dict | None = None
    level: str | None = None
    size: float | None = None
    field: str | None = None          # colour map in the picture: vm | sf | dispMag | layer | strain
    limit: float | None = None


@app.post("/api/sim/report")
def api_sim_report(req: SimReportReq):
    """One-page PDF report of a load case (picture, answer, inputs); also saved under exports/sim/."""
    def run():
        data, fname = service.sim_report(req.project, req.sim, req.level, req.size, req.field, req.limit)
        out = EXPORTS / "sim" / fname
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(data)
        return Response(content=data, media_type="application/pdf",
                        headers={"Content-Disposition": f'attachment; filename="{fname}"', "X-Saved-Path": _rel(out)})
    return _sim(run)


class SimMatReq(BaseModel):
    project: dict | None = None


@app.post("/api/sim/materials")
def api_sim_materials(req: SimMatReq):
    """Material table (typical values, each with `source`) merged with the project's `materials` overrides."""
    return _sim(lambda: service.sim_materials(req.project))


@app.get("/api/sim/status")
def api_sim_status(id: str, surface: bool = True):
    """Progress of a job; when done `result` = {summary, surface (fields per boundary node), mesh, warnings, ms, ...}."""
    return _sim(lambda: service.sim_status(id, surface))


@app.post("/api/sim/cancel")
def api_sim_cancel(req: SimJobReq):
    return _sim(lambda: service.sim_cancel(req.id))


@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    await ws.accept()
    hub.clients.add(ws)
    try:
        while True:
            msg = await ws.receive_json()
            if msg.get("type") == "screenshot" and msg.get("rid") in hub.pending:
                fut = hub.pending.pop(msg["rid"])
                if not fut.done():
                    fut.set_result(msg.get("data"))
    except WebSocketDisconnect:
        pass
    finally:
        hub.clients.discard(ws)


@app.get("/api/screenshot")
async def screenshot(view: str | None = None, out: str | None = None):
    """Ask the open browser to render the viewport and save it as PNG (used by cadctl / scripts)."""
    if not hub.clients:
        raise HTTPException(409, "No browser connected")
    rid = str(time.time_ns())
    fut = asyncio.get_running_loop().create_future()
    hub.pending[rid] = fut
    await hub.broadcast({"type": "screenshot", "rid": rid, "view": view})
    try:
        data = await asyncio.wait_for(fut, 10)
    except asyncio.TimeoutError as exc:
        raise HTTPException(504, "Browser did not respond") from exc
    png = base64.b64decode(data.split(",", 1)[1])
    p = Path(out) if out else EXPORTS / "screenshot.png"
    if not p.is_absolute():
        p = ROOT / p
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_bytes(png)
    return {"path": str(p)}


@app.post("/api/open")
async def open_project(path: str):
    """Switch the app (and any open browser) to another project file."""
    p = _resolve(path)
    if not p.exists():
        raise HTTPException(404, f"{p} not found")
    _set_current(p)
    await hub.broadcast({"type": "open", "path": _rel(p)})
    return {"path": _rel(p)}


@app.post("/api/reload")
async def force_reload():
    await hub.broadcast({"type": "reload", "path": _rel(hub.current) if hub.current else None})
    return {"ok": True}


def _linked_files(p: Path, cache={}):
    """Files the current project links (Stage 5C), re-read only when the project file changed."""
    try:
        m = p.stat().st_mtime
    except OSError:
        return []
    hit = cache.get(str(p))
    if hit is None or hit[0] != m:
        try:
            from .assembly import linked
            files = linked.linked_files(json.loads(p.read_text(encoding="utf-8")))
        except Exception:  # noqa: BLE001
            files = []
        hit = cache[str(p)] = (m, files)
    return hit[1]


async def _watch():
    linked_m: dict = {}
    while True:
        await asyncio.sleep(0.4)
        p = hub.current
        if p is None or not p.exists():
            continue
        # a linked source file changed on disk: rebuild the open project through the usual reload
        changed = False
        for lf in _linked_files(p):
            try:
                lm = lf.stat().st_mtime
            except OSError:
                lm = 0
            if linked_m.setdefault(lf, lm) != lm:
                linked_m[lf] = lm
                changed = True
        if changed:
            await hub.broadcast({"type": "reload", "path": _rel(p)})
        try:
            m = p.stat().st_mtime
        except OSError:
            continue
        if m != hub.last_mtime:
            hub.last_mtime = m
            if not any(abs(m - t) <= 1e-6 for t in list(hub.own_writes)):
                await hub.broadcast({"type": "reload", "path": _rel(p)})


@app.on_event("startup")
async def _startup():
    PROJECTS.mkdir(exist_ok=True)
    EXPORTS.mkdir(exist_ok=True)
    asyncio.create_task(_watch())
    if os.environ.get("FORGE_WARMUP", "1") != "0":
        import threading
        threading.Thread(target=_warm_up, name="warm-up", daemon=True).start()


def _warm_up():
    """Background start-up work so the first drawing view / PDF / strength check does not wait for it: the projection
    worker process, matplotlib (fonts, PDF backend), the strength-check solver process (8B) and the slicer's preset
    lists (Stage 9). FORGE_WARMUP=0 switches it off."""
    time.sleep(1.0)   # let the first page load go first
    try:
        from .drawing import export as dexport
        from .drawing import hlr
        hlr.warm_up()
        dexport.warm_up()
    except Exception:  # noqa: BLE001
        pass
    try:
        from .sim import worker as sim_worker
        sim_worker.warm_up()
    except Exception:  # noqa: BLE001
        pass
    from .slicing import presets as slicer_presets
    slicer_presets.warm_up()       # ~2000 small preset files: slow only the first time after a computer start


@app.get("/")
def index():
    return FileResponse(WEB / "index.html", headers={"Cache-Control": "no-store"})


class _RevalidatingStatic(StaticFiles):
    """Static files the browser must revalidate on every load (ETag -> cheap 304s).

    Without this, browsers heuristically cache the ES modules after an update and can mix old and new
    modules, which leaves the page blank (no toolbar, no viewport)."""

    async def get_response(self, path, scope):
        resp = await super().get_response(path, scope)
        resp.headers["Cache-Control"] = "no-cache"
        return resp


app.mount("/", _RevalidatingStatic(directory=WEB), name="web")
