// Thicken: thickness arrow on the first picked face along its normal (+ out of the body, − into it; Flip and a
// negative thickness point it inwards). Symmetric: the arrow shows half the thickness on the + side.
import { setDialogValue } from './set_value.js';

const fmt = (v) => String(+(+v).toFixed(3));

// where the arrow starts on a face item: planar faces at the centroid along the normal; curved faces with an axis
// (cylinder / cone) at the clicked point, along the radial direction (the centroid of a full cylinder is on its axis)
export function faceAnchor(app, it) {
  const h = app.matchFace(it);
  const info = (h && h.info) || it;
  const p = info.p || it.p, n = info.n || it.n;
  const ax = info.axis || it.axis;
  if ((info.t || it.t) !== 'plane' && it.q && ax) {
    const d = [0, 1, 2].map((i) => it.q[i] - p[i]);
    const k = d[0] * ax[0] + d[1] * ax[1] + d[2] * ax[2];
    const rad = [0, 1, 2].map((i) => d[i] - k * ax[i]);
    const l = Math.hypot(...rad);
    if (l > 1e-6) {
      const sgn = n && (n[0] * rad[0] + n[1] * rad[1] + n[2] * rad[2]) < -1e-9 ? -1 : 1;  // inner faces point inwards
      return { o: it.q, n: rad.map((x) => sgn * x / l) };
    }
  }
  if (!p || !n || Math.hypot(...n) < 1e-6) return null;
  return { o: p, n };
}

export default function thickenManipulator(app, d) {
  const f = d.f;
  const it = f.faces && f.faces.items && f.faces.items[0];
  if (!it) return null;
  const a = faceAnchor(app, it);
  const t = app.evalExpr(f.thickness);
  if (!a || !Number.isFinite(t)) return null;
  const { o, n } = a;
  const sym = f.direction === 'symmetric';
  const sgn = (t < 0 ? -1 : 1) * (f.flip && !sym ? -1 : 1);
  const scale = sym ? 0.5 : 1;
  return {
    handles: [{ key: 'thickness', kind: 'linear', origin: o, dir: n.map((x) => sgn * x), value: Math.abs(t) * scale, min: 0.01, labelAway: true,
      fmt: (v) => fmt(v / scale) }],
    // keep the sign the user chose (the arrow already points to that side)
    onDrag: (k, v) => { f.thickness = fmt((t < 0 ? -1 : 1) * Math.max(v, 0.01) / scale); app.previewFeature(); },   // preview when the drag rests (2I)
    onEnd: (k, v) => setDialogValue(app, d, 'thickness', fmt((t < 0 ? -1 : 1) * Math.max(v, 0.01) / scale)),
    onText: (k, s) => setDialogValue(app, d, 'thickness', s),
  };
}
