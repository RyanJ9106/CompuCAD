// Dialog schema: Rectangular, circular and path pattern (backend: cad/features/pattern_mirror_move.py).
// Object type Faces | Bodies | Features (order) picks which selection is used; body copies are New bodies
// (default) or Join (only copies that touch the source fuse). Features are picked by clicking one of their faces
// in the canvas, in the timeline or in the checklist (fields/features.js); fillets / chamfers / shells are
// patterned by their before/after delta. Faces: the material the picked faces enclose (a boss, a pocket) is
// repeated (cad/features/pmm_delta.py). Directions / the axis use the F5 axis2 field (world / construction axes,
// sketch lines, straight or circular edges, cylindrical faces). Pattern on Path takes sketch curves or body
// edges (one chain). Every pattern has Suppression (click instance dots in the canvas, manipulators/pattern.js)
// and, for features, Compute Identical (copy the tool body) | Adjust (re-run the feature at every instance).
import { group } from '../fields/seg-group.js';

// --- shared with mirror.js -------------------------------------------------------------------------------
const has = (v) => Array.isArray(v) && v.length > 0;

// Legacy features (no patternType / operation) get the explicit keys the dialog edits, with the meaning the
// backend gives the old keys. Runs from the first field's `show` on every render (idempotent).
const hasFaces = (f) => !!(f.faces && Array.isArray(f.faces.items) && f.faces.items.length);
export function normPattern(f) {
  if (!f.patternType) f.patternType = has(f.features) ? 'features' : has(f.bodies) ? 'bodies' : hasFaces(f) ? 'faces' : 'features';
  if (f.patternType === 'bodies' && !f.operation) {
    f.operation = f.join === false ? 'new' : 'join';
    delete f.join;
  }
  return true;
}
export const isBodies = (f) => f.patternType === 'bodies';
export const isFaces = (f) => f.patternType === 'faces';
export const isFeatures = (f) => !isBodies(f) && !isFaces(f);

// The "Suppression" + "Compute option" rows shared by the three patterns
const tailFields = [
  { key: 'skip', type: 'skip', label: 'Suppressed' },
  { key: 'compute', type: 'seg', label: 'Compute', options: [['identical', 'Identical'], ['adjust', 'Adjust']], show: isFeatures,
    tip: 'Identical copies the feature’s result; Adjust re-runs the feature at every instance (extents such as To face / All are solved there).' },
];
const normCompute = (f) => { if (f.compute === 'optimized') f.compute = 'identical'; };

export const objectFields = (norm = normPattern) => [
  { key: 'patternType', type: 'seg', label: 'Object type', options: [['faces', 'Faces'], ['bodies', 'Bodies'], ['features', 'Features']], show: norm },
  { key: 'faces', type: 'faces', label: 'Faces', show: isFaces, empty: 'Select faces' },
  { key: 'features', type: 'features', label: 'Features', show: isFeatures },
  { key: 'bodies', type: 'bodies', label: 'Bodies', show: isBodies },
  { key: 'operation', type: 'seg', label: 'Copies', options: [['new', 'New bodies'], ['join', 'Join']], show: isBodies },
];

// --- rectangular ------------------------------------------------------------------------------------------
const direction = (n) => [
  { key: `dir${n}`, type: 'axis2', label: `Direction ${n}`, noSketch: true },
  { key: `flip${n}`, type: 'check', label: 'Flip' },
  { key: `distribution${n}`, type: 'seg', label: 'Distribution', options: [['spacing', 'Spacing'], ['extent', 'Extent']] },
  { key: `symmetric${n}`, type: 'seg', label: 'Direction type', options: [[false, 'One side'], [true, 'Symmetric']] },
  { key: `count${n}`, type: 'expr', label: 'Quantity', ...(n === 2 ? { placeholder: '(none)' } : {}) },
  { key: `spacing${n}`, type: 'expr', label: (f) => (f[`distribution${n}`] === 'extent' ? 'Distance' : 'Spacing') },
];

