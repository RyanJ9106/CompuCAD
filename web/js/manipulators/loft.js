// Loft: takeoff handles at the loft ends (end-condition weight / angle manipulators).
// The frame comes from the backend (payload.preview.handles, built by _handle_frame in cad/features/loft.py) for
// each end whose condition is not Free / Point sharp: {origin (section centre), dir (unit, into the loft),
// axis (in-plane unit), side (= axis x dir), rim (section outline point on centre -> side), span (to the next
// section), condition, draft (deg, tangent / smooth face conditions)}.
//   weight  arrow from the rim (the point for a point section) along the takeoff direction; its length is
//           weight x 0.25 x span (the backend's takeoff distance), its box shows / takes the weight
//   angle   Direction only: a lever at the rim square to the arrow (0° = pointing straight out of the section along
//           `side`); it tilts with the arrow, + = flares outward
// The last good frame is kept while the feature shows an error (e.g. a weight typed too large) as long as the
// sections are unchanged.
import { setDialogValue } from './set_value.js';

const fmt = (v) => String(+(+v).toFixed(2));
const DEG = Math.PI / 180;

function frameFor(app, d) {
  const pv = app.payload && app.payload.preview;
  const f = d.f;
  const key = JSON.stringify([f.sections, f.startCondition, f.endCondition, f.closed]);
  if (pv && pv.id === f.id && pv.handles && pv.handles.kind === 'loft') { d._lfFrame = { key, fr: pv.handles }; return pv.handles; }
  return d._lfFrame && d._lfFrame.key === key ? d._lfFrame.fr : null;
}

export default function loftManipulator(app, d) {
  const f = d.f;
  if (f.closed) return null;
  const fr = frameFor(app, d);
  if (!fr) return null;
  const handles = [];
  const unit = {};   // end -> world length of weight 1
  for (const end of ['start', 'end']) {
    const e = fr[end];
    if (!e || !(e.span > 1e-9)) continue;
    const cond = f[end + 'Condition'] || e.condition;
    if (!cond || cond === 'free' || cond === 'sharp') continue;
    const u = unit[end] = 0.25 * e.span;
    const wv = app.evalExpr(f[end + 'Weight'] ?? 1);
    const w = Number.isFinite(wv) ? wv : 1;
    const isPoint = e.kind === 'point';
    const at = isPoint ? e.origin : e.rim;
    let alpha = 0;
    if (cond === 'direction') { const a = app.evalExpr(f[end + 'Angle'] ?? 0); alpha = Number.isFinite(a) ? a : 0; }
    else if (cond === 'tangent' || cond === 'smooth') alpha = e.draft || 0;
    const ca = Math.cos(alpha * DEG), sa = Math.sin(alpha * DEG);
    const dir = e.dir.map((v, i) => ca * v + sa * e.side[i]);
    handles.push({
      key: end + 'Weight', kind: 'linear', origin: at, dir, value: w * u, min: 0.01 * u, max: (cond === 'smooth' ? 2.6 : 3.1) * u,
      fmt: (v) => 'w ' + fmt(v / u),
    });
    if (cond === 'direction') {
      // a lever square to the takeoff arrow (clear of its grab zone): ring about -axis from `side`, knob at
      // side cos a - dir sin a, so the handle value is -angle
      handles.push({
        key: end + 'Angle', kind: 'angle', origin: at, axis: e.axis.map((v) => -v), ref: e.side, radius: 70,
        value: -alpha, min: -88, max: 88, snap: 15, fmt: (v) => fmt(-v) + '°', label: 'active',
      });
    }
  }
  if (!handles.length) return null;
  const set = (key, s) => setDialogValue(app, d, key, s);
  return {
    handles,
    onDrag: (key, v) => {   // preview when the drag rests (2I)
      d.f[key] = key.endsWith('Weight') ? fmt(v / unit[key.replace('Weight', '')]) : fmt(-v);
      app.previewFeature();
    },
    onEnd: (key, v) => {
      if (key.endsWith('Weight')) set(key, fmt(v / unit[key.replace('Weight', '')]));
      else set(key, fmt(-v));
    },
    // typed text: the weight box shows (and takes) the weight, the angle box the angle
    onText: (key, s) => set(key, String(s).replace(/^\s*w\s*/i, '').replace(/°/g, '').trim()),
  };
}
