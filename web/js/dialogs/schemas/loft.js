// Dialog schema: Loft. Backend: cad/features/loft.py.
//   Sections   profiles, flat body faces or points (first / last only), in loft order (▲ ▼ to reorder)
//   End conditions per loft end, offered by the kind of the end section (profile-table drop-downs):
//              profile Free | Direction (takeoff angle + weight), face Free | Tangent (G1) | Smooth (G2) (+ weight),
//              point Point sharp | Point tangent (+ weight). Drag handles: manipulators/loft.js.
//   Guide type Rails (any number of rail rows, each a chain of sketch curves / body edges; none = plain loft) or
//              Centerline (one curve chain the loft follows)
//   Closed     loops the last section back to the first (>= 3 sections)
import { opField, defaultOp } from './common.js';
import { sectionLabel, sectionKind, sectionPoint } from '../fields/section.js';
import { planeBasis, to3 } from '../../viewer/sketchgeom.js';

// 3D centre of a section row: centroid of its picked (or auto) profiles, or of its picked faces
function sectionCenter(app, row) {
  if (row.point != null) return sectionPoint(app, row);
  if (row.faces && row.faces.items && row.faces.items.length) {
    const ps = row.faces.items.map((it) => it.q || it.p);
    return [0, 1, 2].map((k) => ps.reduce((s, p) => s + p[k], 0) / ps.length);
  }
  const sk = app.payload && app.payload.sketches[row.sketch];
  if (!sk || !sk.plane || !sk.regions || !sk.regions.length) return null;
  let regs;
  if (Array.isArray(row.profiles) && row.profiles.length) regs = row.profiles.map((s) => app.matchProfile(row.sketch, s)).filter(Boolean).map((h) => sk.regions[h.index]);
  else regs = sk.regions.filter((r) => r.depth % 2 === 0);
  regs = regs.filter((r) => r && r.centroid);
  if (!regs.length) return null;
  const u = regs.reduce((s, r) => s + r.centroid[0], 0) / regs.length, v = regs.reduce((s, r) => s + r.centroid[1], 0) / regs.length;
  const p = to3(planeBasis(sk.plane), u, v);
  return [p.x, p.y, p.z];
}

// end condition choices by the kind of the end section ([value, label]; the first is the default)
const CONDS = {
  profile: [['free', 'Free'], ['direction', 'Direction']],
  face: [['free', 'Free'], ['tangent', 'Tangent (G1)'], ['smooth', 'Smooth (G2)']],
  point: [['sharp', 'Point sharp'], ['pointTangent', 'Point tangent']],
};
const rowsOf = (f) => (Array.isArray(f.sections) ? f.sections : []);
const endRow = (f, end) => { const r = rowsOf(f); return end === 'start' ? r[0] : r[r.length - 1]; };
const endKind = (f, end) => sectionKind(endRow(f, end));
const hasEnds = (f) => !f.closed && rowsOf(f).length >= 2;
const condOf = (f, end) => { const k = endKind(f, end); const c = f[end + 'Condition']; return k && CONDS[k].some(([v]) => v === c) ? c : k ? CONDS[k][0][0] : null; };
const WEIGHTED = new Set(['direction', 'tangent', 'smooth', 'pointTangent']);

// one drop-down per section kind (only the one for the end section's kind is shown)
const condFields = (end, label) => Object.keys(CONDS).map((kind) => ({
  key: end + 'Condition', type: 'select', label, options: CONDS[kind],
  show: (f) => hasEnds(f) && endKind(f, end) === kind,
  tip: kind === 'profile' ? 'Direction: the loft leaves the profile at the takeoff angle (0° = square to the sketch plane, + = flares out)'
    : kind === 'face' ? 'Tangent / Smooth: the loft continues the body\u2019s side faces (G1 / G2)'
      : 'Point tangent: the loft ends in a dome instead of a sharp tip',
}));
const endFields = (end, word) => [
  ...condFields(end, `${word} condition`),
  { key: end + 'Angle', type: 'expr', label: `${word} takeoff angle (°)`, def: '0', show: (f) => hasEnds(f) && condOf(f, end) === 'direction' },
  { key: end + 'Weight', type: 'expr', label: (f) => `${word} ${condOf(f, end) === 'pointTangent' ? 'tangency' : 'takeoff'} weight`, def: '1',
    show: (f) => hasEnds(f) && WEIGHTED.has(condOf(f, end)) },
];

