"""Background test slice: runs the installed slicer on the project 3MF without a window, reads time / grams, and checks that
the settings really arrived.

Success is never judged by the exit code (the slicer ends with 0 and ignores the settings when it does not like the file).
`verified` is true only when
  * every expected plate value (changed keys, preset names, plate type, all differences from the system presets) is echoed
    with our value in the settings block of every plate's g-code: these are the values the slicing used, and
  * every per-part value is found on the same object in the project the slicer writes back (`--export-3mf`): the g-code does
    not name per-part settings, the written-back project holds what the slicer read and accepted (unknown keys are gone,
    bad values are replaced by its default there). That they also change the print is covered by the tests, not per slice.
Values that did not arrive are listed in `missing`. Per-variant arrays are shortened in the g-code to the nozzles in use, so
there each echoed entry must be one of ours; the full array is compared in the written-back project.

Jobs: like cad/sim/worker.py: `start(job)` -> registry record, `status(id)`, `cancel(id)`; one slice at a time (others are
"queued"), results cached by the content of the 3MF. Each run gets its own temporary folder, which is removed. Only the
process started here (and its children) is ever stopped. Time limit: FORGE_SLICE_LIMIT seconds (default 300) or `limit`.
"""
from __future__ import annotations

import atexit
import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
import zipfile
from collections import OrderedDict
from pathlib import Path
from xml.etree import ElementTree

from . import SliceError, bambu3mf, keys as K

_RUN_LOCK = threading.Lock()
_JOBS: "OrderedDict[str, dict]" = OrderedDict()
_CACHE: "OrderedDict[str, dict]" = OrderedDict()
_CACHE_MAX = 40
_OPEN: set = set()             # slicer processes started here that still run
STATS = {"runs": 0, "hits": 0, "killed": 0}


def time_limit() -> float:
    try:
        return float(os.environ.get("FORGE_SLICE_LIMIT") or 300)
    except ValueError:
        return 300.0


# ------------------------------------------------------------------ the process

def _command(exe, args):
    return ([sys.executable, exe] if str(exe).endswith(".py") else [exe]) + args


def _spawn(cmd, cwd):
    kw = {"stdin": subprocess.DEVNULL, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL, "cwd": str(cwd)}
    if os.name == "nt":
        kw["creationflags"] = 0x08000000 | 0x00004000      # no console window, below normal priority (the app stays quick)
    else:
        kw["start_new_session"] = True
    return subprocess.Popen(cmd, **kw)


def _kill(proc):
    """Stop our own slicer process and its children (never any other running slicer)."""
    STATS["killed"] += 1
    try:
        if os.name == "nt":
            if proc.poll() is None:
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(proc.pid)], capture_output=True, creationflags=0x08000000, timeout=15)
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
        proc.wait(timeout=10)
    except (OSError, subprocess.SubprocessError):
        pass


def _run(rec, exe, args, cwd, deadline):
    if rec.get("cancel"):
        raise SliceError("Cancelled")
    try:
        proc = _spawn(_command(exe, args), cwd)
    except OSError as exc:
        raise SliceError(f"The slicer could not be started: {exc.strerror or exc}") from exc
    rec["pid"] = proc.pid
    _OPEN.add(proc)
    try:
        while proc.poll() is None:
            if rec.get("cancel"):
                raise SliceError("Cancelled")
            if deadline is not None and time.monotonic() > deadline:
                raise SliceError(f"The test slice took longer than {rec['limit']:.0f} s and was stopped")
            time.sleep(0.05)
    finally:
        if proc.poll() is None:
            _kill(proc)
        _OPEN.discard(proc)
        rec.pop("pid", None)
    return proc.returncode


# ------------------------------------------------------------------ reading the answer

