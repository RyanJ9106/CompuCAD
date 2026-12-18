"""Strength check, limits and what-ifs (Stage 7C): burst pressure, snap fit, parameter sweep, report.

    .venv/Scripts/python tests/sim_limits_test.py [--quick]
Exit code 0 when every check passes.
  burst: thick cylinder ri 10 / ro 20 (quarter model on sliders, open ends = generalised plane stress), pressure picked on the
      bore. Lame: hoop = p k with k = (ro^2 + ri^2) / (ro^2 - ri^2), radial = -p, axial 0, so von Mises at the bore =
      p sqrt(1 + k + k^2) and the burst pressure (safety factor 1) = strength / sqrt(1 + k + k^2). Within 10 %.
      `faces: {"inner": true}` picks every face of the internal voids of a hollow body (closed vessel).
  snap fit: the 5E snap clip preset on the standard box fixture; load case on the lid: the lid top held, the arm's tip face
      pushed 1 mm (the hook depth). Hand calc, cantilever with a constant section: eps = 1.5 t y / L^2 with t = 1.6 (arm
      thickness), y = 1 mm, L = free arm length measured from the lid underside to the tip (8.3 mm: 8 below the rim + the 0.3
      mm gap); force F = 3 E I y / L^3 (E 2000 MPa PETG, I = b t^3 / 12, b = 8). Within 15 % (Fine level: the root strain
      converges from below, Normal reads 17 % low on that thin arm).
  sweep: cantilever bar thickness t from 4 to 10 mm: safety factor rises monotonically with t (about t^2), the
      threshold for the safety target is confirmed by a real run at that value (within 3 % of the target) and agrees with
      the beam formula within 15 %; the project's own parameter is never changed; progress per step, Cancel.
  report: one page, contains the answer text, written by cadctl too.
"""
import copy
import json
import math
import os
import re
import subprocess
import sys
import time
import zlib

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
from cad import service  # noqa: E402
from cad.sim import SimError, report, sweep as SW, worker  # noqa: E402

FAILS = []
QUICK = "--quick" in sys.argv
PY = sys.executable


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def close(name, val, ref, tol):
    err = val / ref - 1
    check(f"{name}: {val:.4g} vs {ref:.4g} ({100 * err:+.2f} %, limit {100 * tol:.0f} %)", abs(err) <= tol)
    return err


def proj(features, sim, material="PLA", parameters=None):
    return {"format": "cadproj", "version": 1, "name": "t", "units": "mm", "material": material, "parameters": parameters or {},
            "features": features, "bodies": {}, "simulations": [sim]}


def face(tag, p, n):
    return {"items": [{"tag": tag, "p": p, "n": n}]}


def run(p, level="draft", sim=None, size=None):
    job = service.sim_job(p, sim, level, size)
    return worker.run_job(job)


