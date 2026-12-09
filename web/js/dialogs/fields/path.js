// Sweep path (or guide rail): curves of one sketch (f[key] = {sketch, entities}) or, with fd.edges, body edges
// (f[key] = {edges: {items: [edge items]}}). A click toggles the curve / edge. key = fd.key (default 'path').
// Schema options:
//   edges: true   body edges may be picked as the path (switches the path to body edges)
//   noun: 'rail'  word used in the empty summary (default 'path')
// With f.chain (default on in the Sweep dialog) a sketch-curve click also adds the curves that continue it
// tangentially end to end ("Chain selection"), stopping at branches and closed curves.
import { activeField, count as n } from '../util.js';
import { edgeItem, sameEdge } from '../../selection.js';
import { entityPolyline } from '../../viewer/sketchgeom.js';

const close = (a, b, tol) => Math.hypot(a[0] - b[0], a[1] - b[1]) <= tol;
const unit = (a, b) => { const dx = b[0] - a[0], dy = b[1] - a[1], l = Math.hypot(dx, dy) || 1; return [dx / l, dy / l]; };

// open curves of a payload sketch as {id, a, b (end points), ta, tb (unit tangents pointing out of the curve)}
function openCurves(sk) {
  const out = [];
  for (const e of (sk && sk.entities) || []) {
    if (e.type === 'point' || e.construction || e.closed || e.type === 'circle' || e.type === 'ellipse') continue;
    const P = entityPolyline(e, sk.points || {});
    if (P.length < 2 || P.some((p) => !p)) continue;
    const k = P.length - 1;
    const c = e.type === 'arc' && (sk.points || {})[e.c];
    if (c) {  // exact arc tangents (CCW from a to b): perpendicular to the radius
      const ra = unit(c, P[0]), rb = unit(c, P[k]);
      out.push({ id: e.id, a: P[0], b: P[k], ta: [ra[1], -ra[0]], tb: [-rb[1], rb[0]] });
    } else out.push({ id: e.id, a: P[0], b: P[k], ta: unit(P[1], P[0]), tb: unit(P[k - 1], P[k]) });
  }
  return out;
}

// ids of the tangent chain through curve `id` (including it)
export function tangentChain(sk, id, tol = 1e-4, cosTol = 0.996) {
  const cs = openCurves(sk);
  const start = cs.find((c) => c.id === id);
  if (!start) return [id];
  const ends = (c) => [[c.a, c.ta], [c.b, c.tb]];
  const seen = new Set([id]);
  const walk = (c, endIdx) => {
    for (;;) {
      const [p, t] = ends(c)[endIdx];
      const meet = cs.filter((o) => o !== c && ends(o).some(([q]) => close(p, q, tol)));
      if (meet.length !== 1) return;              // free end or a branch
      const o = meet[0];
      if (seen.has(o.id)) return;
      const j = close(o.a, p, tol) ? 0 : 1;
      const to = ends(o)[j][1];
      if (-(t[0] * to[0] + t[1] * to[1]) < cosTol) return;   // a corner: not tangent
      seen.add(o.id);
      c = o; endIdx = 1 - j;
    }
  };
  walk(start, 0); walk(start, 1);
  return [...seen];
}

const keyOf = (fd) => (fd && fd.key) || 'path';

export default {
  select: true,
  summary(dlg, fd) {
    const p = dlg.f[keyOf(fd)];
    if (p && p.edges) { const k = n(p.edges.items); return `${k} body edge${k === 1 ? '' : 's'}`; }
    if (p && p.sketch) return p.entities == null ? `All curves of ${p.sketch}` : `${n(p.entities)} curve(s) in ${p.sketch}`;
    return `Select ${(fd && fd.noun) || 'path'} curves`;
  },
  clear(dlg, fd) { dlg.f[keyOf(fd)] = null; },
  pickMode: (dlg) => ({ sketchCurves: true, edges: !!activeField(dlg).edges }),
  pick(dlg, fd, hit) {
    const f = dlg.f, app = dlg.app, key = keyOf(fd);
    if (hit.kind === 'edge' && fd.edges && hit.info) {
      if (!f[key] || !f[key].edges) f[key] = { edges: { items: [] } };
      const items = f[key].edges.items;
      const k = items.findIndex((it) => sameEdge(it, hit.info));
      if (k >= 0) items.splice(k, 1); else items.push(edgeItem(hit.info, hit.bodyId));
      if (!items.length) f[key] = null;
      return true;
    }
    if (hit.kind !== 'sketchcurve') return false;
    if (!f[key] || f[key].sketch !== hit.sketch || !Array.isArray(f[key].entities)) f[key] = { sketch: hit.sketch, entities: [] };
    const ents = f[key].entities;
    const k = ents.indexOf(hit.entity);
    if (k >= 0) ents.splice(k, 1);
    else {
      const sk = app.payload && app.payload.sketches && app.payload.sketches[hit.sketch];
      const add = f.chain !== false && sk ? tangentChain(sk, hit.entity) : [hit.entity];
      for (const id of add) if (!ents.includes(id)) ents.push(id);
    }
    if (!ents.length) f[key] = null;
    return true;
  },
  highlights(dlg, fd, out) {
    const p = dlg.f[keyOf(fd)];
    if (p && p.edges) p.edges.items.forEach((it) => { const h = dlg.app.matchEdge(it); if (h) out.push(h); });
  },
};