def config_block(path) -> dict:
    """{key: value text} of the settings block of a g-code file."""
    out, on = {}, False
    with open(path, encoding="utf-8", errors="replace") as f:
        for i, line in enumerate(f):
            if line.startswith("; CONFIG_BLOCK_START"):
                on = True
            elif line.startswith("; CONFIG_BLOCK_END"):
                break
            elif on and " = " in line:
                k, v = line[1:].split(" = ", 1)
                out[k.strip()] = v.rstrip("\r\n")
            elif not on and i > 20000:      # always near the top; don't read a huge file for it
                break
    if not out:                             # older versions put it at the end
        with open(path, "rb") as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell() - 400000))
            for line in f.read().decode("utf-8", "replace").splitlines():
                m = re.match(r"; (\w+) = (.*)$", line)
                if m:
                    out[m.group(1)] = m.group(2)
    return out


_MOVE = re.compile(rb"\nG[123] (?=[^\n]*[XY])[^\n;]*?E(\d*\.?\d+)")


def support_volume(path, diameter) -> float | None:
    """mm3 of plastic in the support moves of a plate (relative extrusion only, else None)."""
    data = Path(path).read_bytes()
    if b"\nM83" not in data:
        return None
    total, pos = 0.0, 0
    while True:
        a = data.find(b"; FEATURE: Support", pos)
        if a < 0:
            break
        b = data.find(b"; FEATURE:", a + 12)
        b = len(data) if b < 0 else b
        total += sum(float(x) for x in _MOVE.findall(data[a:b]))
        pos = b
    return total * math.pi * diameter ** 2 / 4


def parse_result(folder, info) -> dict:
    """{time_s, model_time_s, grams, filaments, features, support, plates, warnings} from the slicer's output folder."""
    try:
        d = json.loads((Path(folder) / "result.json").read_text(encoding="utf-8", errors="replace"))
    except (OSError, ValueError) as exc:
        raise SliceError("The slicer stopped without a result (the settings or the parts may be the reason)") from exc
    plates, warnings = [], []
    for sp in d.get("sliced_plates") or []:
        n = int(sp.get("id") or len(plates) + 1)
        feats = {k: round(float(v), 1) for k, v in (sp.get("feature_type_times") or {}).items()}
        sup = {k: v for k, v in feats.items() if k.lower().startswith("support") and v > 0}
        p = {"plate": n, "time_s": round(float(sp.get("total_predication") or 0), 1), "model_time_s": round(float(sp.get("main_predication") or 0), 1),
             "filaments": [{"id": f.get("id"), "g": round(float(f.get("total_used_g") or 0), 2)} for f in sp.get("filaments") or []],
             "features": feats, "support": {"used": bool(sup), "time_s": round(sum(sup.values()), 1), "g": None}}
        p["grams"] = round(sum(f["g"] for f in p["filaments"]), 2)
        gc = Path(folder) / f"plate_{n}.gcode"
        if sup and info.get("density") and info.get("diameter") and gc.exists():
            v = support_volume(gc, info["diameter"])
            p["support"]["g"] = None if v is None else round(v * info["density"] / 1000, 2)
        elif not sup:
            p["support"]["g"] = 0.0
        w = str(sp.get("warning_message") or "").strip()
        if w:
            warnings.append(w if len(d["sliced_plates"]) == 1 else f"Plate {n}: {w}")
        plates.append(p)
    code, text = d.get("return_code", 0), str(d.get("error_string") or "").strip()
    if code or not plates:
        raise SliceError("The slicer refused the plate: " + (text.rstrip(".") if text and not text.lower().startswith("success") else "nothing was sliced"))
    fil, feats = {}, {}
    for p in plates:
        for f in p["filaments"]:
            fil[f["id"]] = fil.get(f["id"], 0) + f["g"]
        for k, v in p["features"].items():
            feats[k] = round(feats.get(k, 0) + v, 1)
    sg = [p["support"]["g"] for p in plates]
    return {"time_s": round(sum(p["time_s"] for p in plates), 1), "model_time_s": round(sum(p["model_time_s"] for p in plates), 1),
            "grams": round(sum(p["grams"] for p in plates), 2), "filaments": [{"id": k, "g": round(v, 2)} for k, v in fil.items()],
            "features": feats, "support": {"used": any(p["support"]["used"] for p in plates), "time_s": round(sum(p["support"]["time_s"] for p in plates), 1),
                                           "g": None if any(g is None for g in sg) else round(sum(sg), 2)},
            "plates": plates, "warnings": warnings}