const isCenterline = (f) => f.guide === 'centerline';
const GUIDE = new WeakMap();   // feature -> guide type at the last change (a switch activates the new box)
const SHAPE = new WeakMap();   // feature -> what decides the visible fields, at the last change

// drop end conditions that no longer fit the end section (its kind changed): the drop-down shows the default
function fixConditions(f) {
  let changed = false;
  for (const end of ['start', 'end']) {
    const k = endKind(f, end), c = f[end + 'Condition'];
    if (c != null && (!k || !CONDS[k].some(([v]) => v === c))) { delete f[end + 'Condition']; changed = true; }
  }
  return changed;
}

export default {
  loft: {
    title: 'LOFT', icon: 'loft',
    defaults: (app) => ({ sections: [], guide: 'rails', rails: [], centerline: [{}], closed: false, ruled: false, operation: defaultOp(app) }),
    fields: [
      {
        key: 'sections', type: 'sections', label: 'Profiles',
        fields: [{ key: 'section', type: 'section', label: 'Profile' }],
        addOnPick: true, addLabel: 'Add profile', itemName: 'Profile',
        rowLabel: (row, i, dlg) => sectionLabel(dlg.app, row),
        empty: 'Click a profile, a flat face or a point for each section, in order',
      },
      ...endFields('start', 'Start'),
      ...endFields('end', 'End'),
      { key: 'guide', type: 'seg', label: 'Guide type', options: [['rails', 'Rails'], ['centerline', 'Centerline']],
        show: (f) => { if (!GUIDE.has(f)) GUIDE.set(f, f.guide || 'rails'); return true; } },
      {
        key: 'rails', type: 'list', label: 'Rails', show: (f) => !isCenterline(f), edges: true,
        fields: [{ key: 'path', type: 'path', label: 'Curves', edges: true }],
        addOnPick: true, addLabel: 'Add rail', itemName: 'Rail',
        empty: 'Optional: click a sketch curve or body edge that touches every section',
      },
      {
        key: 'centerline', type: 'list', label: 'Centerline', show: isCenterline, edges: true,
        fields: [{ key: 'path', type: 'path', label: 'Curves', edges: true }],
        min: 1, max: 1, reorder: false, newRow: () => ({}), itemName: 'Centerline',
      },
      { key: 'closed', type: 'check', label: 'Closed', tip: 'Loop the last section back to the first (needs three or more sections)' },
      { key: 'ruled', type: 'check', label: 'Ruled (straight)' },
      opField,
    ],
    onChange: (dlg) => {
      const f = dlg.f;
      if (isCenterline(f) && (!Array.isArray(f.centerline) || !f.centerline.length)) f.centerline = [{}];
      // switching the guide type moves the selection to its box; the re-render activates it
      const g = f.guide || 'rails', was = GUIDE.get(f);
      GUIDE.set(f, g);
      const switched = was != null && was !== g;
      if (switched) dlg.activeField = g === 'centerline' ? 'centerline' : 'rails';
      const fixed = fixConditions(f);
      // re-render when the visible fields change (a drop-down or check box only asks for a preview)
      const shape = JSON.stringify([g, f.closed, rowsOf(f).length, endKind(f, 'start'), endKind(f, 'end'), condOf(f, 'start'), condOf(f, 'end')]);
      const reshaped = SHAPE.get(f) !== shape;
      SHAPE.set(f, shape);
      return fixed || switched || reshaped;
    },
    note: 'Sections loft in list order (▲ ▼ to reorder). A point (sketch point, vertex, origin) may start or end the loft. '
      + 'Each section may hold several profiles of one sketch — every section needs the same number. Profiles with holes give a hollow loft. '
      + 'Drag the arrows at the ends to set the takeoff weight and angle.',
    // numbered markers at the section centres (the numbers match the list rows)
    markers: (dlg) => (dlg.f.sections || []).map((row, i) => {
      const p = sectionCenter(dlg.app, row);
      return p ? { p, color: 0x3d9df3, size: 2, label: String(i + 1) } : null;
    }).filter(Boolean),
  },
};
