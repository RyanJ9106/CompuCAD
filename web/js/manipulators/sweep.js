// Sweep: a distance arrow at the end of each swept side (sweep Distance manipulator).
// The frame comes from the backend (payload.preview.handles, built in cad/features/sweep.py _handle_frame):
//   {kind: 'sweep', sides: [{key: 'distance' | 'distance2', point (where that side ends now), dir (unit path tangent
//    there, pointing away from the profile), length (mm of path on that side), value (fraction 0..1)}]}
// Two sides = the profile sits in the middle of the path. The arrow slides along the end tangent; the dragged
// length is converted back to a fraction of that side's path (clamped to 0..1, Distance 1 > 0). The last good frame
// is kept while the feature shows an error, as long as the selections are unchanged.
import { setDialogValue } from './set_value.js';

const SIDES = new Map();   // feature id -> number of path sides of the last good frame (read by the dialog schema)
export const sweepSides = (fid) => SIDES.get(fid) || 0;

const fmtFrac = (v) => String(+(+v).toFixed(3));

function frameFor(app, d) {
  const f = d.f;
  const pv = app.payload && app.payload.preview;
  const key = JSON.stringify([f.sketch, f.profiles, f.faces, f.path, f.rail, f.sweepType]);
  if (pv && pv.id === f.id && pv.handles && pv.handles.kind === 'sweep') { d._swFrame = { key, fr: pv.handles }; return pv.handles; }
  return d._swFrame && d._swFrame.key === key ? d._swFrame.fr : null;
}

export default function sweepManipulator(app, d) {
  const f = d.f;
  const fr = frameFor(app, d);
  const n = fr && Array.isArray(fr.sides) ? fr.sides.length : 0;
  if (n && SIDES.get(f.id) !== n) {
    SIDES.set(f.id, n);
    if (n === 2 && (f.distance2 == null || f.distance2 === '')) f.distance2 = '1';   // show the value in use
    d.renderFields();           // Distance 2 appears / disappears with the second side
  }
  if (!n) return null;
  const handles = [];
  const lengths = {};
  for (const s of fr.sides) {
    const L = +s.length;
    if (!(L > 1e-9) || !s.point || !s.dir) continue;
    lengths[s.key] = L;
    const typed = app.evalExpr(f[s.key] ?? 1);
    const frac = Number.isFinite(typed) ? Math.min(1, Math.max(0, typed)) : +s.value;
    // the frame's point is where the side ends for s.value: start the arrow's line one swept length back
    const v = +s.value * L;
    const origin = s.point.map((p, i) => p - s.dir[i] * v);
    handles.push({
      key: s.key, kind: 'linear', origin, dir: s.dir, value: frac * L,
      min: s.key === 'distance' ? L * 1e-3 : 0, max: L,
      fmt: (x) => fmtFrac(x / L),
    });
  }
  if (!handles.length) return null;
  const toFrac = (key, x) => fmtFrac(Math.min(1, Math.max(key === 'distance' ? 1e-3 : 0, x / lengths[key])));
  return {
    handles,
    onDrag: (key, x) => { d.f[key] = toFrac(key, x); app.previewFeature(); },   // preview when the drag rests (2I)
    onEnd: (key, x) => setDialogValue(app, d, key, toFrac(key, x)),
    // the value box shows and takes the fraction
    onText: (key, s) => setDialogValue(app, d, key, String(s).trim()),
  };
}
