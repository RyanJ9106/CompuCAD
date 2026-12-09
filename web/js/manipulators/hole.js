// Hole handles: at the first hole centre
//   depth     arrow along the drill direction (extent Distance)                -> f.depth
//   diameter  radial knob perpendicular to the axis (tap type Simple)          -> f.diameter (box shows ⌀)
//   ref1/2    arrows from each reference edge to the centre (value = distance) -> f.refs[i].distance
// The frame comes from the hole's status in the last rebuild (holePoints, holeDir, holeRefs: resolved centres,
// so it works for sketch-point holes and for holes moved by reference edges). Before the first rebuild
// answers, a face-placed hole falls back to its clicked point and the face normal. The last good frame is kept
// while the feature shows an error (e.g. a depth typed out of range) and the placement is unchanged.
import { setDialogValue } from './set_value.js';
import { holeStatus, tapType } from '../dialogs/schemas/hole.js';

const fmt = (v) => String(+(+v).toFixed(3));
const unit = (v) => { const L = Math.hypot(...v); return L > 1e-9 ? v.map((x) => x / L) : null; };

function frameFor(app, d) {
  const f = d.f;
  const key = JSON.stringify([f.placement, f.sketch, f.points, f.face, f.points3d, (f.refs || []).map((r) => r.m), f.flip]);
  const st = holeStatus(app, f);
  if (st && st.status !== 'error' && Array.isArray(st.holePoints) && st.holePoints.length && st.holeDir) {
    const fr = { p: st.holePoints[0], dir: st.holeDir, refs: st.holeRefs || [], others: st.holePoints.slice(1) };
    d._holeFrame = { key, fr };
    return fr;
  }
  if (d._holeFrame && d._holeFrame.key === key) return d._holeFrame.fr;
  if (f.placement === 'sketch' || !f.face || !f.face.normal || !(f.points3d && f.points3d.length)) return null;
  const p = f.points3d[0].map((x) => app.evalExpr(x));
  if (!p.every(Number.isFinite)) return null;
  const s = f.flip ? 1 : -1;
  return { p, dir: f.face.normal.map((v) => s * v), refs: [], others: f.points3d.slice(1).map((q) => q.map((x) => app.evalExpr(x))) };
}

// a unit vector perpendicular to the axis (world X projected, else world Y)
function perp(ax) {
  const pick = Math.abs(ax[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
  const dt = pick[0] * ax[0] + pick[1] * ax[1] + pick[2] * ax[2];
  return unit(pick.map((v, i) => v - dt * ax[i]));
}

export default function holeManipulator(app, d) {
  const f = d.f;
  const fr = frameFor(app, d);
  if (!fr) return null;
  const handles = [];
  if ((f.extent || 'distance') === 'distance') {
    const depth = app.evalExpr(f.depth ?? 10);
    if (Number.isFinite(depth)) handles.push({ key: 'depth', kind: 'linear', origin: fr.p, dir: fr.dir, value: depth, min: 0.01, isCut: () => true, fmt });
  }
  d._refDir = d._refDir || [];
  const refHandles = [];
  (f.refs || []).forEach((r, i) => {
    const foot = fr.refs[i];
    const dist = app.evalExpr(r.distance);
    if (!foot || !Number.isFinite(dist)) return;
    // direction from the edge into the face (kept from the last non-zero distance)
    const dir = unit(fr.p.map((v, k) => v - foot[k])) || d._refDir[i];
    if (!dir) return;
    d._refDir[i] = dir;
    refHandles.push({ key: 'ref' + (i + 1), kind: 'linear', origin: foot, dir, value: dist, min: 0, fmt, color: 0x4fa3ff, labelAway: true });
  });
  if (tapType(f) === 'simple') {
    const dia = app.evalExpr(f.diameter ?? 5);
    // the reference arrows continue past the centre along their directions, and the knob's value box must not
    // cover the other hole centres (still to be clicked / dragged): put the knob on the free side
    let push = [0, 0, 0];
    for (const h of refHandles) push = push.map((v, k) => v - h.dir[k]);
    const ax = unit(fr.dir);
    for (const q of fr.others || []) {
      if (!q.every(Number.isFinite)) continue;
      let w = q.map((v, k) => v - fr.p[k]);
      const dt = w[0] * ax[0] + w[1] * ax[1] + w[2] * ax[2];
      w = unit(w.map((v, k) => v - dt * ax[k]));
      if (w) push = push.map((v, k) => v - w[k]);
    }
    const u = unit(push) || perp(fr.dir);
    if (Number.isFinite(dia) && u) handles.push({ key: 'diameter', kind: 'radial', origin: fr.p, dir: u, value: dia / 2, min: 0.01, fmt: (v) => '⌀' + fmt(2 * v), labelAway: true });
  }
  handles.push(...refHandles);
  if (!handles.length) return null;
  const setRef = (k, s) => {
    const r = f.refs && f.refs[+k.slice(3) - 1];
    if (!r || s == null || s === '') return;
    if (!Number.isFinite(app.evalExpr(s))) { app.toast(`Invalid distance: ${s}`, 'err'); return; }
    r.distance = s;
    d.renderFields();
    app.updateManipulator();
    app.previewFeature();
  };
  const write = (k, s) => {
    if (k === 'depth') setDialogValue(app, d, 'depth', s);
    else if (k === 'diameter') setDialogValue(app, d, 'diameter', String(s).replace(/^\s*⌀\s*/, ''));
    else setRef(k, s);
  };
  return {
    handles,
    // preview when the drag rests (2I): write straight into the feature
    onDrag: (k, v) => {
      if (k === 'depth') f.depth = fmt(v);
      else if (k === 'diameter') f.diameter = fmt(2 * v);
      else { const r = f.refs && f.refs[+k.slice(3) - 1]; if (r) r.distance = fmt(v); }
      app.previewFeature();
    },
    onEnd: (k, v) => write(k, k === 'diameter' ? fmt(2 * v) : fmt(v)),
    onText: (k, s) => write(k, s),
  };
}
