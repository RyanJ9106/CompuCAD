// Body edges for Fillet / Chamfer: f.edges = {items: [edge items], faces: [face items], selector?, body?}
// (items: see selection.js). Clicking an edge toggles it. Clicking a face toggles a *live* face entry: the
// backend expands it on every rebuild to the face's sharp edges (seam and tangent edges skipped), so edges that
// appear later on that face are included, and clicking the face again removes it.
// Highlights: the picked edges, the tangent chain OCCT will propagate them along, and the picked faces.
import { count as n } from '../util.js';
import { edgeItem, faceItem, sameEdge, sameFace } from '../../selection.js';

const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const len = (a) => Math.hypot(a[0], a[1], a[2]);
const unit = (a) => { const l = len(a); return l > 1e-12 ? a.map((x) => x / l) : null; };

// unit tangent of a payload edge at its end point p (lines and circles / arcs; null for other curves)
function tangentAt(e, p) {
  if (e.t === 'line') return e.dir ? unit(e.dir) : unit(sub(e.b, e.a));
  if (e.t === 'circle' && e.c && e.a && e.m) {
    const nrm = unit(cross(sub(e.a, e.c), sub(e.m, e.c)));
    return nrm ? unit(cross(nrm, sub(p, e.c))) : null;
  }
  return null;
}

// indices of the edges of body `b` that are tangent-connected to edge `start` (OCCT fillets / chamfers always
// follow such chains). Only sharp edges (convex true / false) take part; shared end points within 1 µm.
export function tangentChain(b, start) {
  const E = b.data.edges, seen = new Set([start]), todo = [start];
  const tol = 1e-3, near = (p, q) => p && q && len(sub(p, q)) < tol;
  const sharp = (e) => typeof e.convex === 'boolean';
  while (todo.length) {
    const e = E[todo.pop()];
    for (const p of [e.a, e.b]) {
      if (!p || near(e.a, e.b)) continue;
      const t1 = tangentAt(e, p); if (!t1) continue;
      E.forEach((o, j) => {
        if (seen.has(j) || !sharp(o) || !(near(o.a, p) || near(o.b, p))) return;
        const t2 = tangentAt(o, p);
        if (t2 && Math.abs(dot(t1, t2)) > 0.9995) { seen.add(j); todo.push(j); }
      });
    }
  }
  return [...seen];
}

export default {
  select: true,
  summary(dlg) {
    const e = dlg.f.edges || {};
    const parts = [`${n(e.items)} edge${n(e.items) === 1 ? '' : 's'}`];
    if (n(e.faces)) parts.push(`${n(e.faces)} face${n(e.faces) === 1 ? '' : 's'}`);
    return parts.join(', ') + (e.selector ? ` + "${e.selector}"` : '');
  },
  clear(dlg) { dlg.f.edges = { items: [] }; },
  pickMode: () => ({ edges: true, faces: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f;
    f.edges = f.edges || { items: [] };
    if (!Array.isArray(f.edges.items)) f.edges.items = [];
    if (hit.kind === 'edge') {
      const items = f.edges.items;
      const k = items.findIndex((it) => sameEdge(it, hit.info));
      if (k >= 0) items.splice(k, 1); else items.push(edgeItem(hit.info, hit.bodyId));
      return true;
    }
    if (hit.kind === 'face') {
      const faces = f.edges.faces || (f.edges.faces = []);
      const k = faces.findIndex((it) => sameFace(it, hit.info));
      if (k >= 0) faces.splice(k, 1); else faces.push(faceItem(hit));
      if (!faces.length) delete f.edges.faces;
      return true;
    }
    return false;
  },
  highlights(dlg, fd, out) {
    const f = dlg.f, app = dlg.app, e = f.edges;
    if (!e) return;
    const seen = new Set();
    const push = (h) => { const k = `${h.kind}:${h.bodyId}:${h.index}`; if (!seen.has(k)) { seen.add(k); out.push(h); } };
    for (const it of e.items || []) {
      const h = app.matchEdge(it); if (!h) continue;
      push(h);
      const b = app.viewer.bodies.get(h.bodyId);
      if (b) for (const j of tangentChain(b, h.index)) push({ kind: 'edge', bodyId: h.bodyId, index: j, info: b.data.edges[j] });
    }
    for (const it of e.faces || []) {
      const h = app.matchFace(it); if (!h) continue;
      push(h);
      const b = app.viewer.bodies.get(h.bodyId);
      if (b) for (const j of h.info.fe || []) { const ed = b.data.edges[j]; if (ed && typeof ed.convex === 'boolean') push({ kind: 'edge', bodyId: h.bodyId, index: j, info: ed }); }
    }
  },
};
