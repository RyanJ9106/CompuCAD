// Draft: angle ring on the first picked face. The ring turns about the hinge line of the face (in the face, at
// right angles to the pull direction); the knob sits at the draft angle from the pull direction projected into
// the face. Two side: a second ring below the neutral plane for Angle 2.
import { setDialogValue } from './set_value.js';

const fmt = (v) => String(+(+v).toFixed(2));
const cross = (a, b) => [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]];
const unit = (a) => { const l = Math.hypot(...a); return l > 1e-9 ? a.map((x) => x / l) : null; };
const PLANES = { XY: [0, 0, 1], XZ: [0, -1, 0], YZ: [1, 0, 0] };

// pull direction of the dialog's `plane` (origin planes, face specs, construction planes via the payload)
function pullDir(app, f) {
  const p = f.plane;
  let n = null;
  if (typeof p === 'string') n = PLANES[p.toUpperCase()];
  else if (p && p.ref === 'face' && p.normal) n = p.normal;
  else if (p && PLANES[String(p.ref).toUpperCase()]) n = PLANES[String(p.ref).toUpperCase()];
  else if (p && p.ref === 'plane' && app.payload && app.payload.planes) {
    const q = app.payload.planes[p.id] || (Array.isArray(app.payload.planes) && app.payload.planes.find((x) => x.id === p.id));
    if (q && q.normal) n = q.normal;
  }
  if (!n) return null;
  n = n.map(Number);
  if (p && p.flip) n = n.map((x) => -x);
  return f.flip ? n.map((x) => -x) : n;
}

export default function draftManipulator(app, d) {
  const f = d.f;
  const it = f.faces && f.faces.items && f.faces.items[0];
  if (!it) return null;
  const h = app.matchFace(it);
  const o = (h && h.info.p) || it.p, fn = (h && h.info.n) || it.n;
  const pull = pullDir(app, f);
  if (!fn || !pull) return null;
  const axis = unit(cross(fn, pull));        // hinge line (face normal x pull)
  if (!axis) return null;                    // face parallel to the neutral plane: nothing to tilt
  const up = unit(cross(axis, fn));          // pull direction projected into the face
  const a1 = app.evalExpr(f.angle);
  if (!Number.isFinite(a1)) return null;
  const handles = [{ key: 'angle', kind: 'angle', origin: o, axis, ref: up, value: a1, fmt: (v) => fmt(v) + '°', radius: 56 }];
  if (f.sides === 'two') {
    const a2 = app.evalExpr(f.angle2 != null && f.angle2 !== '' ? f.angle2 : f.angle);
    if (Number.isFinite(a2)) handles.push({ key: 'angle2', kind: 'angle', origin: o, axis: axis.map((x) => -x), ref: up.map((x) => -x), value: a2, fmt: (v) => fmt(v) + '°', radius: 56 });
  }
  const clamp = (v) => Math.max(-88.9, Math.min(88.9, v));
  return {
    handles,
    onDrag: (k, v) => { f[k] = fmt(clamp(v)); app.previewFeature(); },   // preview when the drag rests (2I)
    onEnd: (k, v) => setDialogValue(app, d, k, fmt(clamp(v))),
    onText: (k, s) => setDialogValue(app, d, k, String(s).replace(/°\s*$/, '')),
  };
}
