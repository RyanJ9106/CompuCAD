// Dialog schema: Rib.
import { lastSketch } from './common.js';
import { entityPolyline, planeBasis, to3 } from '../../viewer/sketchgeom.js';

// orange markers at the middle of the picked rib curves
function curveMarkers(dlg) {
  const f = dlg.f, app = dlg.app, out = [];
  const sk = app.payload && app.payload.sketches[f.sketch];
  if (!sk || !sk.plane || !sk.entities) return out;
  const b = planeBasis(sk.plane);
  const ids = f.entities && f.entities.length ? new Set(f.entities) : null;
  for (const ent of sk.entities) {
    if (ent.construction || !['line', 'arc', 'spline'].includes(ent.type) || (ids && !ids.has(ent.id))) continue;
    const poly = (entityPolyline(ent, sk.points) || []).filter(Boolean);
    if (!poly.length) continue;
    const q = poly[Math.floor(poly.length / 2)];
    const m = poly.length === 2 ? [(poly[0][0] + poly[1][0]) / 2, (poly[0][1] + poly[1][1]) / 2] : q;
    const p = to3(b, m[0], m[1]);
    out.push({ p: [p.x, p.y, p.z], color: 0xf39c34, size: 1.5 });
  }
  return out;
}

export default {
  rib: {
    title: 'RIB', icon: 'rib',
    defaults: (app) => ({ sketch: lastSketch(app), entities: [], thickness: '2', thicknessSide: 'symmetric', extent: 'next' }),
    fields: [
      { key: 'curves', type: 'curves', label: 'Curves' },
      { key: 'thicknessSide', type: 'seg', label: 'Thickness side', options: [['symmetric', 'Symmetric'], ['one', 'One side']] },
      { key: 'thickness', type: 'expr', label: 'Thickness' },
      { key: 'flipThickness', type: 'check', label: 'Flip thickness side', show: (f) => f.thicknessSide === 'one' },
      { key: 'extent', type: 'seg', label: 'Extent', options: [['next', 'To next'], ['depth', 'Depth']] },
      { key: 'depth', type: 'expr', label: 'Depth', show: (f) => f.extent === 'depth' || (!f.extent && !!f.depth) },
      { key: 'flip', type: 'check', label: 'Flip growth side' },
    ],
    note: 'Draw open lines / arcs on a plane through the walls (e.g. XZ across a corner). The curve ends extend until they meet the body; the rib fills the space to the body (To next) or a band of the given depth.',
    markers: curveMarkers,
  },
};
