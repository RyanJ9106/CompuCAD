"""Fillet / chamfer live selection sets (Stage 3 / 3C) - the checks the regression corpus cannot express.

    .venv/Scripts/python tests/fillet_live_test.py

  - owner(): which feature a face name belongs to (creator; pattern / mirror / move copies belong to the copy);
  - a deleted feature in a selection set is a lost reference (`lost.features`, `lost.sets.0.features`);
  - the max-size searches (fillet / chamfer bisection, shell max thickness, draft max angle) are keyed on the
    geometry, not on the OCCT shape object: after any parameter edit (the whole timeline is rebuilt, the
    bodies are new shapes with the same geometry) an erroring feature reuses the cached answer instead of
    bisecting again (Stage 1 open issue: 2-3 s per error rebuild);
  - shape_fingerprint tells different geometry apart.
Exit code 0 when every check passes.
"""
import copy
import json
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
from cad import model  # noqa: E402
from cad.core.geom import shape_fingerprint  # noqa: E402
from cad.features import fillet_chamfer as fc  # noqa: E402
from cad.features import shell_draft as sd  # noqa: E402

ROOT = os.path.join(os.path.dirname(__file__), "..")
FAILS = []


def check(name, cond, got=None):
    print(("ok    " if cond else "FAIL  ") + name + ("" if got is None else f"   [{got}]"))
    if not cond:
        FAILS.append(name)


def status(stats, fid):
    return next(s for s in stats if s["id"] == fid)


def counted(mod, name, fn):
    """Run fn() while counting calls of mod.name; returns (result, calls)."""
    calls = {"n": 0}
    orig = getattr(mod, name)

    def wrap(*a, **k):
        calls["n"] += 1
        return orig(*a, **k)
    setattr(mod, name, wrap)
    try:
        return fn(), calls["n"]
    finally:
        setattr(mod, name, orig)


def load(name):
    with open(os.path.join(ROOT, "tests", "regress", name + ".cadproj.json"), encoding="utf-8") as fh:
        p = json.load(fh)
    p.pop("expect", None)
    return p


def main():
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(errors="replace")
    # --- owner()
    for tag, want in (("ex1/side/l3", "ex1"), ("ex1/side/l3#2", "ex1"), ("ex1/end@pt1:1.0", "pt1"),
                      ("b1/top@mv", "mv"), ("ex1/side/c1@pt1:1.0@mv", "mv"), ("ex1@pt1:2/end", "pt1"),
                      ("h1/0/wall", "h1"), ("fl1/blend(b1/top,b1/front)", "fl1"), ("", "")):
        check(f"owner({tag!r}) = {want!r}", fc.owner(tag) == want, fc.owner(tag))

    # --- lost feature references in the status
    p = load("fillet_features_errors")
    _s, stats, *_ = model.rebuild(copy.deepcopy(p))
    check("deleted feature alone: error with lost.features [0]", status(stats, "f_gone").get("lost") == {"features": [0]},
          status(stats, "f_gone"))
    check("deleted + good feature: warning with lost.features [0]", status(stats, "f_mixed2").get("lost") == {"features": [0]},
          status(stats, "f_mixed2"))
    p2 = load("fillet_features_boss_live")
    fl1 = next(f for f in p2["features"] if f["id"] == "fl1")
    fl1["sets"] = [{"edges": {"items": []}, "features": ["gone", "ex1"], "radius": "1"}]
    fl1["features"] = []
    fl1["edges"] = {"items": [], "selector": ">Z", "body": "b1"}
    _s, stats, *_ = model.rebuild(p2)
    st = status(stats, "fl1")
    check("lost feature in a sets row: lost['sets.0.features']", st.get("lost") == {"sets.0.features": [0]}
          and st["status"] == "warning" and "set 2" in st.get("message", ""), st)

    # --- max-size searches survive a full rebuild (unrelated parameter edit)
    cases = [
        ("base_fillet_too_large", "fl1", fc, "_build"),
        ("chamfer_too_large", "ch", fc, "_build"),
        ("shell_too_thick", "sh", sd, "_shell_ok"),
        ("draft_filleted_too_steep", "dr", sd, "_draft_once"),
    ]
    for name, fid, mod, fn in cases:
        p = load(name)
        p.setdefault("parameters", {})["zz_unrelated"] = {"expr": "1"}
        res1, n1 = counted(mod, fn, lambda: model.rebuild(copy.deepcopy(p)))
        p["parameters"]["zz_unrelated"]["expr"] = "2"      # new cumulative hash: every feature runs again
        res2, n2 = counted(mod, fn, lambda: model.rebuild(copy.deepcopy(p)))
        stats1, stats2 = res1[1], res2[1]
        m1, m2 = status(stats1, fid).get("message"), status(stats2, fid).get("message")
        check(f"{name}: same error after a parameter edit", status(stats2, fid)["status"] == "error" and m1 == m2, (m1, m2))
        check(f"{name}: max-size search reused ({fn}: {n1} calls first, {n2} after the edit)", n2 < n1 and n2 <= 3, (n1, n2))

    # --- fingerprints
    import cadquery as cq
    a = cq.Workplane().box(40, 30, 10).val()
    b = cq.Workplane().box(40, 30, 10).val()
    c = cq.Workplane().box(40, 30, 10.5).val()
    d = cq.Workplane().box(40, 30, 10).translate((1, 0, 0)).val()
    check("same geometry, different shapes: same fingerprint", shape_fingerprint(a) == shape_fingerprint(b))
    check("other size: other fingerprint", shape_fingerprint(a) != shape_fingerprint(c))
    check("moved: other fingerprint", shape_fingerprint(a) != shape_fingerprint(d))

    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
