// Geometric signatures of picked references ("robust references v1", matched in cad/core/refs.py and
// cad/sketchgeo.py select_regions). Every place that stores a picked face / edge / profile in a feature
// builds it here, so the backend gets the same keys from dialogs and from preselection:
//   face item        {tag, p (centroid), q (clicked point), n, t, a, r, axis, body}
//   edge item        {ft, m (midpoint), t, len, dir, r, f1, f2 (adjacent face normals), convex, body}
//   face plane spec  {ref: 'face', tag, point, normal, q, body, a, per, xe}  (a / per / xe: Stage 3D faceAnchor)
// Stage 3: `tag` is the face's persistent name (payload faces[i].tag, e.g. "ex1/side/l3") and `ft` the names
// of an edge's two faces; the backend looks them up first and uses the geometry only to choose / fall back.
//   profile item     {sample, area, centroid}   (sketch-plane coordinates)
// Older files hold {p, n} / {m, t} / [u, v]; the backend still accepts them.
//
// Stage 5.0 components: the viewer draws every component at its placement, so a click lands in assembly
// coordinates, while features store references in the frame of the picked body's component (the model geometry
// is never moved). `toComponentFrame(hit)` turns a viewer hit into that frame ONCE (App.handlePick and the
// context menu call it; every builder below calls it again, which is a no-op for a converted hit):
//   hit.point (THREE.Vector3) and hit.p ([x, y, z], snap points) -> inverse placement of the hit's body /
//   sketch / construction point component. The payload data a hit carries (info: face / edge descriptors, nrm:
//   mesh normal) is already in that frame; tags never change. The world values stay on hit.world {point, p}.
import * as THREE from 'three';

export const r6 = (v) => +(+v).toFixed(6);
const v3 = (a) => a.map(r6);
const point3 = (p) => {
  if (!p) return undefined;
  const a = Array.isArray(p) ? p : [p.x, p.y, p.z];
  return a.length === 3 && a.every(Number.isFinite) ? v3(a) : undefined;
};

// placement lookup, set once by the app: (hit) -> THREE.Matrix4 (component -> assembly) | null (identity)
let placementOf = null;
export function setPlacementSource(fn) { placementOf = fn; }

// a viewer hit in the frame of its component (see the header); returns a copy, or the hit itself when it is in
// the root / an unplaced component or was converted already
export function toComponentFrame(hit) {
  if (!hit || hit.local || !placementOf) return hit;
  const M = placementOf(hit);
  if (!M) return hit;
  const inv = M.clone().invert();
  const out = { ...hit, local: true, world: { point: hit.point, p: hit.p } };
  if (hit.point && hit.point.isVector3) out.point = hit.point.clone().applyMatrix4(inv);
  if (Array.isArray(hit.p) && hit.p.length === 3) out.p = new THREE.Vector3(...hit.p).applyMatrix4(inv).toArray();
  return out;
}

// a viewer face hit -> face item
export function faceItem(hit) {
  hit = toComponentFrame(hit);
  const i = hit.info;
  const it = { p: v3(i.p), n: v3(i.n || [0, 0, 0]) };
  if (typeof i.tag === 'string' && i.tag) it.tag = i.tag;
  const q = point3(hit.point);
  if (q) it.q = q;
  if (i.t) it.t = i.t;
  if (Number.isFinite(i.a)) it.a = r6(i.a);
  if (Number.isFinite(i.r)) it.r = r6(i.r);
  if (i.axis) it.axis = v3(i.axis);
  if (hit.bodyId) it.body = hit.bodyId;
  return it;
}

// a body edge descriptor (viewer hit .info or body.data.edges[i]) -> edge item
export function edgeItem(info, bodyId) {
  const it = { m: v3(info.m), t: info.t };
  if (Array.isArray(info.ft) && info.ft.length === 2 && info.ft.every((x) => typeof x === 'string' && x)) it.ft = info.ft.slice();
  if (Number.isFinite(info.len)) it.len = r6(info.len);
  if (info.dir) it.dir = v3(info.dir);
  if (Number.isFinite(info.r)) it.r = r6(info.r);
  if (info.f1) it.f1 = v3(info.f1);
  if (info.f2) it.f2 = v3(info.f2);
  if (typeof info.convex === 'boolean') it.convex = info.convex;
  if (bodyId) it.body = bodyId;
  return it;
}

