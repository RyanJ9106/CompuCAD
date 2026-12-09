// Revolve: angle ring(s) on the revolve axis (rotary manipulator).
// The frame comes from the backend (payload.preview.handles, built in cad/features/revolve.py from the resolved
// and projected axis): {origin (on the axis, level with the profile centroid), axis (unit, positive angle =
// right-hand rule), ref (unit, axis -> profile centroid), radius}. The last good frame is kept while the
// feature shows an error (e.g. an angle typed out of range) as long as the axis selection is unchanged.
//   One side   one knob, value = angle (negative = the other way)
//   Two sides  'angle' forward and 'angle2' backward (both >= 0)
//   Symmetric  one knob at half the total angle; dragging it sets the total
// While a knob is dragged, the profile swept by the current angle is drawn client-side (ghost.js, 2I); the
// backend preview runs when the drag rests and on release.
import { profileTris, revolveGhost } from './ghost.js';

const fmt = (v) => String(+(+v).toFixed(2));

function frameFor(app, d) {
  const pv = app.payload && app.payload.preview;
  const key = JSON.stringify([d.f.axis, d.f.sketch, d.f.profiles, d.f.faces, d.f.projectAxis]);
  if (pv && pv.id === d.f.id && pv.handles && pv.handles.kind === 'revolve') { d._rvFrame = { key, fr: pv.handles }; return pv.handles; }
  return d._rvFrame && d._rvFrame.key === key ? d._rvFrame.fr : null;
}

export default function revolveManipulator(app, d) {
  const f = d.f;
  if ((f.extent || 'angle') !== 'angle') return null;
  const fr = frameFor(app, d);
  if (!fr || !(fr.radius > 1e-6)) return null;
  const sgn = f.flip ? -1 : 1;
  const axis = fr.axis.map((v) => v * sgn);
  const back = axis.map((v) => -v);
  const R = Math.max(fr.radius, 2);
  const dir = f.direction || (f.symmetric ? 'symmetric' : 'one');
  const a1 = app.evalExpr(f.angle ?? 360);
  const base = { kind: 'angle', origin: fr.origin, ref: fr.ref, worldRadius: R, snap: 15 };
  let handles;
  if (dir === 'two') {
    const a2 = app.evalExpr(f.angle2 ?? 90);
    handles = [
      { ...base, key: 'angle', axis, value: Number.isFinite(a1) ? a1 : 0, min: 0, max: 360, fmt: (v) => fmt(v) + '°' },
      { ...base, key: 'angle2', axis: back, value: Number.isFinite(a2) ? a2 : 0, min: 0, max: 360, fmt: (v) => fmt(v) + '°' },
    ];
  } else if (dir === 'symmetric') {
    handles = [{ ...base, key: 'angle', axis, value: Number.isFinite(a1) ? a1 / 2 : 0, min: 0, max: 180, fmt: (v) => fmt(2 * v) + '°' }];
  } else {
    handles = [{ ...base, key: 'angle', axis, value: Number.isFinite(a1) ? a1 : 0, min: -360, max: 360, fmt: (v) => fmt(v) + '°' }];
  }
  const sym = dir === 'symmetric';
  // drag ghost: angle / symmetric sweep about `axis`, angle2 the other way
  const sweep = revolveGhost(profileTris(app, f), fr.origin, axis);
  if (sweep) {
    const cut = () => f.operation === 'cut' || f.operation === 'intersect';
    for (const h of handles) {
      h.ghostFn = (v) => (h.key === 'angle2' ? sweep(-v, 0, cut()) : sym ? sweep(-v, v, cut()) : sweep(0, v, cut()));
    }
  }
  const set = (key, s) => {
    s = String(s).replace(/°/g, '').trim();
    if (!Number.isFinite(app.evalExpr(s))) { app.toast('Invalid angle: ' + s, 'err'); return; }
    f[key] = s;
    d.renderFields();
    app.updateManipulator();
    app.previewFeature();
  };
  return {
    handles,
    // live: write the value (the backend preview follows when the drag rests); release: also refresh the dialog
    onDrag: (key, v) => { f[key] = fmt(sym ? 2 * v : v); app.previewFeature(); },
    onEnd: (key, v) => set(key, fmt(sym ? 2 * v : v)),
    // typed text: the symmetric box shows (and takes) the total angle
    onText: (key, s) => set(key, s),
  };
}
