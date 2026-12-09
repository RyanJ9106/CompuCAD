// Shell: thickness arrow on the first removed face, pointing into the wall (Inside) or out of the body (Outside).
// Both: one arrow per side (insideThickness inwards, outsideThickness outwards). The open per-face thickness row
// gets its own arrow on its wall face instead. Hollow body (no faces): no handle.
import { activeRow } from '../dialogs/fields/list.js';
import { setDialogValue } from './set_value.js';
import { faceAnchor } from './thicken.js';

const fmt = (v) => String(+(+v).toFixed(3));

export default function shellManipulator(app, d) {
  const f = d.f;
  if (f.mode === 'closed') return null;
  const rows = Array.isArray(f.faceThickness) ? f.faceThickness : [];
  const ri = d.activeField === 'faceThickness' ? activeRow(d, 'faceThickness') : -1;
  if (ri >= 0 && ri < rows.length && rows[ri].face && rows[ri].face.p) {
    const row = rows[ri], it = row.face;
    const an = faceAnchor(app, it);
    const v = app.evalExpr(row.thickness ?? f.thickness);
    if (!an || !Number.isFinite(v)) return null;
    const n = an.n;
    const sgn = f.direction === 'outside' ? 1 : -1;
    const set = (s) => {
      if (!(app.evalExpr(s) > 0)) { app.toast(`Invalid thickness: ${s}`, 'err'); return; }
      row.thickness = s; d.renderFields(); app.updateManipulator(); app.previewFeature();
    };
    return {
      handles: [{ key: 'wall', kind: 'linear', origin: an.o, dir: n.map((x) => sgn * x), value: v, min: 0.01, labelAway: true, fmt }],
      onDrag: (k, val) => { row.thickness = fmt(Math.max(val, 0.01)); app.previewFeature(); },   // preview when the drag rests (2I)
      onEnd: (k, val) => set(fmt(Math.max(val, 0.01))), onText: (k, s) => set(s),
    };
  }
  const it = f.faces && f.faces.items && f.faces.items[0];
  const an = it && faceAnchor(app, it);
  if (!an) return null;
  const { o, n } = an;
  const dir = f.direction || 'inside';
  const ev = (k) => app.evalExpr(f[k] != null && f[k] !== '' ? f[k] : f.thickness);
  const handles = [];
  if (dir === 'inside' || dir === 'both') {
    handles.push({ key: dir === 'both' ? 'insideThickness' : 'thickness', kind: 'linear', origin: o, dir: n.map((x) => -x), value: ev(dir === 'both' ? 'insideThickness' : 'thickness'), min: 0.01, labelAway: true, fmt });
  }
  if (dir === 'outside' || dir === 'both') {
    handles.push({ key: dir === 'both' ? 'outsideThickness' : 'thickness', kind: 'linear', origin: o, dir: n, value: ev(dir === 'both' ? 'outsideThickness' : 'thickness'), min: 0.01, labelAway: true, fmt });
  }
  if (!handles.every((x) => Number.isFinite(x.value))) return null;
  return {
    handles,
    onDrag: (k, v) => { f[k] = fmt(Math.max(v, 0.01)); app.previewFeature(); },   // preview when the drag rests (2I)
    onEnd: (k, v) => setDialogValue(app, d, k, fmt(Math.max(v, 0.01))),
    onText: (k, s) => setDialogValue(app, d, k, s),
  };
}