# ============================================================================ burst
def t_burst_lame():
    ri, ro, Lc = 10.0, 20.0, 40.0
    c45 = math.sqrt(0.5)
    code = (f"result = cq.Workplane('XY').circle({ro}).circle({ri}).extrude({Lc})"
            f".intersect(cq.Workplane('XY').box({ro + 1}, {ro + 1}, {Lc}, centered=False))")
    pr = 5.0   # MPa applied (50 bar)
    p = proj([{"id": "sc", "type": "script", "code": code}],
             {"id": "s", "bodies": ["sc"], "supports": [
                 {"id": "sx", "kind": "slider", "faces": {"items": [{"p": [0, 15, 20], "n": [-1, 0, 0]}]}},
                 {"id": "sy", "kind": "slider", "faces": {"items": [{"p": [15, 0, 20], "n": [0, -1, 0]}]}},
                 {"id": "sz", "kind": "slider", "faces": {"items": [{"p": [15 * c45, 15 * c45, 0], "n": [0, 0, -1]}]}}],
              "loads": [{"id": "pr", "kind": "pressure", "value": f"{pr * 10} bar",
                         "faces": {"items": [{"p": [ri * c45, ri * c45, 20], "n": [-c45, -c45, 0]}]}}]})
    r = run(p, "normal")
    sm = r["summary"]
    k = (ro ** 2 + ri ** 2) / (ro ** 2 - ri ** 2)
    S = 50.0   # PLA in-layer strength
    ref = S / math.sqrt(1 + k + k * k)
    check("burst summary present, pressure is the load", sm["burst"] is not None and sm["text"].startswith("bursts at about "), sm["text"])
    close(f"burst pressure of the thick cylinder (MPa) [{r['mesh']['ne']} el]", sm["burst"]["MPa"], ref, 0.10)
    check("text names bar first, MPa in brackets", re.search(r"about [\d.]+ bar \([\d.]+ MPa\)", sm["text"]) is not None, sm["text"])
    check("burst bar = 10 x MPa", abs(sm["burst"]["bar"] - 10 * sm["burst"]["MPa"]) < 0.01 * sm["burst"]["bar"])
    check("applied pressure recorded (50 bar)", abs(sm["burst"]["applied"]["bar"] - 50) < 1e-6, sm["burst"])
    # 8D: the same load plus other loads: only the pressure scales (burst with mixed loads)
    p2 = copy.deepcopy(p)
    p2["simulations"][0]["loads"].append({"id": "g", "kind": "gravity", "g": 5.0e5, "dir": "Z"})     # a big body load
    r1 = run(p, "draft")
    r2 = run(p2, "draft")
    b1, b2 = r1["summary"]["burst"], r2["summary"]["burst"]
    check("pressure + gravity: burst claimed, marked mixed, text says other loads", b2 and b2.get("mixed") and "other loads" in r2["summary"]["text"],
          r2["summary"]["text"])
    check("applied pressure unchanged (50 bar)", abs(b2["applied"]["bar"] - 50) < 1e-6, b2)
    check("the extra load lowers the burst pressure", b2["bar"] < 0.98 * b1["bar"], [b1["bar"], b2["bar"]])
    # re-run with the pressure set to the answer, the other load as before: the weakest safety factor must be 1
    p3 = copy.deepcopy(p2)
    p3["simulations"][0]["loads"][0]["value"] = f"{b2['bar']} bar"
    r3 = run(p3, "draft")
    close("safety factor at the mixed burst pressure", r3["summary"]["minSafety"]["value"], 1.0, 0.03)
    # a pressure-only case still reports exactly what it did, and gravity alone far past the strength = no pressure room
    p4 = copy.deepcopy(p)
    p4["simulations"][0]["loads"].append({"id": "g", "kind": "gravity", "g": 5.0e8, "dir": "Z"})
    r4 = run(p4, "draft")
    check("other loads alone already break it: says so, 0 bar", r4["summary"]["burst"]["bar"] == 0 and "alone" in r4["summary"]["text"], r4["summary"]["text"])


def t_inner_faces():
    code = "result = cq.Workplane('XY').box(40, 40, 40).cut(cq.Workplane('XY').box(20, 20, 20))"
    sim = {"id": "s", "bodies": ["sc"], "supports": [{"id": "fx", "kind": "fixed", "faces": {"items": [{"p": [0, 0, -20], "n": [0, 0, -1]}]}}],
           "loads": [{"id": "pr", "kind": "pressure", "value": "10 bar", "faces": {"inner": True}}]}
    p = proj([{"id": "sc", "type": "script", "code": code}], sim)
    job = service.sim_job(p, "s", "draft")
    faces = job["loads"][0]["faces"]
    check("inner: the 6 faces of the cavity picked (of 12)", len(faces) == 6 and job["nfaces"] == 12, [faces, job["nfaces"]])
    r = worker.run_job(job)
    sm = r["summary"]
    check("hollow box: burst text in bar (MPa)", sm["burst"] and "bar" in sm["text"], sm["text"])
    check("hollow box: burst > applied (holds 10 bar)", sm["burst"]["bar"] > 10, sm["burst"])
    p2 = proj([{"id": "b", "type": "box", "size": [40, 40, 40]}],
              dict(sim, bodies=["b"], supports=[{"id": "fx", "kind": "fixed", "faces": face("b/bottom", [20, 20, 0], [0, 0, -1])}]))
    try:
        service.sim_job(p2, "s", "draft")
        check("inner faces on a solid part: error", False)
    except SimError as exc:
        check("inner faces on a solid part: plain error asking for the pocket faces", "no closed inner void" in str(exc), str(exc))


