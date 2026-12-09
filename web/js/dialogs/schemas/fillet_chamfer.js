// Dialog schema: Fillet and chamfer (backend: cad/features/fillet_chamfer.py).
// Fillet type (Type drop-down): fillet (edges / faces, Radius type constant | chord | variable),
// rule (all sharp edges of faces / bodies, or the edges between two face sets, filtered to rounds / fillets),
// full_round (center face + optional side faces). Cross section = OCCT blend shape (Options group).
// Set 1 = the top-level `edges` + size (the JSON format every older file uses); "More sets" = `sets` rows with
// their own edges and size. All sets go into one OCCT maker per body, so corners between sets are blended.
// Edge field (fields/edges.js): click edges to toggle them, click a face to toggle a live face entry (all its
// sharp edges, re-found on every rebuild). Features field (fields/featsel.js, Stage 3): click a face to toggle
// the feature that made it (or pick one from the + list) = every sharp edge of that feature's faces, found by
// their persistent names on each rebuild; rule fillets take features in both sets (Between Faces/Features).
// Radius / distance handle: manipulators/fillet.js.
import { FIELDS } from '../fields/index.js';
import { group } from '../fields/seg-group.js';

const TANGENT_NOTE = 'OCCT always propagates along tangent-connected edges (highlighted with the selection).';

const edgeSummary = (row) => {
  const k = Array.isArray(row.features) ? row.features.length : 0;
  return FIELDS.edges.summary({ f: row }) + (k ? `, ${k} feature${k === 1 ? '' : 's'}` : '');
};

// chamfer type of a feature / row: legacy files have no chamferType (distance2 set = two distances)
export const chamferType = (f) => f.chamferType || (f.distance2 != null && f.distance2 !== '' ? 'two' : 'equal');

const CHAMFER_TYPES = [['equal', 'Equal'], ['two', 'Two dist.'], ['angle', 'Dist + angle']];

// chamfer size fields. The type's show() writes the implied chamferType of a legacy feature once, so the
// segmented control shows the type the backend actually uses (no geometric change).
const chamferFields = () => [
  { key: 'chamferType', type: 'seg', label: 'Type', options: CHAMFER_TYPES, show: (f) => { if (!f.chamferType) f.chamferType = chamferType(f); return true; } },
  { key: 'distance', type: 'expr', label: (f) => (chamferType(f) === 'equal' ? 'Distance' : 'Distance 1') },
  { key: 'distance2', type: 'expr', label: 'Distance 2', placeholder: '= distance 1', show: (f) => chamferType(f) === 'two' },
  { key: 'angle', type: 'expr', label: 'Angle', def: '45', show: (f) => chamferType(f) === 'angle' },
  { key: 'flip', type: 'check', label: 'Flip sides', show: (f) => chamferType(f) !== 'equal' },
];

const FILLET_TYPES = [['fillet', 'Fillet'], ['rule', 'Rule fillet'], ['full_round', 'Full round']];
const RADIUS_TYPES = [['constant', 'Constant'], ['chord', 'Chord length'], ['variable', 'Variable']];
const CROSS_SECTIONS = [['rational', 'Circular'], ['polynomial', 'Polynomial'], ['quasi_angular', 'Quasi-angular']];
const ftype = (f) => f.filletType || 'fillet';
const rtype = (row) => row.radiusType || 'constant';
const isType = (t) => (f) => ftype(f) === t;

// size fields of a fillet set (set 1 = the feature, "More sets" rows)
const radiusFields = (points) => [
  { key: 'radiusType', type: 'seg', label: 'Radius type', options: RADIUS_TYPES },
  { key: 'radius', type: 'expr', label: (r) => (rtype(r) === 'variable' ? 'Start radius' : 'Radius'), show: (r) => rtype(r) !== 'chord' },
  { key: 'chord', type: 'expr', label: 'Chord length', show: (r) => rtype(r) === 'chord', tip: 'Distance between the two lines where the fillet meets the faces' },
  { key: 'radiusEnd', type: 'expr', label: 'End radius', placeholder: '= start radius', show: (r) => rtype(r) === 'variable' },
  ...(points ? [{
    key: 'radiusPoints', type: 'list', label: 'Radius points', addLabel: 'Add point', itemName: 'Point', reorder: false,
    fields: [
      { key: 'position', type: 'expr', label: 'Position (0–1)' },
      { key: 'radius', type: 'expr', label: 'Radius' },
    ],
    newRow: (dlg, rows) => {
      const us = [0, ...rows.map((r) => +r.position).filter(Number.isFinite), 1].sort((a, b) => a - b);
      let u = 0.5, gap = 0;   // middle of the largest gap between existing points
      for (let i = 0; i < us.length - 1; i++) if (us[i + 1] - us[i] > gap) { gap = us[i + 1] - us[i]; u = (us[i] + us[i + 1]) / 2; }
      return { position: String(+u.toFixed(3)), radius: dlg.f.radius || '2' };
    },
    rowLabel: (row, i) => `Point ${i + 1} – at ${row.position}, r ${row.radius}`,
    show: (r) => isType('fillet')(r) && rtype(r) === 'variable',
  }] : []),
];

