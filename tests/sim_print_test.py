"""Strength check 7B: 3D-printing awareness (cad/sim/materials.py, worker.py element_scale / run_orient).

    .venv/Scripts/python tests/sim_print_test.py
Checks: transversely isotropic stiffness (symmetric, positive definite, rotates with the layer direction), project material
overrides, old load cases stay isotropic (no print block / plain "Z" = 7.0), a tension bar loaded across its layers is weaker
than the same bar on its side by the Z / XY strength ratio (10 %), infill 20 % deflects more than 100 %, "try orientations"
picks the flat print (layers along the bend) for an L hook, applying it through print.bodies[id].rot.
"""
import json
import os
import sys

import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)
os.environ["FORGE_SIM_WORKER"] = "0"
from cad import service  # noqa: E402
from cad.sim import materials, worker  # noqa: E402

FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{json.dumps(got, default=str)[:300]}]"))
    if not cond:
        FAILS.append(name)


def face(tag, p, n):
    return {"items": [{"tag": tag, "p": p, "n": n}]}


def proj(features, sim, material="PLA", extra=None):
    d = {"format": "cadproj", "version": 1, "name": "t", "units": "mm", "material": material, "parameters": {},
         "features": features, "bodies": {}, "simulations": [sim]}
    d.update(extra or {})
    return d


def run(p, level="normal", orient=False):
    job = service.sim_job(p, None, level, None, orient)
    return worker.run_job(job), job


def t_material():
    m = materials.get("PLA")
    C0 = materials.stiffness(m)
    check("isotropic by default", np.allclose(C0, materials.iso_matrix(3000.0, 0.35)))
    C = materials.stiffness(m, [0, 0, 1], True)
    check("transversely isotropic: symmetric, positive definite", np.allclose(C, C.T) and np.linalg.eigvalsh(C).min() > 0)
    S = np.linalg.inv(C)
    check("E across the layers = Ez, in layer = E", abs(1 / S[2, 2] - 2550) < 1e-6 and abs(1 / S[0, 0] - 3000) < 1e-6,
          [1 / S[2, 2], 1 / S[0, 0]])
    Cx = materials.stiffness(m, [1, 0, 0], True)
    Sx = np.linalg.inv(Cx)
    check("layer direction X: soft axis is X", abs(1 / Sx[0, 0] - 2550) < 1e-6 and abs(1 / Sx[2, 2] - 3000) < 1e-6)
    Cd = materials.stiffness(m, [1, 1, 1], True)
    d = np.ones(3) / np.sqrt(3)
    sig = np.array([d[0] ** 2, d[1] ** 2, d[2] ** 2, d[1] * d[2], d[0] * d[2], d[0] * d[1]])   # d x d (Voigt, shear = tau)
    eps = np.linalg.solve(Cd, sig)                                                            # engineering shear strains
    e_dd = eps[0] * d[0] ** 2 + eps[1] * d[1] ** 2 + eps[2] * d[2] ** 2 + eps[3] * d[1] * d[2] + eps[4] * d[0] * d[2] + eps[5] * d[0] * d[1]
    check("any direction: stress along the layer direction gives 1 / Ez", abs(1 / e_dd - 2550) < 1e-6, 1 / e_dd)
    check("metal: layers ignored", np.allclose(materials.stiffness(materials.get("Steel"), [1, 0, 0], True), materials.stiffness(materials.get("Steel"))))
    p = {"materials": {"PLA": {"E": 4000, "strengthZ": 20}, "MyPLA": {"base": "PETG", "E": 1800}}}
    a = materials.get("PLA", None, p)
    check("project override: value, source", a["E"] == 4000 and a["strengthZ"] == 20 and a["source"] == "project" and a["nu"] == 0.35, a)
    b = materials.get("MyPLA", None, p)
    check("project material on a base", b["E"] == 1800 and b["strength"] == 45.0 and b["source"] == "project" and b["name"] == "MyPLA", b)
    check("table lists overrides with their source", materials.public_table(p)["PLA"]["source"] == "project"
          and materials.public_table()["PLA"]["source"] == "typical")
    f1 = materials.infill_factors(100)
    f2 = materials.infill_factors(20, "gyroid")
    check("infill factors: solid = 1, 20 % < 0.3 stiffness, strength below stiffness", f1 == (1.0, 1.0) and 0.05 < f2[0] < 0.3 and f2[1] < f2[0], f2)


