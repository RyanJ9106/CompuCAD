// Fillet / Chamfer on-canvas handles, on the first edge of the set being edited (set 1, or the active
// "More sets" row). Edge = first picked edge, or the first sharp edge of the first picked face, or of the first
// face of a selected feature (Stage 3 `features`, faces found by their names).
//   constant radius / chamfer distance: one arrow at the edge midpoint, pointing away from the body along the
//     bisector of the two adjacent face normals (f1 + f2)
//   chord length: the same arrow, value = chord
//   variable radius ("radius points"): a radius arrow at the edge start (Start radius), at the end
//     (End radius) and at every radius point; on a straight edge each radius point also gets an arrow along the
//     edge that drags its position (0..1 of the edge length from the start point `a`).
//   rule fillet: the radius arrow on the first sharp edge of the first picked face.  Full round: no handles.
import { activeRow } from '../dialogs/fields/list.js';
import { tagOwner } from '../dialogs/fields/featsel.js';

const fmt = (v) => String(+(+v).toFixed(3));
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];
const len = (a) => Math.hypot(a[0], a[1], a[2]);

function sharpEdgeOf(b, face) {
  for (const j of face.fe || []) {
    const e = b && b.data.edges[j];
    if (e && typeof e.convex === 'boolean') return { kind: 'edge', bodyId: b.id, index: j, info: e };
  }
  return null;
}

function firstEdge(app, sel, feats) {
  for (const it of (sel && sel.items) || []) { const h = app.matchEdge(it); if (h) return h; }
  for (const it of (sel && sel.faces) || []) {
    const h = app.matchFace(it); if (!h) continue;
    const r = sharpEdgeOf(app.viewer.bodies.get(h.bodyId), h.info); if (r) return r;
  }
  const want = new Set(Array.isArray(feats) ? feats : []);
  if (want.size) {
    for (const b of app.viewer.bodies.values()) {
      for (const f of b.data.faces || []) {
        if (!f.tag || !want.has(tagOwner(f.tag))) continue;
        const r = sharpEdgeOf(b, f); if (r) return r;
      }
    }
  }
  return null;
}

// polyline of a payload edge (start `a` -> end `b`) and its cumulative lengths
function polyline(app, h) {
  const b = app.viewer.bodies.get(h.bodyId), e = h.info;
  if (!b || !b.ep || !(e.n >= 2)) return null;
  const pts = [];
  for (let i = 0; i < e.n; i++) { const k = (e.o + i) * 3; pts.push([b.ep[k], b.ep[k + 1], b.ep[k + 2]]); }
  const acc = [0];
  for (let i = 1; i < pts.length; i++) acc.push(acc[i - 1] + len(sub(pts[i], pts[i - 1])));
  return { pts, acc, L: acc[acc.length - 1] };
}

// point at arc-length fraction u of the polyline
function pointAt(pl, u) {
  const s = Math.min(Math.max(u, 0), 1) * pl.L;
  let i = 1;
  while (i < pl.acc.length - 1 && pl.acc[i] < s) i++;
  const d = pl.acc[i] - pl.acc[i - 1], t = d > 1e-12 ? (s - pl.acc[i - 1]) / d : 0;
  const p = pl.pts[i - 1], q = pl.pts[i];
  return [p[0] + (q[0] - p[0]) * t, p[1] + (q[1] - p[1]) * t, p[2] + (q[2] - p[2]) * t];
}