function normRect(f) {
  normPattern(f); normCompute(f);
  // legacy `extentMode: 'total'` = extent in both directions
  if (f.extentMode === 'total') {
    f.distribution1 = f.distribution1 || 'extent'; f.distribution2 = f.distribution2 || 'extent';
    delete f.extentMode;
  }
  return true;
}

// --- circular ---------------------------------------------------------------------------------------------
function normCirc(f) {
  normPattern(f); normCompute(f);
  if (!f.extentType) {
    const a = Number(f.angle ?? 360);   // an expression string counts as "angle"
    f.extentType = Number.isFinite(a) && Math.abs(Math.abs(a) - 360) < 1e-9 ? 'full' : 'angle';
  }
  return true;
}

export default {
  pattern_rect: {
    title: 'RECTANGULAR PATTERN', icon: 'pattern_rect',
    defaults: () => ({
      features: [], operation: 'new',
      dir1: { world: 'X' }, distribution1: 'spacing', symmetric1: false, count1: '3', spacing1: '10',
      dir2: { world: 'Y' }, distribution2: 'spacing', symmetric2: false, count2: '', spacing2: '10',
    }),
    fields: [
      ...objectFields(normRect),
      ...direction(1),
      ...group('pattern.dir2', 'Direction 2', direction(2), { collapsed: true }),
      ...tailFields,
    ],
    note: 'Symmetric: Quantity counts one side (the original sits in the middle). Extent: Distance spans one side.',
  },
  pattern_circ: {
    title: 'CIRCULAR PATTERN', icon: 'pattern_circ',
    defaults: () => ({ features: [], operation: 'new', axis: { world: 'Z' }, extentType: 'full', count: '6', angle: '360' }),
    fields: [
      ...objectFields(normCirc),
      { key: 'axis', type: 'axis2', label: 'Axis', noSketch: true },
      { key: 'extentType', type: 'seg', label: 'Type', options: [['full', 'Full'], ['angle', 'Angle'], ['symmetric', 'Symmetric']] },
      { key: 'count', type: 'expr', label: (f) => (f.extentType === 'symmetric' ? 'Quantity / side' : 'Quantity') },
      { key: 'angle', type: 'expr', label: (f) => (f.extentType === 'symmetric' ? 'Total angle (±½)' : 'Total angle'), show: (f) => f.extentType !== 'full' },
      { key: 'flip', type: 'check', label: 'Flip' },
      ...tailFields,
    ],
  },
  pattern_path: {
    title: 'PATTERN ON PATH', icon: 'pattern_path',
    defaults: () => ({ features: [], operation: 'new', path: null, chain: true, distribution: 'extent', count: '3', distance: '',
      startPoint: '0', symmetric: false, orientation: 'identical', flip: false }),
    fields: [
      ...objectFields((f) => { normPattern(f); normCompute(f); return true; }),
      { key: 'path', type: 'path', label: 'Path', edges: true },
      { key: 'distribution', type: 'seg', label: 'Distribution', options: [['extent', 'Extent'], ['spacing', 'Spacing']] },
      { key: 'count', type: 'expr', label: (f) => (f.symmetric ? 'Quantity / side' : 'Quantity') },
      { key: 'distance', type: 'expr', label: (f) => (f.distribution === 'spacing' ? 'Spacing' : 'Distance'),
        placeholder: '(to the end of the path)' },
      { key: 'startPoint', type: 'expr', label: 'Start point (0–1)' },
      { key: 'symmetric', type: 'seg', label: 'Direction type', options: [[false, 'One side'], [true, 'Symmetric']] },
      { key: 'orientation', type: 'seg', label: 'Orientation', options: [['identical', 'Identical'], ['path', 'Path direction']] },
      { key: 'flip', type: 'check', label: 'Flip' },
      ...tailFields,
    ],
    note: 'Start point: where the original sits on the path (0 = start, 1 = end). Extent spreads the instances over '
      + 'Distance (empty: to the end of the path); Spacing puts Distance between neighbours. Path direction turns '
      + 'the copies with the path.',
  },
};