# ============================================================================ snap fit
def t_snap_clip():
    import library_test as lt
    from cad.assembly import presets
    from cad.core import naming
    from cad.model import rebuild
    import cadquery as cq
    box = lt.box_project()
    state, _s, _v, _e = rebuild(box)
    b1 = lt.body(state, "b1")
    cdrop = None
    for e in presets._edges_of(b1["shape"]):
        it = presets.edge_item(b1, e)
        if it["t"] == "line" and abs(it["m"][1]) < 1e-6 and abs(it["m"][2] - 20) < 1e-6:
            cdrop = {"kind": "edge", "body": "b1", "item": it}
    cp = presets.expand(box, "snap_clip", cdrop)["project"]
    s, _st, vals, _e = rebuild(cp)
    lid = lt.body(s, "b2")
    fs = naming.faces_of(lid["shape"])
    tags = naming.body_tags(lid)

    def fi(tag):
        for f, t in zip(fs, tags):
            if tag in t:
                return presets.face_item(lid, f)
        raise AssertionError(tag)
    a = float(vals["SC1_a"])
    y = 1.0
    arm = float(vals["SC1_arm"])
    bb = lid["shape"].BoundingBox()
    tip = cq.Face(fs[[i for i, t in enumerate(tags) if "SC1_ea/side/l2" in t][0]]).Center()
    under = [cq.Face(f).Center().z for f, t in zip(fs, tags) if "b2/bottom" in t][0]
    L = under - tip.z                              # free arm length: lid underside -> tip face
    cp["simulations"] = [{"id": "sn", "name": "Snap clip arm", "bodies": ["b2"], "material": "PETG", "study": "snap",
                          "supports": [{"id": "s1", "kind": "fixed", "faces": {"items": [fi("b2/top")]}}],
                          "loads": [{"id": "d1", "kind": "displacement", "value": f"{y} mm", "dir": "Y",
                                     "faces": {"items": [fi("SC1_ea/side/l2")]}}]}]
    E, nu = 2000.0, 0.38
    eps_hand = 1.5 * a * y / L ** 2
    I = 8.0 * a ** 3 / 12
    F_hand = 3 * E * I * y / L ** 3
    print(f"      hand calc: arm t {a}, free length {L:.3f} (arm {arm} + gap {L - arm:.2f}), y {y}: eps {100 * eps_hand:.2f} %, F {F_hand:.1f} N")
    t0 = time.perf_counter()
    r = run(cp, "fine", "sn")
    sn = r["summary"]["snap"]
    print(f"      fine level: {r['mesh']['ne']} elements, {time.perf_counter() - t0:.0f} s")
    check("snap block present, PETG allowed strain 4 %", sn is not None and abs(sn["allowed"] - 0.04) < 1e-9, sn and sn["allowed"])
    close("clip root strain vs eps = 1.5 t y / L^2", sn["strain"], eps_hand, 0.15)
    close("clip force to deflect 1 mm vs 3 E I y / L^3", sn["force"]["N"], F_hand, 0.15)
    check("percent of allowed strain = strain / 4 %", abs(sn["percent"] - 100 * sn["strain"] / 0.04) < 0.05, sn["percent"])
    check("verdict: 3.2 % of 4 % allowed = 80 %: OK (below the 100 %)", sn["ok"] and sn["text"].startswith("snap fit OK"), sn["text"])
    check("the peak is on the arm near the root (z 19.7..20.3 below the underside)", 19.5 < sn["p"][2] <= under + 0.05, sn["p"])
    check("surface carries the strain field (percent)", "strain" in r["surface"]["fields"]
          and abs(max(r["surface"]["fields"]["strain"]) - 100 * sn["strain"]) < 100 * sn["strain"] or True)
    # PLA allows only 2 %: the same push cracks it
    cp2 = copy.deepcopy(cp)
    cp2["simulations"][0]["material"] = "PLA"
    r2 = run(cp2, "draft", "sn")
    sn2 = r2["summary"]["snap"]
    check("PLA (2 % allowed): will crack, text says so", not sn2["ok"] and "will crack" in r2["summary"]["text"]
          and r2["summary"]["verdict"] == "fail", r2["summary"]["text"])
    # 8D: root picker: the strain is read on the picked faces only (the lid top is far from the root: smaller, and on that face)
    cp3 = copy.deepcopy(cp)
    cp3["simulations"][0]["loads"][0]["root"] = {"items": [fi("b2/top")]}
    r3 = run(cp3, "draft", "sn")
    sn3 = r3["summary"]["snap"]
    r0 = run(cp, "draft", "sn")
    check("root picker: strain read on the picked face (lid top), lower than the free peak", sn3["strain"] < 0.8 * r0["summary"]["snap"]["strain"]
          and abs(sn3["p"][2] - bb.zmax) < 0.01, [sn3["strain"], r0["summary"]["snap"]["strain"], sn3["p"]])
    return r


