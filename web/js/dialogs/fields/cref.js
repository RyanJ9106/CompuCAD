// Construction reference (2H, Construct > Plane / Axis / Point dialogs): one canvas pick, stored in the format
// cad/features/construct.py reads. Schema options:
//   as: 'plane'   plane spec: 'XY' | {ref: 'plane', id} | {ref: 'face', point, normal, q, body} (origin /
//                 construction plane or planar face)
//       'line'    axis spec: {edge: edge item} (straight edge) | {entity, sketch} (sketch line) | {world: 'X'} |
//                 {axis: id}; with accept 'axisface' also {face: face item} (cylinder / cone / torus axis) and
//                 circular edges ({edge}, their axis)
//       'face'    {kind: 'face', ...face item} (any face; q = the clicked point). With accept 'plane' a
//                 construction / origin plane is stored as a plane spec instead.
//       'point'   point ref: {kind: 'vertex', p, body} | {kind: 'center', edge: edge item, at} |
//                 {kind: 'sketch', sketch, point, at} | {kind: 'cpoint', id} | {kind: 'origin'}
//       'center'  {kind: 'center', edge: circular edge item | face: sphere / torus / planar face item, at}
//   accept: ['axisface']  (as 'line') cylinder / cone / torus faces too;  ['plane'] (as 'face') planes too
//   faceTypes: ['cylinder', 'cone']  (as 'face') allowed surface types
//   optional: true        an empty value is fine (summary says so)
//   prompt: 'Select …'    summary text while empty
// Every option may also be a function of the feature (f) => value, so one field can serve several modes.
// After a pick the next empty selection field of the dialog becomes active (selection flow).
import { edgeItem, faceItem, facePlaneSpec, r6 } from '../../selection.js';
import { activeField } from '../util.js';

const SEL_TYPES = new Set(['cref', 'path']);
const has = (fd, k) => (fd.accept || []).includes(k);
const OPTS = ['as', 'accept', 'faceTypes', 'optional', 'prompt'];
// the field's options for the current feature values
export function crefOpts(fd, f) {
  const o = { ...fd };
  for (const k of OPTS) if (typeof o[k] === 'function') o[k] = o[k](f);
  return o;
}
const rootF = (dlg) => (dlg.root || dlg).f;

// ---------------------------------------------------------------- labels
const featName = (app, id) => { const f = app.project.features.find((x) => x.id === id); return f ? f.name || f.id : id; };

export function crefLabel(app, v) {
  if (v == null || v === '') return null;
  if (typeof v === 'string') return `${v} plane`;
  if (Array.isArray(v)) return `Point (${v.map((x) => +(+app.evalExpr(x)).toFixed(2)).join(', ')})`;
  if (v.ref === 'face') return 'Face of ' + (v.body ? app.bodyName(v.body) : 'body');
  if (v.ref === 'plane') return 'Plane ' + featName(app, v.id);
  if (v.ref) return `${v.ref} plane` + (v.offset ? ` +${v.offset}` : '');
  if (v.world) return `${String(v.world).toUpperCase()} axis`;
  if (v.axis) return 'Axis ' + featName(app, v.axis);
  if (v.entity) return `Sketch line ${v.entity}`;
  if (v.edge && !v.kind) return v.edge.t === 'circle' ? 'Circular edge axis' : 'Edge';
  if (v.face && !v.kind) return `${cap(v.face.t || 'cylinder')} axis`;
  if (v.kind === 'face') return `Face (${v.t || '?'}) of ${v.body ? app.bodyName(v.body) : 'body'}`;
  if (v.kind === 'vertex') return 'Vertex';
  if (v.kind === 'center') return v.edge ? 'Circle centre' : `Centre of ${v.face && v.face.t ? v.face.t : 'face'}`;
  if (v.kind === 'sketch') return `Sketch point ${v.point}`;
  if (v.kind === 'cpoint') return 'Point ' + featName(app, v.id);
  if (v.kind === 'origin') return 'Origin';
  return 'Reference';
}
const cap = (s) => s.charAt(0).toUpperCase() + s.slice(1);

