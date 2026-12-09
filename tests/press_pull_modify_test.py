"""Stage 3 / 3A Press Pull "Modify Existing Feature" (cad/features/press_pull_modify.py): checks the regression
corpus cannot express.

    .venv/Scripts/python tests/press_pull_modify_test.py

- expression edits keep parameters ("h" -> "h + 5", "2*w" -> "(2*w) - 1"), numbers stay numbers
- the status carries offsetResolved / modify (feature, path, value, from, to) and an info note
- writing the edits into the project (what the dialog's OK does) gives the same bodies as the virtual edit
- the result bodies keep their face names (a later reference by name still works)
- the preview payload shows the changed body ('before' mode)
- legacy press pulls (no offsetType / 'auto' / 'offset') still make a new offset
"""
from __future__ import annotations

import copy
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cad import model, service  # noqa: E402
from cad.core import naming  # noqa: E402
from cad.features import press_pull_modify as pm  # noqa: E402

FAILS = []


def check(msg, cond):
    print(("PASS " if cond else "FAIL ") + msg)
    if not cond:
        FAILS.append(msg)


def rect(id, plane, x0, y0, x1, y1):
    return {"id": id, "type": "sketch", "plane": plane,
            "points": {"a": [x0, y0], "b": [x1, y0], "c": [x1, y1], "d": [x0, y1]},
            "entities": [{"id": "l1", "type": "line", "p1": "a", "p2": "b"},
                         {"id": "l2", "type": "line", "p1": "b", "p2": "c"},
                         {"id": "l3", "type": "line", "p1": "c", "p2": "d"},
                         {"id": "l4", "type": "line", "p1": "d", "p2": "a"}],
            "constraints": []}


def project(dist="h", ot="modify", d=5, extra=()):
    return {"parameters": {"h": {"expr": "10"}, "w": {"expr": "4"}},
            "features": [rect("s1", "XY", 0, 0, 40, 30),
                         {"id": "e1", "type": "extrude", "sketch": "s1", "profiles": "auto", "distance": dist,
                          "operation": "new"},
                         {"id": "pp", "type": "press_pull", "offsetType": ot, "distance": d,
                          "faces": {"items": [{"p": [20, 15, 10], "n": [0, 0, 1]}]}}, *extra]}


def vol(state, bid):
    return state.body(bid)["shape"].Volume()


def main():
    # expressions
    check("expr: number", pm.expr_add(10, 5, 10) == 15 and pm.expr_add("10", -2.5, 10) == 7.5)
    check("expr: identifier", pm.expr_add("h", 5, 10) == "h + 5")
    check("expr: compound", pm.expr_add("2*w", -1, 8) == "(2*w) - 1")
    check("expr: missing value uses the current one", pm.expr_add(None, 1, 3.4) == 4.4)

    # status + parameter-preserving edit
    st, sts, _v, _e = model.rebuild(project())
    s = sts[-1]
    check("modify: status ok", s["status"] == "ok")
    check("modify: offsetResolved", s.get("offsetResolved") == "modify")
    m = (s.get("modify") or [{}])[0]
    check("modify: edit e1.distance = 'h + 5' (10 -> 15)",
          m.get("feature") == "e1" and m.get("path") == ["distance"] and m.get("value") == "h + 5"
          and m.get("from") == 10 and m.get("to") == 15)
    check("modify: info note", "e1 distance 10 → 15" in (s.get("info") or ""))
    check("modify: volume 40x30x15", abs(vol(st, "e1") - 18000) < 1e-6)
    tags = naming.body_tags(st.body("e1"))
    check("modify: the result keeps its face names", tags is not None and any("e1/end" in t for t in tags))

    # the dialog's OK: edits written into the features, press pull removed -> same result
    proj = project()
    feats = proj["features"]
    direct = {**proj, "features": pm.apply_edits(feats[:2], s["modify"])}
    check("OK edit: project feature gets the expression", direct["features"][1]["distance"] == "h + 5")
    st2, sts2, _v, _e = model.rebuild(direct)
    check("OK edit == virtual edit", all(x["status"] == "ok" for x in sts2) and abs(vol(st2, "e1") - 18000) < 1e-6)
    p2 = copy.deepcopy(direct)
    p2["parameters"]["h"] = {"expr": "20"}
    st3, _s, _v, _e = model.rebuild(p2)
    check("OK edit follows the parameter (h = 20 -> 25 tall)", abs(vol(st3, "e1") - 30000) < 1e-6)

    # a later feature references the pulled top by name: still found after the modify
    later = {"id": "pp2", "type": "press_pull", "offsetType": "offset", "distance": 1,
             "faces": {"items": [{"tag": "e1/end", "p": [20, 15, 10], "n": [0, 0, 1]}]}}
    st4, sts4, _v, _e = model.rebuild(project(extra=[later]))
    check("later name reference after a modify", sts4[-1]["status"] in ("ok", "warning")
          and abs(vol(st4, "e1") - 40 * 30 * 16) < 1e-6)

    # legacy offset types are untouched
    for ot in (None, "auto", "offset"):
        p = project(dist=10, ot=ot)
        if ot is None:
            del p["features"][2]["offsetType"]
        st5, sts5, _v, _e = model.rebuild(p)
        check(f"legacy offsetType {ot!r}: new offset, feature unchanged",
              sts5[-1]["status"] == "ok" and "modify" not in sts5[-1] and abs(vol(st5, "e1") - 18000) < 1e-6
              and p["features"][1]["distance"] == 10)

    # preview payload ('before' mode: the press pull rolled back while its dialog picks faces)
    out = service.build_payload(project(dist=10), upto=2, preview="pp")
    pv = out.get("preview") or {}
    check("preview: status ok + changed body drawn", pv.get("status") == "ok" and pv.get("bodies")
          and pv.get("modified") == ["e1"])
    fst = next(x for x in out["features"] if x["id"] == "pp")
    check("preview: the dialog gets the modify edits", fst.get("offsetResolved") == "modify"
          and fst.get("modify", [{}])[0].get("to") == 15)

    # a failing edit names the feature that breaks
    p = project(dist=10, d=-10)
    _st, sts6, _v, _e = model.rebuild(p)
    check("edit to zero distance errors with the reason", sts6[-1]["status"] == "error"
          and "e1" in (sts6[-1].get("message") or ""))

    print(f"\n{len(FAILS)} failure(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
