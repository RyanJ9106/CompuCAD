// Point / frame reference pick (Move "Point to Point", Align From / To; roadmap Stage 2 / 2G). Stores a tagged
// reference that the backend re-resolves on every rebuild (cad/features/pmm_refs.py), so the move follows
// parameter changes:
//   {kind: 'vertex', p, body, n: [normals of the faces meeting there]}   body vertex (box corner = its 3 normals)
//   {kind: 'center', edge: <edge item>}     centre of a circular edge
//   {kind: 'edge', edge: <edge item>}       an edge (midpoint + direction; circle: centre + axis)
//   {kind: 'face', face: <face item>}       a face (centroid + normal; cylinder / cone: its axis)
//   {kind: 'sketch', sketch, point}         a sketch point
//   {kind: 'origin'}                        the world origin
//   {kind: 'plane', name | id}              origin / construction plane
// Schema options:
//   accept: ['vertex', 'center', 'edge', 'face', 'sketch', 'origin', 'plane']   allowed kinds (default all)
// A click on a circular edge gives its centre when 'center' is accepted (else the edge), on a straight edge
// the edge (or, without 'edge', its nearer end vertex).
import { activeField, r6 } from '../util.js';
import { edgeItem, faceItem } from '../../selection.js';
import { planeBasis, to3 } from '../../viewer.js';

const ALL = ['vertex', 'center', 'edge', 'face', 'sketch', 'origin', 'plane'];
const accepts = (fd) => new Set(fd.accept || ALL);
const near = (a, b, tol = 1e-5) => !!a && !!b && Math.hypot(a[0] - b[0], a[1] - b[1], a[2] - b[2]) < tol;

// unit normals of the faces meeting at body vertex p (from the edges ending there: their f1 / f2 normals)
function vertexNormals(app, bodyId, p) {
  const b = bodyId && app.viewer.bodies.get(bodyId);
  const out = [];
  if (!b || !b.data || !b.data.edges) return out;
  for (const e of b.data.edges) {
    if (!near(e.a, p, 1e-4) && !near(e.b, p, 1e-4)) continue;
    for (const n of [e.f1, e.f2]) {
      if (!n) continue;
      const l = Math.hypot(n[0], n[1], n[2]); if (l < 1e-9) continue;
      const u = n.map((x) => x / l);
      if (!out.some((m) => m[0] * u[0] + m[1] * u[1] + m[2] * u[2] > 0.995)) out.push(u);
    }
  }
  return out.map((u) => u.map(r6));
}

const vertexRef = (app, p, bodyId) => {
  const o = { kind: 'vertex', p: p.map(r6) };
  if (bodyId) o.body = bodyId;
  const n = vertexNormals(app, bodyId, p);
  if (n.length) o.n = n;
  return o;
};

export function refFromHit(app, fd, hit) {
  const acc = accepts(fd);
  if (hit.kind === 'point') {
    if (hit.src === 'vertex' && acc.has('vertex')) return vertexRef(app, hit.p, hit.bodyId);
    if (hit.src === 'origin' && acc.has('origin')) return { kind: 'origin' };
    if (hit.src === 'sketch' && acc.has('sketch') && hit.sketch && hit.pointId) return { kind: 'sketch', sketch: hit.sketch, point: hit.pointId };
    if (hit.src === 'center' && acc.has('center')) {
      const b = app.viewer.bodies.get(hit.bodyId), e = b && b.data && b.data.edges[hit.edge];
      if (e) return { kind: 'center', edge: edgeItem(e, hit.bodyId) };
    }
    return null;
  }
  if (hit.kind === 'edge' && hit.info) {
    if (hit.info.t === 'circle' && acc.has('center')) return { kind: 'center', edge: edgeItem(hit.info, hit.bodyId) };
    if (acc.has('edge')) return { kind: 'edge', edge: edgeItem(hit.info, hit.bodyId) };
    if (acc.has('vertex') && hit.info.a && hit.info.b && hit.point) {
      const q = hit.point, a = hit.info.a, b = hit.info.b;
      const da = Math.hypot(a[0] - q.x, a[1] - q.y, a[2] - q.z), db = Math.hypot(b[0] - q.x, b[1] - q.y, b[2] - q.z);
      return vertexRef(app, da <= db ? a : b, hit.bodyId);
    }
    return null;
  }
  if (hit.kind === 'face' && hit.info && acc.has('face')) return { kind: 'face', face: faceItem(hit) };
  if (hit.kind === 'plane' && acc.has('plane')) return hit.name ? { kind: 'plane', name: hit.name } : { kind: 'plane', id: hit.id };
  return null;
}

