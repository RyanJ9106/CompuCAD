"""Sketch profiles and planar body faces as extrude / revolve / sweep / loft input.

Profile spec (feature key `profiles`, default sketch = feature key `sketch`):
- "auto" | "all" | "none"   regions of the feature's sketch (even nesting depth / every region / none)
- [item, ...] where an item is a region index, a legacy [u, v] sample point, or a signature
  {"sample": [u, v], "area": a, "centroid": [u, v], "sketch"?: id}. An item with a `sketch` key picks a region
  of that sketch, so one feature can take coplanar profiles from several sketches; items without it use the
  feature's `sketch` (the legacy format).

API:
- `sketch_profile_faces(state, f, ...)` -> [Profile]  the sketch part of the spec (any profile-based tool)
- `profile_faces(state, f)` -> [Profile]  sketch regions + planar body faces (`f["faces"]`), used by Extrude
- `_faces_from_profiles(state, sketch_id, spec)` / `_profile_faces_with_normals(state, f)`: older helpers, kept.
"""
from __future__ import annotations

from collections import namedtuple

import cadquery as cq

from ..sketchgeo import select_regions
from ..tessellate import face_info
from .refs import ReferenceLost, _lost_msg, resolve_faces
from .state import FeatureError

# face: cq.Face; normal: cq.Vector (sketch normal, or the outward normal of a body face); body: id of the body
# a body face belongs to (None for sketch regions); sketch: sketch id and plane: its Plane (None for body faces)
Profile = namedtuple("Profile", "face normal body sketch plane")


def _sketch(state, sketch_id):
    sk = state.sketches.get(sketch_id)
    if sk is None:
        raise FeatureError(f"Sketch '{sketch_id}' not found or failed")
    return sk


def _faces_from_profiles(state, sketch_id, spec):
    """Regions of one sketch for a profile spec. Returns ([cq.Face], sketch plane)."""
    sk = _sketch(state, sketch_id)
    report = {}
    regions = select_regions(sk["regions"], spec, report)
    if report["lost"]:
        idx = [i for i, _ in report["lost"]]
        n = len(spec) if isinstance(spec, list) else 1
        raise ReferenceLost(_lost_msg("Profile", idx, [w for _, w in report["lost"]], n), {"profiles": idx})
    state.warnings.extend(report["warnings"])
    if not regions:
        raise FeatureError("No closed profiles selected (is the sketch closed?)")
    return [r["face"] for r in regions], sk["plane"]


def _item_sketch(item, default):
    if isinstance(item, dict) and item.get("sketch"):
        return item["sketch"]
    return default


def _coplanar(p1, p2):
    n1, n2 = cq.Vector(*p1.normal), cq.Vector(*p2.normal)
    if abs(n1.dot(n2)) < 1 - 1e-9:
        return False
    gap = abs((cq.Vector(*p2.origin) - cq.Vector(*p1.origin)).dot(n1))
    return gap <= 1e-6 * max(1.0, cq.Vector(*p1.origin).Length, cq.Vector(*p2.origin).Length)


def sketch_profile_faces(state, f, key="profiles", sketch_key="sketch", require_coplanar=True):
    """Sketch regions selected by `f[key]` (see the module doc), as [Profile] in the order of the spec.

    A lost item fails the feature with its index in the original list (`lost: {"profiles": [i]}`); a pick that
    was re-matched to a nearby region is a warning; two picks of the same region count once. With
    `require_coplanar` every sketch must lie in the plane of the first one (one extrude takes coplanar
    profiles) and all profiles get the first sketch's normal."""
    spec = f.get(key, "auto")
    default = f.get(sketch_key)
    if spec == "none":
        return []
    if not isinstance(spec, list):
        if not default:
            raise FeatureError("Select a sketch profile")
        faces, plane = _faces_from_profiles(state, default, spec)
        n = cq.Vector(*plane.normal)
        return [Profile(fc, n, None, default, plane) for fc in faces]
    if not spec:
        raise FeatureError("No closed profiles selected (is the sketch closed?)")
    lost, reasons, out = [], [], []
    first = None
    for i, it in enumerate(spec):
        sid = _item_sketch(it, default)
        if not sid:
            lost.append(i)
            reasons.append("lost")
            continue
        sk = _sketch(state, sid)
        plane = sk["plane"]
        if first is None:
            first = (sid, plane)
        elif require_coplanar and sid != first[0] and not _coplanar(first[1], plane):
            raise FeatureError(f"Profiles must lie in one plane – sketch '{sid}' is not coplanar with sketch "
                               f"'{first[0]}'")
        report = {}
        regs = select_regions(sk["regions"], [it], report)
        if report["lost"]:
            lost.append(i)
            reasons.append(report["lost"][0][1])
            continue
        if report["warnings"]:
            state.warnings.append(f"Profile {i + 1} no longer contains its pick point – re-matched to the nearest "
                                  f"profile")
        for r in regs:
            if not any(r is o[0] for o in out):
                out.append((r, sid, plane))
    if lost:
        raise ReferenceLost(_lost_msg("Profile", lost, reasons, len(spec)), {"profiles": lost})
    if not out:
        raise FeatureError("No closed profiles selected (is the sketch closed?)")
    n0 = cq.Vector(*first[1].normal)
    return [Profile(r["face"], n0 if require_coplanar else cq.Vector(*plane.normal), None, sid, plane)
            for r, sid, plane in out]


def profile_faces(state, f):
    """Extrude input: sketch regions (see `sketch_profile_faces`) and/or planar body faces (`f["faces"]`).

    When body faces are selected, a non-list `profiles` ("auto") is ignored: the faces replace the sketch."""
    out: list = []
    has_faces = bool(f.get("faces") and (f["faces"].get("items") or f["faces"].get("selector")))
    prof = f.get("profiles", "auto")
    if prof != "none" and (isinstance(prof, list) or (f.get("sketch") and not has_faces)):
        out += sketch_profile_faces(state, f)
    if has_faces:
        for bid, fl in resolve_faces(state, f["faces"]).items():
            for fc in fl:
                if fc.geomType() != "PLANE":
                    raise FeatureError("Only planar body faces can be extruded (use Press Pull for curved faces)")
                fi = face_info(fc.wrapped)
                out.append(Profile(fc, cq.Vector(*fi["n"]), bid, None, None))
    if not out:
        raise FeatureError("Select a sketch profile or a planar face")
    return out


def _profile_faces_with_normals(state, f):
    """Older API: [(face, normal, is_body_face)] (see `profile_faces`)."""
    return [(p.face, p.normal, p.body is not None) for p in profile_faces(state, f)]