def bar(sim_print, L=100.0, w=10.0, material="PLA", extra=None):
    sim = {"id": "s", "bodies": ["b1"], "material": material,
           # sliders instead of a clamp: the bar contracts freely, so the stress is uniform (no clamp singularity)
           "supports": [{"id": "sx", "kind": "slider", "faces": face("b1/left", [0, 0, 0], [-1, 0, 0])},
                        {"id": "sy", "kind": "slider", "faces": face("b1/front", [L / 2, -w / 2, 0], [0, -1, 0])},
                        {"id": "sz", "kind": "slider", "faces": face("b1/bottom", [L / 2, 0, -w / 2], [0, 0, -1])}],
           "loads": [{"id": "f", "kind": "force", "value": "100 N", "dir": "X", "faces": face("b1/right", [L, 0, 0], [1, 0, 0])}]}
    if sim_print is not None:
        sim["print"] = sim_print
    return proj([{"id": "b1", "type": "box", "size": [L, w, w], "centered": False, "position": [0, -w / 2, -w / 2]}], sim, material, extra)


def t_ratio():
    # tension along X: layers normal to X (bar printed standing up) vs layers normal to Y (on its side)
    across, _ = run(bar({"layerDir": [1, 0, 0]}))
    side, _ = run(bar({"layerDir": [0, 1, 0]}))
    sa, ss = across["summary"], side["summary"]
    ratio = sa["minSafety"]["value"] / ss["minSafety"]["value"]
    ref = 30.0 / 50.0
    err = ratio / ref - 1
    check(f"bar across layers vs on its side: safety {sa['minSafety']['value']:.3g} / {ss['minSafety']['value']:.3g} = {ratio:.3f} "
          f"vs Z/XY strength ratio {ref:.3f} ({100 * err:+.1f} %)", abs(err) <= 0.10)
    check("the weak one fails across the layers, the other in the layer", sa["minSafety"]["mode"] == "across layers" and ss["minSafety"]["mode"] == "in-layer",
          [sa["minSafety"]["mode"], ss["minSafety"]["mode"]])
    check("summary carries in-layer / across-layer factors and the print block",
          sa["minSafetyAcrossLayers"] is not None and sa["minSafetyInLayer"] is not None and sa["print"]["anisotropic"] is True
          and sa["print"]["layerSource"] == "vector")
    check("across-layer stress is reported on the surface", "layer" in across["surface"]["fields"])


def t_old_cases():
    r0, j0 = run(bar(None))
    r1, j1 = run(bar({"layerDir": "Z"}))
    check("no print block: isotropic, same as layerDir Z (7.0)", not j0["print"]["aniso"] and not j1["print"]["aniso"]
          and r0["summary"]["maxDeflection"]["value"] == r1["summary"]["maxDeflection"]["value"]
          and r0["summary"]["minSafety"]["value"] == r1["summary"]["minSafety"]["value"])
    check("old job: C isotropic, solid, infill 100", np.allclose(j0["C"], materials.iso_matrix(3000.0, 0.35)) and j0["print"]["infill"] == 100.0)
    # layerDir "print" with a stored orientation = layered stiffness
    rot = [1, 0, 0, 0, 0, -1, 0, 1, 0]
    p = bar({"layerDir": "print"}, extra={"print": {"bodies": {"b1": {"rot": rot}}}})
    j = service.sim_job(p, None, "draft")
    check("layerDir print: build Z mapped back to model coordinates", j["print"]["aniso"] and j["print"]["layerSource"] == "print"
          and np.allclose(j["layer"], np.array(rot).reshape(3, 3).T @ [0, 0, 1]), j["layer"])
    j = service.sim_job(bar({"layerDir": "print"}), None, "draft")
    check("layerDir print without an orientation: Z, isotropic", j["layer"] == [0.0, 0.0, 1.0] and not j["print"]["aniso"])
    j = service.sim_job(bar({"layerDir": "Z", "stiffness": "layered"}), None, "draft")
    check("stiffness layered forces the layered model", j["print"]["aniso"])
    m = bar({"layerDir": "Z"}, material="Aluminium")
    j = service.sim_job(m, None, "draft")
    check("metal: never layered, infill ignored", not j["print"]["aniso"] and j["print"]["infill"] == 100.0)
    j = service.sim_job(bar({"layerDir": "Z"}, extra={"materials": {"PLA": {"E": 3500}}}), None, "draft")
    check("project material override reaches the job", j["material"]["E"] == 3500 and j["material"]["source"] == "project")


def cant(pr):
    L, b = 100.0, 10.0
    sim = {"id": "s", "bodies": ["b1"], "material": "PLA", "print": pr,
           "supports": [{"id": "fx", "kind": "fixed", "faces": face("b1/left", [0, 0, 0], [-1, 0, 0])}],
           "loads": [{"id": "f", "kind": "force", "value": "10 N", "dir": "-Z", "faces": face("b1/right", [L, 0, 0], [1, 0, 0])}]}
    return proj([{"id": "b1", "type": "box", "size": [L, b, b], "centered": False, "position": [0, -b / 2, -b / 2]}], sim)