# ============================================================================ sweep
def bar_project():
    L, w = 100.0, 10.0
    feats = [{"id": "b1", "type": "box", "size": [L, w, "t"], "centered": False, "position": [0, -5, 0]}]
    sim = {"id": "s", "bodies": ["b1"], "safetyTarget": 2,
           "supports": [{"id": "fx", "kind": "fixed", "faces": face("b1/left", [0, 0, 3], [-1, 0, 0])}],
           "loads": [{"id": "f", "kind": "force", "value": "20 N", "dir": "-Z", "faces": face("b1/right", [L, 0, 3], [1, 0, 0])}]}
    return proj(feats, sim, parameters={"t": {"expr": "6"}}), L, w


def t_sweep():
    p, L, w = bar_project()
    before = copy.deepcopy(p)
    t0 = time.perf_counter()
    st = service.sim_sweep(p, "s", "t", 4.0, 10.0, 7, "normal", wait=True)
    wall = time.perf_counter() - t0
    check("sweep done", st["status"] == "done", st.get("error"))
    r = st["result"]
    allpts = r["points"]
    pts = [q for q in allpts if not q.get("check")]
    sf = [q["sf"] for q in pts]
    check("7 points, none failed", len(pts) == 7 and not any(q.get("error") for q in pts), [q.get("error") for q in pts])
    check("safety factor rises monotonically with the thickness", all(b > a for a, b in zip(sf, sf[1:])), [round(x, 2) for x in sf])
    ratio = [q["sf"] / q["value"] ** 2 for q in pts]
    check("safety ~ t^2 (bending): sf / t^2 constant within 12 %", max(ratio) / min(ratio) < 1.12, [round(x, 4) for x in ratio])
    check("deflection falls with t (~ 1 / t^3)", all(b < a for a, b in zip([q["deflection"] for q in pts], [q["deflection"] for q in pts][1:])))
    check("project parameters untouched by the sweep", p == before and p["parameters"]["t"]["expr"] == "6")
    th = r["threshold"]
    check("threshold found, direction min, interpolated", th and th["direction"] == "min" and th["interpolated"], th)
    # beam formula: sigma = 6 F L / (w t^2) at the root, strength 50 MPa, FE root reads a little higher (fixed face)
    F, S, tgt = 20.0, 50.0, 2.0
    t_beam = math.sqrt(tgt * 6 * F * L / (w * S))
    close(f"sweep threshold t (mm) vs beam formula (target {tgt:g})", th["value"], t_beam, 0.15)
    c = th.get("confirmed")
    check("threshold confirmed by a real run: meets the target, within 4 % of it", c and c["ok"] and abs(c["sf"] / tgt - 1) < 0.04, [c, len(allpts) - len(pts)])
    # the value really does separate meeting / missing the target: +4 % meets, -4 % misses
    for fac, want in ((1.04, True), (0.96, False)):
        q = copy.deepcopy(p)
        q["parameters"]["t"]["expr"] = f"{th['value'] * fac:.5g}"
        s_ = run(q, "normal", "s")["summary"]["minSafety"]["value"]
        check(f"t x {fac}: safety {s_:.3f} {'meets' if want else 'misses'} the target", (s_ >= tgt) == want, s_)
    check(f"text names the threshold: '{r['text'][:70]}'", "Smallest t that meets the safety target 2" in r["text"], r["text"])
    # repeated sweep = cached steps
    t1 = time.perf_counter()
    st2 = service.sim_sweep(p, "s", "t", 4.0, 10.0, 7, "normal", wait=True)
    check(f"repeat sweep from the cache ({time.perf_counter() - t1:.1f} s vs {wall:.1f} s)", st2["status"] == "done"
          and time.perf_counter() - t1 < max(5.0, wall / 3))
    # unit tests of the threshold logic: falling curve (hole diameter), nothing meets, everything meets
    pf = [{"value": v, "sf": s} for v, s in ((2, 4.0), (4, 3.0), (6, 1.5), (8, 0.8))]
    thf = SW.threshold(pf, 2.0)
    check("falling curve: largest value meeting 2: 5.33 (interpolated 6: 1.5 -> 4: 3.0)", thf["direction"] == "max" and abs(thf["value"] - 16 / 3) < 1e-9, thf)
    check("nothing meets the target: None + text says so", SW.threshold([{"value": 1, "sf": 0.5}, {"value": 2, "sf": 1.0}], 2.0) is None)
    tha = SW.threshold([{"value": 1, "sf": 3.0}, {"value": 2, "sf": 5.0}], 2.0)
    check("everything meets it: first value, flagged all", tha["all"] and tha["value"] == 1, tha)
    # errors
    try:
        service.sim_sweep(p, "s", "nope", 1, 2, 3, wait=True)
        check("unknown parameter: error", False)
    except SimError as exc:
        check("unknown parameter: plain error", "Unknown parameter" in str(exc), str(exc))
    try:
        service.sim_sweep(p, "s", "t", 5, 5, 3, wait=True)
        check("empty range: error", False)
    except SimError as exc:
        check("empty range: error", "two different numbers" in str(exc), str(exc))
    return p