const PROMPT = {
  plane: 'Select a plane or planar face',
  line: 'Select an edge, sketch line or axis',
  face: 'Select a face',
  point: 'Select a point',
  center: 'Select a circular edge, sphere or torus',
};
const prompt = (fd) => fd.prompt || (fd.as === 'line' && has(fd, 'axisface') ? 'Select a cylinder, cone, torus or edge' : PROMPT[fd.as] || 'Select');

// ---------------------------------------------------------------- hit -> value
function planeFromHit(hit) {
  if (hit.kind === 'plane') return hit.name ? hit.name : { ref: 'plane', id: hit.id };
  if (hit.kind === 'face' && hit.info && hit.info.t === 'plane') return facePlaneSpec(hit);
  return null;
}

function lineFromHit(fd, hit) {
  if (hit.kind === 'axis') return hit.name ? { world: String(hit.name).toUpperCase() } : hit.id ? { axis: hit.id } : null;
  if (hit.kind === 'sketchline') return { entity: hit.entity, sketch: hit.sketch };
  if (hit.kind === 'edge' && hit.info) {
    if (hit.info.t === 'line') return { edge: edgeItem(hit.info, hit.bodyId) };
    if (hit.info.t === 'circle' && has(fd, 'axisface')) return { edge: edgeItem(hit.info, hit.bodyId) };
  }
  if (hit.kind === 'face' && hit.info && has(fd, 'axisface') && ['cylinder', 'cone', 'torus'].includes(hit.info.t)) return { face: faceItem(hit) };
  return null;
}

function faceFromHit(fd, hit) {
  if (hit.kind === 'plane' && has(fd, 'plane')) return planeFromHit(hit);
  if (hit.kind !== 'face' || !hit.info) return null;
  if (fd.faceTypes && !fd.faceTypes.includes(hit.info.t)) return null;
  return { kind: 'face', ...faceItem(hit) };
}

function pointFromHit(app, fd, hit) {
  if (hit.kind === 'point') {
    const at = hit.p.map(r6);
    if (hit.src === 'vertex') return { kind: 'vertex', p: at, body: hit.bodyId };
    if (hit.src === 'origin') return { kind: 'origin' };
    if (hit.src === 'cpoint') return { kind: 'cpoint', id: hit.id };
    if (hit.src === 'sketch') return { kind: 'sketch', sketch: hit.sketch, point: hit.pointId, at };
    if (hit.src === 'center') {
      const b = app.viewer.bodies.get(hit.bodyId), ed = b && b.data.edges[hit.edge];
      return ed ? { kind: 'center', edge: edgeItem(ed, hit.bodyId), at } : null;
    }
    return null;
  }
  if (hit.kind === 'edge' && hit.info) {
    if (hit.info.t === 'circle' && hit.info.c) return { kind: 'center', edge: edgeItem(hit.info, hit.bodyId), at: hit.info.c.map(r6) };
    if (fd.as === 'point' && hit.info.a && hit.info.b && hit.point) {  // a straight edge: its nearer end
      const q = hit.point, a = hit.info.a, b = hit.info.b;
      const near = Math.hypot(a[0] - q.x, a[1] - q.y, a[2] - q.z) <= Math.hypot(b[0] - q.x, b[1] - q.y, b[2] - q.z) ? a : b;
      return { kind: 'vertex', p: near.map(r6), body: hit.bodyId };
    }
  }
  if (fd.as === 'center' && hit.kind === 'face' && hit.info && ['sphere', 'torus', 'plane'].includes(hit.info.t)) {
    return { kind: 'center', face: faceItem(hit) };
  }
  return null;
}

export function crefFromHit(app, fd, hit) {
  if (!hit) return null;
  if (fd.as === 'plane') return planeFromHit(hit);
  if (fd.as === 'line') return lineFromHit(fd, hit);
  if (fd.as === 'face') return faceFromHit(fd, hit);
  if (fd.as === 'point' || fd.as === 'center') return pointFromHit(app, fd, hit);
  return null;
}