def read_back(path) -> tuple:
    """(plate config, {object id: {"name", "settings", "parts": {part id: settings}}}) of a 3MF written by the slicer."""
    with zipfile.ZipFile(path) as z:
        cfg = json.loads(z.read("Metadata/project_settings.config").decode("utf-8", "replace"))
        root = ElementTree.fromstring(z.read("Metadata/model_settings.config"))
    objs = {}

    def meta(el):
        return {m.get("key"): m.get("value") for m in el.findall("metadata") if m.get("key")}
    for o in root.findall("object"):
        m = meta(o)
        objs[o.get("id")] = {"name": m.get("name"), "settings": m, "parts": [meta(p) for p in o.findall("part")]}
    return cfg, objs


def verify(folder, info, back=None) -> dict:
    """The echo check: {"verified", "missing": [{scope, key, want, got}], "checked": {"plate": n, "parts": n}}."""
    missing, exp = [], info["expected"]
    plates = sorted(Path(folder).glob("plate_*.gcode"))
    cfg_back, objs = {}, None
    if back is not None and Path(back).exists():
        try:
            cfg_back, objs = read_back(back)
        except (OSError, KeyError, ValueError, zipfile.BadZipFile, ElementTree.ParseError):
            cfg_back, objs = {}, None
    if not plates:
        missing.append({"scope": "plate", "key": "g-code", "want": "settings block", "got": None})
    seen = set()
    for g in plates:
        echo = config_block(g)
        for k, want in exp.items():
            got = echo.get(k)
            if got is not None and k == "curr_bed_type":
                ok = got == want
            elif isinstance(want, list):
                parts = [x.strip() for x in (got.split(";") if got and k.endswith("_settings_id") else (got or "").split(","))]
                ok = got is not None and all(any(K.same_value(x, w) for w in want) for x in parts)
                if ok and k in cfg_back:
                    ok = K.same_value(cfg_back[k], want)
                    got = got if ok else cfg_back[k]
            else:
                ok = got is not None and K.same_value(got, want)
            if not ok and k not in seen:
                seen.add(k)
                missing.append({"scope": "plate", "key": k, "want": want, "got": got})
    n_parts = 0
    left = list(objs.values()) if objs is not None else []
    for o in info["objects"]:
        want = [(p["id"], k, v, i) for i, p in enumerate(o["parts"]) for k, v in p["settings"].items()]
        want += [(o["parts"][0]["id"] if len(o["parts"]) == 1 else p["id"], k, v, None) for k, v in o["settings"].items() for p in o["parts"][:1]]
        got = (objs or {}).get(str(o.get("oid")))
        if got is None or got["name"] != o["name"]:          # renumbered: the only object of that name
            same = [x for x in left if x["name"] == o["name"]]
            got = same[0] if len(same) == 1 else None
        for bid, k, v, i in want:
            n_parts += 1
            d = {} if got is None else got["settings"] if i is None else got["parts"][i] if i < len(got["parts"]) else {}
            if k not in d or not K.same_value(d[k], v):
                missing.append({"scope": bid, "key": k, "want": v, "got": d.get(k)})
    return {"verified": not missing, "missing": missing, "checked": {"plate": len(exp), "parts": n_parts}}


# ------------------------------------------------------------------ jobs

def _slice(rec, job, limit):
    folder = Path(tempfile.mkdtemp(prefix="compucad_slice_"))
    try:
        src = bambu3mf.write(folder / "in" / "plate.3mf", job["files"])
        out = folder / "out"
        out.mkdir()
        rec["limit"] = limit
        deadline = time.monotonic() + limit if limit and limit > 0 else None
        args = ["--slice", "0", "--outputdir", str(out)]
        rec.update(message="Slicing", progress=0.2)
        STATS["runs"] += 1
        _run(rec, job["exe"], args + ["--export-3mf", "back.3mf", src], folder, deadline)
        if not (out / "result.json").exists():
            # it ended while writing the project back: slice alone, so time and grams are still known
            shutil.rmtree(out, ignore_errors=True)
            out.mkdir()
            _run(rec, job["exe"], args + [src], folder, deadline)
        rec.update(message="Reading the result", progress=0.9)
        res = parse_result(out, job["info"])
        res.update(verify(out, job["info"], out / "back.3mf"))
        return res
    finally:
        for _ in range(20):                # the ended process may hold a file for a moment
            shutil.rmtree(folder, ignore_errors=True)
            if not folder.exists():
                break
            time.sleep(0.1)