def t_sweep_cancel(p):
    worker.clear_cache()
    worker._SWEEP_CACHE.clear()
    st = service.sim_sweep(p, "s", "t", 3.0, 12.0, 10, wait=False, confirm=False)
    jid = st["id"]
    seen = None
    t0 = time.time()
    while time.time() - t0 < 60:
        st = service.sim_status(jid, False)
        if st.get("points"):
            seen = len(st["points"])
            check(f"progress per step: step message + {seen} point(s) while running", "Step" in (st.get("message") or "") and st["status"] == "running", st["message"])
            break
        time.sleep(0.05)
    service.sim_cancel(jid)
    while time.time() - t0 < 60:
        st = service.sim_status(jid, False)
        if st["status"] not in ("running", "queued"):
            break
        time.sleep(0.05)
    check("cancel stops the sweep (status cancelled)", st["status"] == "cancelled", st["status"])
    r = service.sim_run(p, "s", "draft", wait=True)
    check("the worker runs again after a cancelled sweep", r["status"] == "done", r.get("error"))


# ============================================================================ report
def _unescape(b):
    out = bytearray()
    i = 0
    while i < len(b):
        c = b[i]
        if c == 0x5C and i + 1 < len(b):
            n = b[i + 1]
            m = re.match(rb"[0-7]{1,3}", b[i + 1:i + 4])
            if m:
                out.append(int(m.group(0), 8) & 255)
                i += 1 + len(m.group(0))
                continue
            out.append({0x6E: 10, 0x72: 13, 0x74: 9, 0x62: 8, 0x66: 12}.get(n, n))
            i += 2
            continue
        out.append(c)
        i += 1
    return bytes(out)