// body id -> payload edges of that body (set once by the app: setBodyEdgeSource)
let edgeSource = null;
export function setBodyEdgeSource(fn) { edgeSource = fn; }

// Stage 3D: what a sketch / hole on a face needs to follow the face when the part is moved or rotated
// (cad/core/refs.py face_motion): the face area `a`, its perimeter `per` (sum of the exact edge lengths) and one
// boundary edge `xe` {ft: [face name, neighbour name], m, len, d} (the longest straight one with names).
// null when the face has no name or its edges are unknown (the spec then works as before).
export function faceAnchor(info, edges) {
  if (!info || typeof info.tag !== 'string' || !info.tag || !Array.isArray(info.fe) || !Array.isArray(edges)) return null;
  let per = 0, best = null;
  for (const j of info.fe) {
    const e = edges[j];
    if (!e || !Number.isFinite(e.len)) return null;
    per += e.len;
    const named = Array.isArray(e.ft) && e.ft.length === 2 && e.ft.every((x) => typeof x === 'string' && x) &&
      e.ft.includes(info.tag) && e.ft[0] !== e.ft[1] && Array.isArray(e.m);
    if (!named) continue;
    const rank = (x) => [x.t === 'line' ? 1 : 0, x.len];
    if (!best || rank(e)[0] > rank(best)[0] || (rank(e)[0] === rank(best)[0] && e.len > best.len)) best = e;
  }
  if (!best || !(per > 0)) return null;
  const xe = { ft: best.ft.slice(), m: v3(best.m), len: r6(best.len) };
  if (Array.isArray(best.dir)) xe.d = v3(best.dir);
  const out = { per: r6(per), xe };
  if (Number.isFinite(info.a)) out.a = r6(info.a);
  return out;
}

// a planar viewer face hit -> plane spec re-attached to that face on rebuild (+ faceAnchor keys: it follows the
// face when the part is moved)
export function facePlaneSpec(hit) {
  hit = toComponentFrame(hit);
  const s = { ref: 'face', point: v3(hit.info.p), normal: v3(hit.info.n) };
  if (typeof hit.info.tag === 'string' && hit.info.tag) s.tag = hit.info.tag;
  const q = point3(hit.point);
  if (q) s.q = q;
  if (hit.bodyId) s.body = hit.bodyId;
  const anc = s.tag && edgeSource && hit.bodyId ? faceAnchor(hit.info, edgeSource(hit.bodyId)) : null;
  if (anc) Object.assign(s, anc);
  return s;
}

// a profile hit -> profile item; `sketches` = payload.sketches (for the region's area / centroid)
export function profileItem(hit, sketches) {
  const sk = sketches && sketches[hit.sketch];
  const r = sk && sk.regions && sk.regions[hit.index];
  const it = { sample: hit.sample.map(r6) };
  if (r && Number.isFinite(r.area)) it.area = r6(r.area);
  if (r && r.centroid) it.centroid = r.centroid.map(r6);
  return it;
}

// [u, v] of a stored profile entry (legacy [u, v] or a profile item)
export const profileSample = (s) => (Array.isArray(s) ? s : s && s.sample);

const near = (a, b, tol) => !!a && !!b && Math.hypot(a[0] - b[0], a[1] - b[1], (a[2] || 0) - (b[2] || 0)) < tol;
// does a stored item refer to this hit's face / edge / profile (for toggling a pick off again)?
export const sameFace = (it, info) => near(it.p, info.p, 1e-5);
export const sameEdge = (it, info) => near(it.m, info.m, 1e-5);
export const sameProfile = (s, sample) => near(profileSample(s), sample, 1e-6);
