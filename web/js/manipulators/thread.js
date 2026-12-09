// Thread handles ("Thread" without Full length): two arrows along the thread axis, drawn on the face
//   offset  from the face end where the thread starts      -> f.offset
//   length  from the thread start along the axis           -> f.length
// The frame comes from the backend (payload.preview.handles, cad/features/thread_coil.py): {kind: 'thread',
// start (face end on the axis, after Flip), axis (unit, into the face), faceLength, offset, length, radius}.
// The last good frame is kept while the feature shows an error (e.g. a length beyond the face) as long as the
// face selection is unchanged.
import { setDialogValue } from './set_value.js';

const fmt = (v) => String(+(+v).toFixed(3));

function frameFor(app, d) {
  const pv = app.payload && app.payload.preview;
  const key = JSON.stringify([d.f.face, d.f.flip]);
  if (pv && pv.id === d.f.id && pv.handles && pv.handles.kind === 'thread') { d._thFrame = { key, fr: pv.handles }; return pv.handles; }
  return d._thFrame && d._thFrame.key === key ? d._thFrame.fr : null;
}

export default function threadManipulator(app, d) {
  const f = d.f;
  if (!f.face || f.fullLength !== false) return null;
  const fr = frameFor(app, d);
  if (!fr || fr.faceLength == null) return null;
  const ax = fr.axis;
  // put the arrows on the face surface (outside a shaft, on the wall of a hole), not hidden on the axis
  const pick = Math.abs(ax[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
  const dt = pick[0] * ax[0] + pick[1] * ax[1] + pick[2] * ax[2];
  let u = pick.map((v, i) => v - dt * ax[i]);
  const ul = Math.hypot(...u); u = u.map((v) => v / ul);
  const r = fr.radius || 0;
  const base = fr.start.map((v, i) => v + u[i] * r);
  const off = app.evalExpr(f.offset ?? 0), len = app.evalExpr(f.length ?? 10);
  if (!Number.isFinite(off) || !Number.isFinite(len)) return null;
  const max = fr.faceLength;
  return {
    handles: [
      // labelAway: false - the default box beyond the tip would sit on the length arrow (same axis)
      { key: 'offset', kind: 'linear', origin: base, dir: ax, value: off, min: 0, max, fmt, labelAway: false },
      { key: 'length', kind: 'linear', origin: base.map((v, i) => v + ax[i] * off), dir: ax, value: len, min: 0.01, max: Math.max(0.01, max - off), fmt },
    ],
    onDrag: (k, v) => { f[k] = fmt(v); app.previewFeature(); },   // preview when the drag rests (2I)
    onEnd: (k, v) => setDialogValue(app, d, k, fmt(v)),
    onText: (k, s) => setDialogValue(app, d, k, s),
  };
}
