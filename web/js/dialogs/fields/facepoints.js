// Hole centres clicked on a planar face (f.face + f.points3d), with editable X/Y/Z rows.
// Concentric snap: clicking a circular edge (or near a circle centre) of a planar face drops the
// centre on the circle's centre (counterbore an existing hole, a hole centred on a boss). Clicking a straight
// edge drops the point where the edge was clicked, on the adjacent planar face.
import { count as n, exprInput, r4s } from '../util.js';
import { facePlaneSpec } from '../../selection.js';

const dot = (a, b) => a[0] * b[0] + a[1] * b[1] + a[2] * b[2];
const sub = (a, b) => [a[0] - b[0], a[1] - b[1], a[2] - b[2]];

// the planar face next to edge `info` (f1 / f2 outward normals): for a circle the face whose plane holds the
// circle, for a line the one coplanar with the current hole face, else the one facing the camera
function edgeFace(dlg, info, bodyId) {
  const cands = [info.f1, info.f2].filter((x) => Array.isArray(x));
  const m = info.m;
  if (!m || !cands.length) return null;
  let nrm = null;
  if (info.t === 'circle' && info.c) {
    const rv = sub(m, info.c), L = Math.hypot(...rv) || 1;
    nrm = cands.find((c) => Math.abs(dot(c, rv)) / L < 0.05) || null;
  } else {
    const cur = dlg.f.face;
    if (cur && cur.normal) nrm = cands.find((c) => dot(c, cur.normal) > 0.9999 && Math.abs(dot(sub(m, cur.point), cur.normal)) < 1e-4) || null;
    const V = dlg.app.viewer;
    if (!nrm && V && V.dir) nrm = cands.slice().sort((a, b) => dot(b, [V.dir.x, V.dir.y, V.dir.z]) - dot(a, [V.dir.x, V.dir.y, V.dir.z]))[0];
  }
  if (!nrm) return null;
  // Stage 3D: the named face itself (its name, centroid and follow anchor) when the payload has it
  const k = nrm === info.f1 ? 0 : nrm === info.f2 ? 1 : -1;
  const tag = k >= 0 && Array.isArray(info.ft) ? info.ft[k] : null;
  const b = tag && dlg.app.viewer && dlg.app.viewer.bodies.get(bodyId);
  const face = b && b.data && (b.data.faces || []).find((x) => x.tag === tag && x.t === 'plane');
  if (face) return facePlaneSpec({ info: face, bodyId, point: m });
  const s = { ref: 'face', point: m.map(Number), normal: nrm.map(Number) };
  if (bodyId) s.body = bodyId;
  return s;
}

function sameFace(a, b) {
  return a && b && a.normal && b.normal && Math.abs(dot(a.normal, b.normal) - 1) < 1e-6 &&
    Math.abs(dot(sub(b.point, a.point), a.normal)) < 1e-4;
}

function addPoint(dlg, spec, q, snapGrid) {
  const f = dlg.f, app = dlg.app;
  if (!sameFace(f.face, spec)) { f.face = spec; f.points3d = []; delete f.refs; }
  const nn = spec.normal;
  const g = app.prefs.gridSnap ? (app.prefs.gridStep || 1) : 0.5;  // snap clicked positions to a tidy grid
  const sn = (v, i) => (!snapGrid || Math.abs(nn[i]) > 0.999 ? r4s(v) : r4s(Math.round(v / g) * g));
  f.points3d = f.points3d || [];
  f.points3d.push([sn(q[0], 0), sn(q[1], 1), sn(q[2], 2)]);
  return true;
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    wrap.className = 'ptlist';
    wrap.appendChild(dlg.selBox(fd));
    (f.points3d || []).forEach((p, i) => {
      const r = document.createElement('div'); r.className = 'row';
      for (let k = 0; k < 3; k++) r.appendChild(exprInput(app, p[k], (x) => { p[k] = x || '0'; dlg.change(false); }));
      const del = document.createElement('button'); del.className = 'btn'; del.textContent = '✕'; del.title = 'Remove';
      del.onclick = () => { f.points3d.splice(i, 1); dlg.change(true); };
      r.appendChild(del); wrap.appendChild(r);
    });
    return wrap;
  },
  summary(dlg) { const f = dlg.f; return f.face ? `${n(f.points3d)} hole(s) — click to add` : 'Click a flat face'; },
  clear(dlg) { const f = dlg.f; f.points3d = []; f.face = null; delete f.refs; },
  pickMode: () => ({ faces: true, edges: true, points: { center: true } }),
  pick(dlg, fd, hit) {
    const app = dlg.app, V = app.viewer;
    if (hit && hit.kind === 'point' && hit.src === 'center') {
      // snapped to a circle centre: the circle's edge data gives the face
      const b = V.bodies.get(hit.bodyId);
      const info = b && b.data && b.data.edges && b.data.edges[hit.edge];
      const spec = info && edgeFace(dlg, { ...info, t: 'circle' }, hit.bodyId);
      if (spec) { app.toast('Hole concentric with the circle', 'ok'); return addPoint(dlg, spec, hit.p, false); }
      app.toast('That circle is not on a flat face', 'err'); return false;
    }
    if (hit && hit.kind === 'edge' && hit.info) {
      const spec = edgeFace(dlg, hit.info, hit.bodyId);
      if (!spec) { app.toast('Click on a flat face (or a circular edge of one)', 'err'); return false; }
      if (hit.info.t === 'circle' && hit.info.c) { app.toast('Hole concentric with the circle', 'ok'); return addPoint(dlg, spec, hit.info.c, false); }
      if (!hit.point) return false;
      return addPoint(dlg, spec, [hit.point.x, hit.point.y, hit.point.z], true);
    }
    if (!hit || hit.kind !== 'face' || hit.info.t !== 'plane' || !hit.point) { app.toast('Click on a flat face', 'err'); return false; }
    const q = hit.point;
    return addPoint(dlg, facePlaneSpec(hit), [q.x, q.y, q.z], true);
  },
  highlights(dlg, fd, out) {
    const f = dlg.f;
    if (f.face) { const h = dlg.app.matchFace({ p: f.face.point, n: f.face.normal }); if (h) out.push(h); }
  },
};