def _finish(rec, job, limit):
    while not _RUN_LOCK.acquire(timeout=0.1):
        if rec.get("cancel"):
            rec.update(status="cancelled", message="Cancelled")
            return
    try:
        if rec.get("cancel"):
            rec.update(status="cancelled", message="Cancelled")
            return
        rec.update(status="running", message="Starting", progress=0.05)
        t0 = time.perf_counter()
        hit = _CACHE.get(job["key"])
        res = hit or dict(_slice(rec, job, limit), key=job["key"], slicer=job.get("version"),
                          objects=[{"name": o["name"], "plate": o["plate"] + 1} for o in job["info"]["objects"]])
        if rec.get("cancel"):
            raise SliceError("Cancelled")
        _CACHE[job["key"]] = res
        while len(_CACHE) > _CACHE_MAX:
            _CACHE.popitem(last=False)
        rec.update(status="done", progress=1.0, message="Done",
                   result=dict(res, cached=hit is not None, wallMs=round((time.perf_counter() - t0) * 1000)))
    except SliceError as exc:
        st = "cancelled" if str(exc) == "Cancelled" else "error"
        rec.update(status=st, error=str(exc), message=str(exc))
    except Exception as exc:  # noqa: BLE001
        rec.update(status="error", error=f"{exc.__class__.__name__}: {exc}", message=str(exc))
    finally:
        _RUN_LOCK.release()


def start(job, limit=None, wait=False, peek=False) -> dict:
    """Start (or find) the slice of `job` {key, files, info, exe, version}; returns its registry record. `peek`: only a
    cached result, status "none" without one."""
    hit = _CACHE.get(job["key"])
    if hit is None and peek:
        return {"id": None, "status": "none", "progress": 0.0, "message": "Not sliced yet", "key": job["key"], "t0": time.time()}
    jid = uuid.uuid4().hex[:12]
    rec = {"id": jid, "status": "queued", "progress": 0.0, "message": "Waiting", "key": job["key"], "t0": time.time()}
    _JOBS[jid] = rec
    while len(_JOBS) > 50:
        old = next((k for k, r in _JOBS.items() if r["status"] not in ("queued", "running")), None)
        if old is None:
            break
        _JOBS.pop(old)
    if hit is not None:
        _CACHE.move_to_end(job["key"])
        STATS["hits"] += 1
        rec.update(status="done", progress=1.0, message="Done (cached)", result=dict(hit, cached=True))
        return rec
    limit = time_limit() if limit is None else float(limit)
    if wait:
        _finish(rec, job, limit)
    else:
        threading.Thread(target=_finish, args=(rec, job, limit), daemon=True).start()
    return rec


def public(rec) -> dict:
    out = {k: v for k, v in rec.items() if k not in ("cancel", "t0", "limit")}
    out["elapsed"] = round((rec.get("t1") or time.time()) - rec["t0"], 2)
    if rec["status"] in ("done", "error", "cancelled") and "t1" not in rec:
        rec["t1"] = time.time()
    return out


def status(jid) -> dict:
    rec = _JOBS.get(jid)
    if rec is None:
        raise SliceError(f"Unknown slice '{jid}'")
    return public(rec)


def cancel(jid) -> dict:
    rec = _JOBS.get(jid)
    if rec is None:
        raise SliceError(f"Unknown slice '{jid}'")
    if rec["status"] in ("queued", "running"):
        rec["cancel"] = True
        if rec["status"] == "queued":
            rec.update(status="cancelled", message="Cancelled")
    return {"id": jid, "status": rec["status"]}


@atexit.register
def shutdown():
    """Stop our own running slice when the app ends."""
    for rec in list(_JOBS.values()):
        rec["cancel"] = True
    for proc in list(_OPEN):
        if proc.poll() is None:
            _kill(proc)


def clear_cache():
    _CACHE.clear()