// a set switched to Chord length gets the chord of its current radius on a 90° edge (same fillet size)
function seedChord(dlg, row) {
  if (rtype(row) !== 'chord' || (row.chord != null && row.chord !== '')) return false;
  const r = dlg.app.evalExpr(row.radius ?? '1');
  row.chord = Number.isFinite(r) && r > 0 ? String(+(r * Math.SQRT2).toFixed(3)) : '2';
  return true;
}

export default {
  fillet: {
    title: 'FILLET', icon: 'fillet', defaults: () => ({ edges: { items: [] }, radius: '2' }),
    fields: [
      { key: 'filletType', type: 'seg', label: 'Type', options: FILLET_TYPES },
      // fillet
      { key: 'edges', type: 'edges', label: 'Edges', show: isType('fillet') },
      { key: 'features', type: 'featsel', label: 'Features', show: isType('fillet'), empty: 'None' },
      ...radiusFields(true).map((fd) => ({ ...fd, show: (f) => isType('fillet')(f) && (fd.show ? fd.show(f) : true) })),
      {
        key: 'sets', type: 'list', label: 'More sets', addLabel: 'Add set', itemName: 'Set', show: isType('fillet'),
        fields: [{ key: 'edges', type: 'edges', label: 'Edges' }, { key: 'features', type: 'featsel', label: 'Features', empty: 'None' }, ...radiusFields(false)],
        newRow: (dlg) => ({ edges: { items: [] }, radius: dlg.f.radius || '2' }),
        rowLabel: (row, i) => `Set ${i + 2} – ${edgeSummary(row)}`,
      },
      // rule fillet
      { key: 'faces', type: 'faces', label: 'Faces', show: isType('rule'), empty: 'Select faces' },
      { key: 'features', type: 'featsel', label: 'Features', show: isType('rule'), empty: 'None' },
      { key: 'bodies', type: 'bodies', label: 'Bodies', show: isType('rule') },
      { key: 'rule', type: 'seg', label: 'Rule', options: [['all', 'All edges'], ['between', 'Between faces/features']], show: isType('rule') },
      { key: 'faces2', type: 'faces', label: 'Faces 2', show: (f) => isType('rule')(f) && f.rule === 'between', empty: 'Select faces' },
      { key: 'features2', type: 'featsel', label: 'Features 2', show: (f) => isType('rule')(f) && f.rule === 'between', empty: 'None' },
      { key: 'radius', type: 'expr', label: 'Radius', show: isType('rule') },
      { key: 'edgeFilter', type: 'seg', label: 'Edges', options: [['both', 'Rounds + fillets'], ['rounds', 'Rounds only'], ['fillets', 'Fillets only']], show: isType('rule'),
        tip: 'Rounds = convex (outside) edges, fillets = concave (inside) edges' },
      // full round
      { key: 'center', type: 'faces', label: 'Center face', show: isType('full_round'), empty: 'Select a face' },
      { key: 'side1', type: 'faces', label: 'Side 1', max: 1, show: isType('full_round'), empty: 'Auto' },
      { key: 'side2', type: 'faces', label: 'Side 2', max: 1, show: isType('full_round'), empty: 'Auto' },
      ...group('fillet.options', 'Options', [
        { key: 'crossSection', type: 'select', label: 'Cross section', options: CROSS_SECTIONS, tip: 'Circular = exact arc; polynomial / quasi-angular are OCCT approximations' },
      ], { collapsed: true, show: (f) => !isType('full_round')(f) }),
    ],
    onChange(dlg) {
      let ch = seedChord(dlg, dlg.f);
      for (const r of Array.isArray(dlg.f.sets) ? dlg.f.sets : []) ch = seedChord(dlg, r) || ch;
      return ch;
    },
    note: `Fillet: click edges, or a face for all its edges; Features: click a face to take every edge of the feature that made it (stays live). Each set has its own radius. Rule fillet: every sharp edge of the faces / bodies (or between two face sets), rounds and/or fillets. Full round: click the top face of a rib or wall – the side faces are found automatically. ${TANGENT_NOTE}`,
  },
  chamfer: {
    title: 'CHAMFER', icon: 'chamfer', defaults: () => ({ edges: { items: [] }, chamferType: 'equal', distance: '1' }),
    fields: [
      { key: 'edges', type: 'edges', label: 'Edges' },
      { key: 'features', type: 'featsel', label: 'Features', empty: 'None' },
      ...chamferFields(),
      {
        key: 'sets', type: 'list', label: 'More sets', addLabel: 'Add set', itemName: 'Set',
        fields: [{ key: 'edges', type: 'edges', label: 'Edges' }, { key: 'features', type: 'featsel', label: 'Features', empty: 'None' }, ...chamferFields()],
        newRow: (dlg) => ({ edges: { items: [] }, chamferType: chamferType(dlg.f), distance: dlg.f.distance || '1' }),
        rowLabel: (row, i) => `Set ${i + 2} – ${edgeSummary(row)}`,
      },
    ],
    note: `Features: click a face to chamfer every edge of the feature that made it. Distance 1 is measured on the face you picked (or else the more horizontal face); Flip swaps the sides. ${TANGENT_NOTE}`,
  },
};