const fmtP = (p) => '(' + p.map((v) => +(+v).toFixed(2)).join(', ') + ')';

export function refLabel(app, o) {
  if (!o || !o.kind) return null;
  const bn = (id) => (id ? app.bodyName(id) : 'body');
  switch (o.kind) {
    case 'vertex': return `Vertex ${fmtP(o.p)}`;
    case 'center': return `Circle centre (${bn(o.edge && o.edge.body)})`;
    case 'edge': return `Edge (${(o.edge && o.edge.t) || '?'}) of ${bn(o.edge && o.edge.body)}`;
    case 'face': return `Face (${(o.face && o.face.t) || '?'}) of ${bn(o.face && o.face.body)}`;
    case 'sketch': return `Sketch point ${o.point} (${o.sketch})`;
    case 'origin': return 'Origin';
    case 'plane': return o.name ? `${o.name} plane` : `Plane ${o.id}`;
    default: return 'Reference';
  }
}

const hint = (acc) => {
  const words = { vertex: 'vertex', center: 'circle centre', edge: 'edge', face: 'face', sketch: 'sketch point', origin: 'origin', plane: 'plane' };
  return 'Select a ' + [...acc].map((k) => words[k]).join(' / ');
};

export default {
  select: true,
  summary(dlg, fd) { return refLabel(dlg.app, dlg.f[fd.key]) || hint(accepts(fd)); },
  clear(dlg, fd) { delete dlg.f[fd.key]; },
  pickMode(dlg, fd) {
    const acc = accepts(fd || activeField(dlg));
    const points = {};
    for (const s of ['vertex', 'center', 'sketch', 'origin']) if (acc.has(s)) points[s] = true;
    return {
      points: Object.keys(points).length ? points : undefined,
      edges: acc.has('edge') || acc.has('center') || acc.has('vertex'),
      faces: acc.has('face'), planes: acc.has('plane'),
    };
  },
  pick(dlg, fd, hit) {
    const o = refFromHit(dlg.app, fd, hit);
    if (!o) { dlg.app.toast(hint(accepts(fd)), 'err'); return false; }
    dlg.f[fd.key] = o;
    // selection flow: From picked -> the To box becomes active (the next empty, visible reference field)
    const fs = (dlg.def && dlg.def.fields) || [];
    const nx = fs.slice(fs.indexOf(fd) + 1).find((x) => x.type === 'pointref' && (!x.show || x.show(dlg.f)) && !dlg.f[x.key]);
    if (nx && !dlg.root) dlg.activeField = nx.key;
    return true;
  },
  highlights(dlg, fd, out) {
    const o = dlg.f[fd.key], app = dlg.app;
    if (!o || !o.kind) return;
    if (o.kind === 'vertex') out.push({ kind: 'point', p: o.p });
    else if (o.kind === 'origin') out.push({ kind: 'point', p: [0, 0, 0] });
    else if (o.kind === 'edge' || o.kind === 'center') { const h = o.edge && app.matchEdge(o.edge); if (h) out.push(h); }
    else if (o.kind === 'face') { const h = o.face && app.matchFace(o.face); if (h) out.push(h); }
    else if (o.kind === 'plane') out.push(o.name ? { kind: 'plane', name: o.name } : { kind: 'plane', id: o.id });
    else if (o.kind === 'sketch') {
      const sk = app.payload && app.payload.sketches && app.payload.sketches[o.sketch];
      const uv = sk && sk.plane && sk.points && sk.points[o.point];
      if (uv) { const v = to3(planeBasis(sk.plane), uv[0], uv[1]); out.push({ kind: 'point', p: [v.x, v.y, v.z] }); }
    }
  },
};
