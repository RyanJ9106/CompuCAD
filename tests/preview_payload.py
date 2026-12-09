"""Backend checks for the feature preview payload (roadmap F3): build_payload(project, upto, preview=fid).

    .venv/Scripts/python tests/preview_payload.py

Prints one line per check and exits 1 on the first failure.
"""
from __future__ import annotations

import copy
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from cad import service  # noqa: E402

BOX = {"id": "b1", "type": "box", "size": [40, 30, 10], "position": [0, 0, 0], "centered": True, "operation": "new"}
FILLET = {"id": "fl1", "type": "fillet", "edges": {"items": [{"m": [0, -15, 10], "t": "line"}]}, "radius": "2"}
SKETCH = {"id": "sk1", "type": "sketch", "plane": {"ref": "face", "point": [0, 0, 10], "normal": [0, 0, 1]},
          "points": {"p1": [0, 0]}, "entities": [{"id": "c1", "type": "circle", "c": "p1", "r": 5}],
          "constraints": [{"type": "coincident", "a": "p1", "b": "O"}, {"type": "radius", "e": "c1", "value": "5"}]}
CUT = {"id": "ex1", "type": "extrude", "sketch": "sk1", "profiles": "auto", "extent": "distance", "distance": 6,
       "flip": True, "operation": "cut"}
BOSS = {"id": "ex2", "type": "extrude", "sketch": "sk1", "profiles": "auto", "extent": "distance", "distance": 4,
        "operation": "join"}


def project(*feats, rollback=None):
    return {"format": "cadproj", "version": 1, "name": "pv", "parameters": {}, "bodies": {"b1": {"color": "#123456"}},
            "rollback": rollback, "features": [copy.deepcopy(f) for f in feats]}


FAILS = 0


def check(name, cond, detail=""):
    global FAILS
    print(f"{'ok  ' if cond else 'FAIL'} {name}" + (f"  ({detail})" if detail and not cond else ""))
    if not cond:
        FAILS += 1


def status(out, fid):
    return next(f for f in out["features"] if f["id"] == fid)


def main():
    # no preview requested -> no key (old clients unaffected)
    out = service.build_payload(project(BOX, FILLET))
    check("no preview key without preview=", "preview" not in out)

    # fillet, selection active: display = before the fillet, preview = orange result, box ghosted
    out = service.build_payload(project(BOX, FILLET), upto=1, preview="fl1")
    pv = out["preview"]
    plain = service.build_payload(project(BOX, FILLET), upto=1)
    check("fillet before: displayed body is the plain box", out["bodies"][0]["key"] == plain["bodies"][0]["key"]
          and abs(plain["bodies"][0]["stats"]["volume"] - 12000) < 1e-6)
    check("fillet before: mode", pv["mode"] == "before", pv["mode"])
    check("fillet before: real status patched over 'rolledback'", status(out, "fl1")["status"] == "ok", status(out, "fl1"))
    check("fillet before: no tool, no op (modify feature)", pv["tool"] is None and pv["op"] is None)
    check("fillet before: box is modified", pv["modified"] == ["b1"], pv["modified"])
    check("fillet before: one result body with a mesh", len(pv["bodies"]) == 1 and pv["bodies"][0]["mesh"] is not None)
    rb = pv["bodies"][0]
    check("fillet before: result keeps id / appearance colour", rb["id"] == "b1" and rb["color"] == "#123456", rb)
    check("fillet before: result key differs from displayed key", rb["key"] != out["bodies"][0]["key"])
    # 2I: preview bodies are never picked -> triangles only, under their own "pv:" key namespace
    check("fillet before: preview mesh is triangles only, pv: key", rb["key"].startswith("pv:")
          and set(rb["mesh"]) == {"pos", "idx"}, (rb["key"], sorted(rb["mesh"])))

    # result mesh not re-sent when the client has it; after OK the real body gets its full (pickable) mesh
    out2 = service.build_payload(project(BOX, FILLET), have=[rb["key"]], upto=1, preview="fl1")
    check("fillet before: mesh None when client has the key", out2["preview"]["bodies"][0]["mesh"] is None)
    full = service.build_payload(project(BOX, FILLET), have=[rb["key"]])
    check("after OK: displayed body = the previewed result, with a full mesh", "pv:" + full["bodies"][0]["key"] == rb["key"]
          and full["bodies"][0]["mesh"] is not None and "faces" in full["bodies"][0]["mesh"])

    # selection inactive (upto includes the feature): 'after' mode, nothing extra
    out = service.build_payload(project(BOX, FILLET), upto=2, preview="fl1")
    pv = out["preview"]
    check("fillet after: mode", pv["mode"] == "after" and not pv["bodies"] and not pv["modified"], pv)

    # error: radius 50 -> error status reported even though the feature is excluded from the display
    bad = copy.deepcopy(FILLET); bad["radius"] = 50
    out = service.build_payload(project(BOX, bad), upto=1, preview="fl1")
    st, pv = status(out, "fl1"), out["preview"]
    check("fillet r50: error status in features", st["status"] == "error" and st.get("message"), st)
    check("fillet r50: preview status error, nothing to show", pv["status"] == "error" and not pv["bodies"] and not pv["modified"] and pv["tool"] is None)

    # extrude cut: red tool (op cut) + result body in body colour, box ghosted
    out = service.build_payload(project(BOX, SKETCH, CUT), upto=2, preview="ex1")
    pv = out["preview"]
    check("cut before: op cut with a tool mesh", pv["op"] == "cut" and pv["tool"] and pv["tool"].get("pos") and pv["tool"].get("idx"), pv["op"])
    check("cut before: tool mesh has no face/edge descriptors (not pickable)", set(pv["tool"]) == {"pos", "idx"}, set(pv["tool"] or {}))
    check("cut before: box modified + result body", pv["modified"] == ["b1"] and len(pv["bodies"]) == 1)
    check("cut before: displayed box uncut", abs(out["bodies"][0]["stats"]["volume"] - 12000) < 1e-6)

    # extrude join: blue tool only, the original is not ghosted and no result body is sent
    out = service.build_payload(project(BOX, SKETCH, BOSS), upto=2, preview="ex2")
    pv = out["preview"]
    check("join before: tool only", pv["op"] == "join" and pv["tool"] and not pv["bodies"] and not pv["modified"], pv["op"])

    # feature behind the rollback marker
    out = service.build_payload(project(BOX, FILLET, rollback=1), preview="fl1")
    check("rolled back: status rolledback", out["preview"]["status"] == "rolledback")

    # unknown id -> preview None, rebuild unaffected
    out = service.build_payload(project(BOX, FILLET), preview="nope")
    check("unknown preview id", out["preview"] is None and len(out["bodies"]) == 1)

    print("FAILED" if FAILS else "all preview checks passed")
    return 1 if FAILS else 0


if __name__ == "__main__":
    sys.exit(main())
