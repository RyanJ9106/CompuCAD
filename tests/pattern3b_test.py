"""Stage 3 / 3B pattern / mirror checks the regression corpus cannot express.

    .venv/Scripts/python tests/pattern3b_test.py

- feature_of_tag: a face name -> the feature that generated it (pattern / mirror instance copies belong to the
  pattern; neighbour families inside (...) and move copies are ignored)
- rebuild() records a before/after delta only for features without a tool body (fillet yes; extrude, sketch,
  move no), and the delta parts are computed once (memoised on the tool entry)
- the faces of a patterned fillet carry the fillet's names with the pattern's instance suffix
- a rebuild with an extra (unused) parameter gives the same patterned body
"""
from __future__ import annotations

import copy
import json
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from cad import model  # noqa: E402
from cad.core import naming  # noqa: E402
from cad.features.pmm_delta import feature_of_tag  # noqa: E402

FAILS = []
ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def check(cond, msg):
    print(("ok    " if cond else "FAIL  ") + msg)
    if not cond:
        FAILS.append(msg)


def provenance():
    feats = [{"id": "b1", "type": "box"}, {"id": "ex1", "type": "extrude"}, {"id": "fl1", "type": "fillet"},
             {"id": "pt1", "type": "pattern_rect"}, {"id": "mr1", "type": "mirror"}, {"id": "mv1", "type": "move"},
             {"id": "sk1", "type": "sketch"}]
    cases = [
        ("b1/top", "b1"),
        ("ex1/side/l3#2", "ex1"),
        ("ex1/side/sk1:l3", "ex1"),                      # several sketches: sk1 is not a pattern
        ("ex1/side/l3@pt1:2", "pt1"),
        ("ex1/side/l3@pt1:1.0", "pt1"),
        ("ex1/side/l3@pt1:1@mr1:1", "mr1"),               # mirror of a pattern instance: the outer copy
        ("ex1@pt1:2/side/l3", "pt1"),                     # pattern "adjust" re-run
        ("fl1/blend(ex1/side/l1@pt1:1,b1/top)", "fl1"),   # neighbours name the pattern: ignored
        ("b1/top@mv1", "b1"),                            # move copy: not a pattern
        ("zz/top", None),
        ("", None),
        (None, None),
    ]
    for tag, want in cases:
        got = feature_of_tag(tag, feats)
        check(got == want, f"feature_of_tag({tag!r}) = {got!r} (want {want!r})")


def deltas():
    p = json.load(open(os.path.join(ROOT, "tests/regress/pattern3b_fillet_delta.cadproj.json"), encoding="utf-8"))
    p.pop("expect", None)
    st, sts, _v, _e = model.rebuild(copy.deepcopy(p))
    check(all(s["status"] == "ok" for s in sts), f"fillet delta project builds ok: {[s['status'] for s in sts]}")
    fl = st.tools.get("fl1") or {}
    check(fl.get("shape") is None and bool(fl.get("delta")), "fillet: tool entry with a recorded delta, no tool shape")
    check("delta" not in (st.tools.get("boss") or {}), "extrude (has a tool body): no delta recorded")
    check("skb" not in st.tools, "sketch: nothing recorded")
    parts = fl["delta"].get("parts")
    check(parts is not None and [op for _s, op, _t in parts] == ["cut"], f"convex fillet delta = one cut part: {parts and [op for _s, op, _t in parts]}")
    tags = {t for tt in naming.body_tags(st.body("plate")) for t in tt}
    blend = sorted(t for t in tags if t.startswith("fl1/blend("))
    check(len(blend) == 12 and sum("@pt1:" in t for t in blend) == 8,
          f"patterned fillet faces keep the fillet's names + instance suffix ({len(blend)} blend names)")
    v0 = st.body("plate")["shape"].Volume()
    # a parameter used only by a later feature: the pattern comes from the cache, same body
    p2 = copy.deepcopy(p)
    p2["parameters"]["zz"] = {"expr": "1"}
    st2, sts2, _v, _e = model.rebuild(p2)
    check(abs(st2.body("plate")["shape"].Volume() - v0) < 1e-6, "rebuild with another parameter set: same volume")
    # a move does not record a delta (it cannot be patterned)
    p3 = copy.deepcopy(p)
    p3["features"].append({"id": "mv", "type": "move", "bodies": ["plate"], "moveType": "translate", "translate": [1, 0, 0]})
    st3, _s, _v, _e = model.rebuild(p3)
    check("delta" not in (st3.tools.get("mv") or {}), "move: no delta recorded")


def main():
    provenance()
    deltas()
    print("PASSED" if not FAILS else f"FAILED: {len(FAILS)} check(s)")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
