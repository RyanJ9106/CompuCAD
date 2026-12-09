// Coil: height arrow from the base centre along the axis and a diameter knob perpendicular to the axis
// (radial handle, value = radius; writes f.diameter = 2 r). The height arrow writes f.height (types Rev + H,
// H + P) or the revolutions = height / pitch (Rev + P); a flat spiral has no height arrow.
// The frame is the backend's (payload.preview.handles {kind: 'coil', origin, axis}: a picked base plane, the
// projected centre and Flip already applied), else position / direction from the dialog.
import { setDialogValue } from './set_value.js';
import { coilType } from '../dialogs/schemas/coil.js';

const fmt = (v) => String(+(+v).toFixed(3));

function frameFor(app, d) {
  const f = d.f, ev = (x) => app.evalExpr(x);
  const pv = app.payload && app.payload.preview;
  const key = JSON.stringify([f.plane, f.position, f.direction, f.flip]);
  if (pv && pv.id === f.id && pv.handles && pv.handles.kind === 'coil') { d._coilFrame = { key, fr: pv.handles }; return pv.handles; }
  if (d._coilFrame && d._coilFrame.key === key) return d._coilFrame.fr;
  if (f.plane) return null;
  const o = (f.position || ['0', '0', '0']).map(ev);
  let ax = (f.direction || ['0', '0', '1']).map(ev);
  const L = Math.hypot(...ax);
  if (!o.every(Number.isFinite) || !(L > 1e-9)) return null;
  ax = ax.map((v) => (f.flip ? -v : v) / L);
  return { origin: o, axis: ax };
}

export default function coilManipulator(app, d) {
  const f = d.f;
  const ev = (x) => app.evalExpr(x);
  const fr = frameFor(app, d);
  if (!fr) return null;
  const t = coilType(f);
  const D = ev(f.diameter), P = ev(f.pitch ?? 5);
  const H = t === 'revPitch' ? P * ev(f.turns ?? 5) : ev(f.height ?? 25);
  if (!Number.isFinite(D)) return null;
  const o = fr.origin, ax = fr.axis;
  // a direction perpendicular to the axis (world X projected, else world Y)
  const pick = Math.abs(ax[0]) < 0.9 ? [1, 0, 0] : [0, 1, 0];
  const dt = pick[0] * ax[0] + pick[1] * ax[1] + pick[2] * ax[2];
  let u = pick.map((v, i) => v - dt * ax[i]);
  const ul = Math.hypot(...u); u = u.map((v) => v / ul);
  const handles = [];
  if (t !== 'spiral' && Number.isFinite(H)) handles.push({ key: 'height', kind: 'linear', origin: o, dir: ax, value: H, min: 0.01, fmt });
  handles.push({ key: 'diameter', kind: 'radial', origin: o, dir: u, value: D / 2, min: 0.01, fmt: (v) => '⌀' + fmt(2 * v) });
  const setHeight = (s) => {
    if (t !== 'revPitch') { setDialogValue(app, d, 'height', s); return; }
    const h = ev(s);
    if (Number.isFinite(h) && P > 0) setDialogValue(app, d, 'turns', fmt(h / P));
  };
  return {
    handles,
    onDrag: (k, v) => {   // preview when the drag rests (2I)
      if (k !== 'height') f.diameter = fmt(2 * v);
      else if (t === 'revPitch') { if (P > 0) f.turns = fmt(v / P); }
      else f.height = fmt(v);
      app.previewFeature();
    },
    onEnd: (k, v) => (k === 'height' ? setHeight(fmt(v)) : setDialogValue(app, d, 'diameter', fmt(2 * v))),
    onText: (k, s) => {
      if (k === 'height') { setHeight(s); return; }
      setDialogValue(app, d, 'diameter', String(s).replace(/^\s*⌀\s*/, ''));   // the box shows and takes the diameter
    },
  };
}