export default function filletManipulator(app, d) {
  const fillet = d.type === 'fillet';
  const ftype = (fillet && d.f.filletType) || 'fillet';
  if (ftype === 'full_round') return null;
  const rows = Array.isArray(d.f.sets) ? d.f.sets : [];
  const ri = ftype === 'fillet' && d.activeField === 'sets' ? activeRow(d, 'sets') : -1;
  const target = ri >= 0 && ri < rows.length ? rows[ri] : d.f;
  const h = ftype === 'rule' ? firstEdge(app, { faces: (d.f.faces && d.f.faces.items) || [] }, d.f.features) : firstEdge(app, target.edges, target.features);
  if (!h) return null;
  const e = h.info;
  if (!e.f1 || !e.f2) return null;
  const nv = [e.f1[0] + e.f2[0], e.f1[1] + e.f2[1], e.f1[2] + e.f2[2]];
  const ln = len(nv); if (ln < 1e-6) return null;
  const n = nv.map((x) => x / ln);
  const rt = fillet && ftype === 'fillet' ? target.radiusType || 'constant' : 'constant';
  const val = (s, dflt = 1) => { const v = app.evalExpr(s ?? String(dflt)); return Number.isFinite(v) ? v : NaN; };
  const bad = (s) => { const v = app.evalExpr(s); return !Number.isFinite(v) || v <= 0; };

  if (rt !== 'variable') {
    const key = !fillet ? 'distance' : rt === 'chord' ? 'chord' : 'radius';
    const value = val(target[key]);  // backend default size: 1
    if (!Number.isFinite(value)) return null;
    const set = (s) => {
      if (bad(s)) { app.toast(`Invalid ${key}: ${s}`, 'err'); return; }
      target[key] = s;
      d.change(true);
    };
    return {
      handles: [{ key, kind: 'linear', origin: e.m, dir: n, value, min: 0.01, fmt }],
      onDrag: (k, v) => { target[key] = fmt(Math.max(v, 0.01)); app.previewFeature(); },   // preview when the drag rests (2I)
      onEnd: (k, v) => set(fmt(Math.max(v, 0.01))),
      onText: (k, s) => set(s),
    };
  }

  // variable radius
  const pl = polyline(app, h);
  if (!pl || pl.L < 1e-9) return null;
  const r0 = val(target.radius);
  const r1 = target.radiusEnd != null && target.radiusEnd !== '' ? val(target.radiusEnd) : r0;
  const pts = Array.isArray(target.radiusPoints) ? target.radiusPoints : [];
  const along = e.t === 'line' ? (() => { const v = sub(e.b, e.a), l = len(v); return l > 1e-9 ? v.map((x) => x / l) : null; })() : null;
  const handles = [];
  if (Number.isFinite(r0)) handles.push({ key: 'radius', kind: 'linear', origin: pointAt(pl, 0), dir: n, value: r0, min: 0.01, fmt });
  if (Number.isFinite(r1)) handles.push({ key: 'radiusEnd', kind: 'linear', origin: pointAt(pl, 1), dir: n, value: r1, min: 0.01, fmt });
  pts.forEach((p, i) => {
    const u = val(p.position, 0.5), r = val(p.radius, r0);
    if (!Number.isFinite(u) || !Number.isFinite(r) || u <= 0 || u >= 1) return;
    handles.push({ key: `pt${i}`, kind: 'linear', origin: pointAt(pl, u), dir: n, value: r, min: 0.01, fmt });
    if (along) {
      handles.push({ key: `pos${i}`, kind: 'linear', origin: e.a, dir: along, value: u * pl.L, min: 0.001 * pl.L,
        max: 0.999 * pl.L, label: 'active', fmt: (v) => fmt(v / pl.L) });
    }
  });
  // write one handle's value into the feature (s = expression text; position handles take the fraction)
  const set = (k, s) => {
    const m = /^(pt|pos)(\d+)$/.exec(k);
    if (m && m[1] === 'pos') {
      const u = app.evalExpr(s);
      if (!Number.isFinite(u) || u <= 0 || u >= 1) { app.toast(`Position must be between 0 and 1: ${s}`, 'err'); return; }
      pts[+m[2]].position = s;
    } else {
      if (bad(s)) { app.toast(`Invalid radius: ${s}`, 'err'); return; }
      if (m) pts[+m[2]].radius = s; else target[k] = s;
    }
    d.change(true);
  };
  return {
    handles,
    // preview when the drag rests (2I): write the value straight into the feature, no toast
    onDrag: (k, v) => {
      const m = /^(pt|pos)(\d+)$/.exec(k);
      if (m && m[1] === 'pos') pts[+m[2]].position = fmt(Math.min(Math.max(v / pl.L, 0.001), 0.999));
      else if (m) pts[+m[2]].radius = fmt(Math.max(v, 0.01));
      else target[k] = fmt(Math.max(v, 0.01));
      app.previewFeature();
    },
    onEnd: (k, v) => set(k, k.startsWith('pos') ? fmt(Math.min(Math.max(v / pl.L, 0.001), 0.999)) : fmt(Math.max(v, 0.01))),
    onText: (k, s) => set(k, s),
  };
}
