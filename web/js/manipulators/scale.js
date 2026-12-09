// Scale: standard scale-factor arrow from the scale point. The arrow length is factor x a reference length
// (half the largest size of the selected bodies, fixed while the dialog is open) and its box shows the factor.
// Non-uniform: one arrow per axis (X red, Y green, Z blue) for factors[0..2].
import { setDialogValue } from './set_value.js';

const fmt = (v) => String(+(+v).toFixed(4));
const COLORS = [0xe5534b, 0x5fc08a, 0x3d9df3];

function refLength(app, d) {
  const ids = d.f.bodies || [];
  const key = ids.join(',');
  if (d._scaleRef && d._scaleRef.key === key) return d._scaleRef.L;
  const bodies = (app.payload && app.payload.bodies) || [];
  let L = 0;
  for (const b of bodies) if (ids.includes(b.id) && b.stats && b.stats.size) L = Math.max(L, ...b.stats.size);
  if (!(L > 0)) return null;
  d._scaleRef = { key, L: L / 2 };
  return L / 2;
}

export default function scaleManipulator(app, d) {
  const f = d.f;
  if (!(f.bodies || []).length) return null;
  const L = refLength(app, d);
  const o = (Array.isArray(f.origin) ? f.origin : ['0', '0', '0']).map((x) => app.evalExpr(x));
  if (!L || !o.every(Number.isFinite)) return null;
  const toF = (v) => fmt(Math.max(v / L, 1e-4));
  if (!f.nonUniform) {
    const k = app.evalExpr(f.factor ?? '1');
    if (!Number.isFinite(k)) return null;
    // arrow along the view-independent diagonal so it never hides behind an axis line
    const dir = [1, 1, 1].map((x) => x / Math.sqrt(3));
    return {
      handles: [{ key: 'factor', kind: 'linear', origin: o, dir, value: k * L, min: 1e-4 * L, labelAway: true, fmt: (v) => '×' + toF(v) }],
      onDrag: (key, v) => { f.factor = toF(v); app.previewFeature(); },   // preview when the drag rests (2I)
      onEnd: (key, v) => setDialogValue(app, d, 'factor', toF(v)),
      onText: (key, s) => setDialogValue(app, d, 'factor', String(s).replace(/^\s*[×x]\s*/, '')),
    };
  }
  const fs = (Array.isArray(f.factors) ? f.factors : ['1', '1', '1']).map((x) => app.evalExpr(x));
  if (!fs.every(Number.isFinite)) return null;
  const setAxis = (i, s) => {
    if (!(app.evalExpr(s) > 0)) { app.toast(`Invalid scale factor: ${s}`, 'err'); return; }
    const arr = (Array.isArray(f.factors) ? f.factors : ['1', '1', '1']).slice();
    arr[i] = s; f.factors = arr;
    d.renderFields(); app.updateManipulator(); app.previewFeature();
  };
  const handles = [0, 1, 2].map((i) => ({
    key: 'factor' + 'XYZ'[i], kind: 'linear', origin: o, dir: [0, 1, 2].map((j) => (i === j ? 1 : 0)), value: fs[i] * L,
    min: 1e-4 * L, labelAway: true, color: COLORS[i], fmt: (v) => 'XYZ'[i] + ' ×' + toF(v),
  }));
  return {
    handles,
    onDrag: (key, v) => {   // preview when the drag rests (2I)
      const arr = (Array.isArray(f.factors) ? f.factors : ['1', '1', '1']).slice();
      arr['XYZ'.indexOf(key.slice(-1))] = toF(v); f.factors = arr; app.previewFeature();
    },
    onEnd: (key, v) => setAxis('XYZ'.indexOf(key.slice(-1)), toF(v)),
    onText: (key, s) => setAxis('XYZ'.indexOf(key.slice(-1)), String(s).replace(/^\s*[XYZ]?\s*[×x]\s*/, '')),
  };
}