def t_infill():
    full, _ = run(cant({"layerDir": [0, 1, 0], "infill": 100, "walls": 2}), "draft")
    part, _ = run(cant({"layerDir": [0, 1, 0], "infill": 20, "walls": 2}), "draft")
    solid, _ = run(cant({"layerDir": [0, 1, 0], "infill": 20, "walls": 2, "solid": True}), "draft")
    df, dp, ds = (x["summary"]["maxDeflection"]["value"] for x in (full, part, solid))
    check(f"infill 20 % deflects more than 100 %: {dp:.4f} vs {df:.4f} mm ({dp / df:.2f}x)", dp > 1.05 * df)
    check("not more than the pure core would (bound)", dp < df / materials.infill_factors(20)[0])
    check("solid flag = 100 %", abs(ds - df) < 1e-9, [ds, df])
    check("summary labels the infill as approximate", part["summary"]["print"]["approximate"] and "approximate" in part["summary"]["text"]
          and not full["summary"]["print"]["approximate"])
    check("20 % infill carries less (safety factor lower)", part["summary"]["minSafety"]["value"] < full["summary"]["minSafety"]["value"])


def hook():
    feats = [{"id": "b1", "type": "box", "size": [6, 10, 40], "centered": False, "position": [0, -5, 0]},
             {"id": "b2", "type": "box", "size": [30, 10, 6], "centered": False, "position": [0, -5, 0], "operation": "join"}]
    sim = {"id": "s", "bodies": ["b1"], "material": "PLA", "print": {"layerDir": "print"},
           "supports": [{"id": "fx", "kind": "fixed", "faces": {"items": [{"p": [3, 0, 40], "n": [0, 0, 1]}]}}],
           "loads": [{"id": "f", "kind": "force", "value": "3 N", "dir": "-Z", "faces": {"items": [{"p": [30, 0, 3], "n": [1, 0, 0]}]}}]}
    return proj(feats, sim, "PLA", {"print": {"printer": {"bed": [256, 256, 256]}}})


def t_orient():
    p = hook()
    r, job = run(p, "draft", orient=True)
    opts = r["options"]
    best = opts[0]
    print("      " + r["summary"]["text"])
    for o in opts:
        print(f"      layers {o['layer']}  safety {o['sf']}  {o['mode']}  support {o['support']}  rank {o['rank']}")
    check("try orientations: several candidates, best first", len(opts) >= 3 and [o["rank"] for o in opts] == list(range(len(opts))))
    check("hook: best = layers normal to the hook plane (Y), i.e. along the bend", abs(best["layer"][1]) > 0.99, best["layer"])
    ups = [o for o in opts if abs(o["layer"][2]) > 0.99]
    check("hook standing up (layers across the bend) is clearly weaker", ups and ups[0]["sf"] < 0.8 * best["sf"] and ups[0]["mode"] == "across layers",
          [ups[0]["sf"] if ups else None, best["sf"]])
    check("current orientation (none = flat on Z) is marked", sum(1 for o in opts if o["current"]) == 1 and r["current"] is not None)
    check("result names the print key; rot is a rotation", r["printKey"] == "b1" and abs(np.linalg.det(np.array(best["rot"]).reshape(3, 3)) - 1) < 1e-9)
    # apply: the stored orientation then gives the layered job with that layer direction
    p["print"]["bodies"] = {r["printKey"]: {"rot": best["rot"]}}
    j = service.sim_job(p, None, "draft")
    check("applying print.bodies[id].rot: the load case's layer direction follows", abs(abs(j["layer"][1]) - 1) < 1e-6 and j["print"]["aniso"], j["layer"])
    r2, _ = run(p, "draft")
    check("then the plain run matches the ranking", abs(r2["summary"]["minSafety"]["value"] - best["sf"]) / best["sf"] < 0.02,
          [r2["summary"]["minSafety"]["value"], best["sf"]])
    # metals: refused
    q = hook()
    q["material"] = "Steel"
    q["simulations"][0]["material"] = "Steel"
    try:
        service.sim_job(q, None, "draft", None, True)
        check("metal: try orientations refused", False)
    except Exception as exc:  # noqa: BLE001
        check("metal: try orientations refused with a message", "layered" in str(exc), str(exc))
    # cache: same request is instant
    rec = worker.start(service.sim_job(hook(), None, "draft", None, True), wait=True)
    rec2 = worker.start(service.sim_job(hook(), None, "draft", None, True), wait=True)
    check("orientation run is cached", rec2["status"] == "done" and rec2["result"].get("cached"))


def main():
    t_material()
    t_ratio()
    t_old_cases()
    t_infill()
    t_orient()
    worker.shutdown()
    print(f"\n{'FAILED: ' + ', '.join(FAILS) if FAILS else 'all checks passed'}")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
