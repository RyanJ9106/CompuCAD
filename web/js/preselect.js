// standard pre-selection: faces / edges / bodies picked before starting a command become its input.
// One entry per feature type: (f, sel, app) => void, filling the new feature `f` from
//   sel = { faces, edges, bodies (ids), faceItems(hits) -> face items, r6 }   (faces / edges are viewer hits)
// Stored references are the geometric signatures built in selection.js.
import { edgeItem, faceItem, facePlaneSpec, r6 } from './selection.js';
import { faceIsInternal } from './dialogs/fields/cylface.js';
import { detectSize } from './dialogs/iso.js';

export function preselection(hits) {
  const faces = hits.filter((h) => h.kind === 'face'), edges = hits.filter((h) => h.kind === 'edge');
  const bodies = [...new Set(hits.map((h) => h.bodyId).filter(Boolean))];
  const faceItems = (list) => list.map(faceItem);
  return { faces, edges, bodies, faceItems, r6 };
}

const facesInto = (f, s) => { if (s.faces.length) f.faces = { items: s.faceItems(s.faces) }; };

// fillet / chamfer: picked edges, plus each picked face as a live face entry (expanded to its sharp edges by
// the backend on every rebuild, see dialogs/fields/edges.js)
const edgesInto = (f, s) => {
  if (!(s.edges.length || s.faces.length)) return;
  f.edges = { items: s.edges.map((h) => edgeItem(h.info, h.bodyId)) };
  if (s.faces.length) f.edges.faces = s.faceItems(s.faces);
};

const bodiesInto = (f, s) => { if (s.bodies.length) f.bodies = s.bodies; };

// pattern / mirror: picked faces become a Faces pattern of those faces; bodies picked in the browser (or
// edges of them) a Bodies pattern
const patternBodiesInto = (f, s) => {
  if (s.faces.length) { f.patternType = 'faces'; f.faces = { items: s.faceItems(s.faces) }; f.features = []; return; }
  if (s.bodies.length) { f.patternType = 'bodies'; f.bodies = s.bodies; f.features = []; }
};

// the first picked planar face as a face plane spec
const planarFaceSpec = (s) => {
  const pf = s.faces.find((h) => h.info.t === 'plane');
  return pf ? { pf, spec: facePlaneSpec(pf) } : null;
};

export const PRESELECT = {
  press_pull: facesInto,
  draft: facesInto,
  shell: facesInto,
  delete_face: facesInto,
  split_face: facesInto,
  thicken: facesInto,
  extrude: (f, s) => { const pl = s.faces.filter((h) => h.info.t === 'plane'); if (pl.length) { f.faces = { items: s.faceItems(pl) }; f.profiles = 'none'; } },
  fillet: edgesInto,
  chamfer: edgesInto,
  move: bodiesInto,
  scale: bodiesInto,
  split_body: bodiesInto,
  remove: bodiesInto,
  pattern_rect: patternBodiesInto,
  pattern_circ: patternBodiesInto,
  pattern_path: patternBodiesInto,
  align: bodiesInto,
  mirror: patternBodiesInto,
  combine: (f, s) => { if (s.bodies.length > 1) { f.target = s.bodies[0]; f.tools = s.bodies.slice(1); } },
  text: (f, s) => { const pf = planarFaceSpec(s); if (pf) f.plane = pf.spec; },
  hole: (f, s) => {
    const pf = planarFaceSpec(s);
    if (pf) { f.placement = 'face'; f.face = pf.spec; f.points3d = pf.pf.point ? [[pf.pf.point.x, pf.pf.point.y, pf.pf.point.z].map((v) => String(+v.toFixed(3)))] : []; }
  },
  thread: (f, s) => {
    const c = s.faces.find((h) => h.info.t === 'cylinder');
    if (!c) return;
    const it = faceItem(c), internal = faceIsInternal(c);
    if (internal) it.internal = true;
    f.face = it;
    const size = Number.isFinite(c.info.r) ? detectSize(2 * c.info.r, internal) : null;
    if (size) f.size = size;
  },
  axis: (f, s) => {
    if (f.mode && f.mode !== 'ref') return;
    const c = s.faces.find((h) => ['cylinder', 'cone', 'torus'].includes(h.info.t));
    if (c) { f.mode = 'ref'; f.ref = { face: s.faceItems([c])[0] }; } else if (s.edges.length) { f.mode = 'ref'; f.ref = { edge: edgeItem(s.edges[0].info, s.edges[0].bodyId) }; }
  },
  // construction plane / point (2H): the picked face / edge fills the first input of the preset type
  plane: (f, s) => {
    const mode = f.mode || 'offset';
    const pf = planarFaceSpec(s);
    if ((mode === 'offset' || mode === 'midplane') && pf) f.base = pf.spec;
    else if (mode === 'tangent') { const c = s.faces.find((h) => h.info.t === 'cylinder' || h.info.t === 'cone'); if (c) f.face = { kind: 'face', ...faceItem(c) }; }
    else if (mode === 'tangent_at_point' && s.faces.length) f.face = { kind: 'face', ...faceItem(s.faces[0]) };
  },
  point: (f, s) => {
    const e = s.edges.find((h) => h.info.t === 'circle');
    if (f.mode === 'center' && e) f.point = { kind: 'center', edge: edgeItem(e.info, e.bodyId), at: e.info.c && e.info.c.map(r6) };
  },
};