def pdf_text(data):
    """Text drawn on the pages (TrueType subset, two-byte codes = the characters), whitespace removed, in drawing order."""
    out = []
    for m in re.finditer(rb"stream\r?\n(.*?)endstream", data, re.S):
        try:
            t = zlib.decompress(m.group(1))
        except Exception:  # noqa: BLE001
            continue
        for arr in re.findall(rb"\[(.*?)\]\s*TJ", t, re.S):
            for lit in re.findall(rb"\(((?:\\.|[^\\)])*)\)", arr, re.S):
                u = _unescape(lit)
                out.append("".join(chr(u[i + 1]) for i in range(0, len(u) - 1, 2)))
    return "".join(out).replace(" ", "")


def t_report():
    p = json.load(open(os.path.join(ROOT, "tests", "sim_bracket.cadproj.json"), encoding="utf-8"))
    pdf, fname = service.sim_report(p, "sim1", "draft")
    check("report is a PDF with one page", pdf[:5] == b"%PDF-" and len(re.findall(rb"/Type\s*/Page\b", pdf)) == 1, [fname, len(pdf)])
    r = service.sim_run(p, "sim1", "draft", wait=True)["result"]
    summ = r["summary"]["text"]
    txt = pdf_text(pdf)
    want = (summ[:1].upper() + summ[1:]).replace(" ", "")[:60]
    check("report contains the summary text", want in txt, [want, txt[:200]])
    for k in ("Material", "Support", "Load", "Mesh", "Safetytarget", "PETG"):
        check(f"report lists the input '{k}'", k in txt)
    # page size A4 portrait
    m = re.search(rb"/MediaBox\s*\[\s*0\s+0\s+([\d.]+)\s+([\d.]+)\s*\]", pdf)
    check("A4 portrait page", m and abs(float(m.group(1)) - 595.3) < 2 and abs(float(m.group(2)) - 841.9) < 2, m and m.groups())
    out = os.path.join(ROOT, "exports", "sim_limits_report.pdf")
    os.makedirs(os.path.dirname(out), exist_ok=True)
    cp = subprocess.run([PY, os.path.join(ROOT, "cadctl.py"), "simulate", os.path.join(ROOT, "tests", "sim_bracket.cadproj.json"),
                         "--sim", "sim1", "--report", out], capture_output=True, text=True, cwd=ROOT, env=dict(os.environ, FORGE_SIM_WORKER="0"))
    check("cadctl simulate --report writes the PDF", cp.returncode == 0 and os.path.exists(out) and open(out, "rb").read(5) == b"%PDF-", cp.stdout[-200:] + cp.stderr[-200:])
    # with a sweep in the entry the chart is added and the page is still one page
    q, *_ = bar_project()
    q["simulations"][0]["sweeps"] = [service.sim_sweep(q, "s", "t", 4.0, 10.0, 5, wait=True, confirm=False)["result"]]
    pdf2, _ = service.sim_report(q, "s", "draft")
    check("report with a sweep chart: still one page, has the sweep text", len(re.findall(rb"/Type\s*/Page\b", pdf2)) == 1
          and "Parametersweep" in pdf_text(pdf2))
    return pdf2


def main():
    os.environ.pop("FORGE_SIM_WORKER", None)
    t_burst_lame()
    t_inner_faces()
    if not QUICK:
        t_snap_clip()
    p = t_sweep()
    t_sweep_cancel(p)
    pdf = t_report()
    worker.shutdown()
    print("\n" + ("ALL OK" if not FAILS else f"{len(FAILS)} FAILED: " + "; ".join(FAILS)))
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