// world position of a point ref, for highlights (null when unknown here)
export function crefPoint(app, v) {
  if (!v) return null;
  if (Array.isArray(v)) { const p = v.map((x) => app.evalExpr(x)); return p.every(Number.isFinite) ? p : null; }
  if (v.kind === 'origin') return [0, 0, 0];
  if (v.kind === 'vertex') return v.p;
  if (v.kind === 'cpoint') return (app.payload && app.payload.points && app.payload.points[v.id]) || null;
  return v.at || null;
}

function empty(v) { return v == null || v === '' || (Array.isArray(v) && !v.length); }

export default {
  select: true,
  summary(dlg, fd) {
    fd = crefOpts(fd, rootF(dlg));
    const v = dlg.f[fd.key];
    return crefLabel(dlg.app, v) || (fd.optional ? `${prompt(fd)} (optional)` : prompt(fd));
  },
  clear(dlg, fd) { delete dlg.f[fd.key]; },
  pickMode(dlg, fd) {
    fd = crefOpts(fd || activeField(dlg), rootF(dlg));
    if (fd.as === 'plane') return { planes: true, faces: true };
    if (fd.as === 'line') return { edges: true, axes: true, sketchLines: true, faces: has(fd, 'axisface') };
    if (fd.as === 'face') return { faces: true, planes: has(fd, 'plane') };
    if (fd.as === 'point') return { points: { vertex: true, center: true, sketch: true, origin: true, cpoint: true }, edges: true };
    if (fd.as === 'center') return { points: { center: true }, edges: true, faces: true };
    return {};
  },
  pick(dlg, fd, hit) {
    fd = crefOpts(fd, rootF(dlg));
    const v = crefFromHit(dlg.app, fd, hit);
    if (!v) { dlg.app.toast(prompt(fd).replace(/^Select/, 'Pick'), 'err'); return false; }
    dlg.f[fd.key] = v;
    // selection flow: go on to the next empty selection of the dialog
    const root = dlg.root || dlg;
    const fields = root.def.fields.filter((x) => (!x.show || x.show(root.f)) && SEL_TYPES.has(x.type));
    const i = fields.findIndex((x) => x.key === fd.key);
    const next = fields.slice(i + 1).find((x) => !crefOpts(x, root.f).optional && empty(root.f[x.key]));
    if (next) root.activeField = next.key;
    return true;
  },
  highlights(dlg, fd, out) {
    fd = crefOpts(fd, rootF(dlg));
    const v = dlg.f[fd.key], app = dlg.app;
    if (empty(v)) return;
    if (typeof v === 'string') { out.push({ kind: 'plane', name: v }); return; }
    if (v.ref === 'plane') { out.push({ kind: 'plane', id: v.id }); return; }
    if (v.ref && !v.point) { out.push({ kind: 'plane', name: v.ref }); return; }
    if (v.ref === 'face') { const h = app.matchFace({ p: v.point, n: v.normal }); if (h) out.push(h); return; }
    if (v.world) { out.push({ kind: 'axis', name: String(v.world).toUpperCase() }); return; }
    if (v.axis) { out.push({ kind: 'axis', id: v.axis }); return; }
    const face = v.kind === 'face' ? v : !v.kind && v.face ? v.face : v.kind === 'center' && v.face ? v.face : null;
    if (face) { const h = app.matchFace({ p: face.p, n: face.t === 'plane' ? face.n : undefined }); if (h) out.push(h); }
    const edge = !v.kind && v.edge ? v.edge : v.kind === 'center' && v.edge ? v.edge : null;
    if (edge) { const h = app.matchEdge(edge); if (h) out.push(h); }
    if (fd.as === 'point' || fd.as === 'center') { const p = crefPoint(app, v); if (p) out.push({ kind: 'point', p }); }
  },
};
