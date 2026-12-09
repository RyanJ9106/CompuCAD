// Dialog schemas: Construction plane, axis and point (the usual Construct panel: one toolbar command per type,
// each opening one of these dialogs with a preset `mode`). Picks use the `cref` field (fields/cref.js), which
// stores the references cad/features/construct.py resolves; the preview (viewer/construction.js) and the drag
// handles (manipulators/construct.js) come from payload.preview.handles.
// A field key appears once per schema (the dialog finds the active field by key); fields shared by several
// modes take their label / options from functions of the feature. Order matters: the first visible selection
// is active when the dialog opens (Plane at angle: the line before the optional zero reference).

const PLANE_MODES = [
  ['offset', 'Offset plane'], ['angle', 'Plane at angle'], ['tangent', 'Tangent plane'], ['midplane', 'Midplane'],
  ['two_edges', 'Plane through two edges'], ['points', 'Plane through three points'],
  ['tangent_at_point', 'Plane tangent to face at point'], ['along_path', 'Plane along path'],
];
const AXIS_MODES = [
  ['ref', 'Axis through cylinder / cone / torus / edge'], ['perp_at_point', 'Axis perpendicular at point'],
  ['two_planes', 'Axis through two planes'], ['points', 'Axis through two points'],
  ['point_face', 'Axis perpendicular to face at point'],
];
const POINT_MODES = [
  ['at', 'Point at vertex'], ['two_edges', 'Point through two edges'], ['three_planes', 'Point through three planes'],
  ['center', 'Point at centre of circle / sphere / torus'], ['edge_plane', 'Point at edge and plane'],
  ['along_path', 'Point along path'], ['coords', 'Point at coordinates'],
];

const is = (...modes) => (f) => modes.includes(f.mode);
const cref = (key, as, label, show, extra = {}) => ({ key, type: 'cref', as, label, show, ...extra });

// Along path: the usual Extent / Distance Type and its inputs
const pathFields = [
  { key: 'path', type: 'path', edges: true, label: 'Path', show: is('along_path') },
  { key: 'extentType', type: 'select', label: 'Distance type', show: is('along_path'),
    options: [['proportional', 'Proportional'], ['physical', 'Physical'], ['to', 'To object']] },
  { key: 'distance', type: 'expr', label: (f) => ((f.extentType || 'proportional') === 'proportional' ? 'Distance (0–1)' : 'Distance'),
    show: (f) => f.mode === 'along_path' && f.extentType !== 'to' },
  cref('toObject', 'point', 'Reference', (f) => f.mode === 'along_path' && f.extentType === 'to'),
  { key: 'toOffset', type: 'expr', label: 'Offset', show: (f) => f.mode === 'along_path' && f.extentType === 'to' },
];

// what the dialog last rendered (Type / distance type) per feature: recorded by the Type row's label function,
// which renderFields calls on every render
const SHOWN = new WeakMap();
const typeLabel = (f) => { SHOWN.set(f, { mode: f.mode, ext: f.extentType || 'proportional' }); return 'Type'; };

// schema onChange: re-render on a Type change (other fields show) and reset the inputs the new type does not
// show; when the distance type changes keep the position where it is (converts the value)
function onChange(dlg) {
  const f = dlg.f;
  const st = SHOWN.get(f);
  if (!st) return false;
  let rerender = false;
  if (st.mode !== f.mode) {
    rerender = true;
    if (dlg.type === 'plane') {
      // every plane type but midplane applies `offset` and `angle` means something else per type: keep each
      // only where the new type shows it
      if (f.mode === 'offset') { if (f.offset == null) f.offset = '10'; } else delete f.offset;
      if (f.mode === 'angle' || f.mode === 'tangent') { f.angle = f.mode === 'angle' ? '45' : '0'; delete f.base; } else delete f.angle;
    }
    if (f.mode === 'along_path' && f.distance == null) { f.extentType = f.extentType || 'proportional'; f.distance = '0.5'; }
    st.mode = f.mode;
  }
  const ext = f.extentType || 'proportional';
  if (st.ext !== ext) {
    const pv = dlg.app.payload && dlg.app.payload.preview;
    const h = pv && pv.id === f.id && pv.handles && pv.handles.path;
    if (h && h.length > 0) {
      if (ext === 'proportional') f.distance = String(+(h.s / h.length).toFixed(4));
      else if (ext === 'physical') f.distance = String(+h.s.toFixed(3));
    } else if (ext === 'proportional' && st.ext === 'physical') f.distance = '0.5';
    st.ext = ext;
    rerender = true;
  }
  return rerender;
}

// yellow markers at typed [x, y, z] points (picked references are highlighted by their fields)
const typedPoints = (dlg) => {
  const f = dlg.f, out = [];
  for (const k of ['p1', 'p2', 'p3', 'point', 'position']) {
    const v = f[k];
    if (Array.isArray(v) && v.length === 3) out.push({ p: v.map((x) => dlg.app.evalExpr(x)), color: 0xe8c95a, size: 2 });
  }
  return out;
};

const nextFree = (used, base) => { let n = 1; while (used.has(base + n)) n++; return base + n; };

export default {
  plane: {
    title: 'CONSTRUCTION PLANE', icon: 'plane',
    defaults: () => ({ mode: 'offset', base: null, offset: '10' }),
    onChange,
    fields: [
      { key: 'mode', type: 'select', label: typeLabel, options: PLANE_MODES },
      cref('axis', 'line', 'Line', is('angle')),
      cref('face', 'face', 'Face', is('tangent', 'tangent_at_point'), {
        faceTypes: (f) => (f.mode === 'tangent' ? ['cylinder', 'cone'] : undefined),
        prompt: (f) => (f.mode === 'tangent' ? 'Select a cylindrical or conical face' : 'Select a face'),
      }),
      cref('point', 'point', 'Point', is('tangent_at_point'), { optional: true, prompt: 'Select a point (default: where the face was clicked)' }),
      cref('base', 'plane', (f) => (f.mode === 'midplane' ? 'Plane 1' : (f.mode || 'offset') === 'offset' ? 'Plane' : 'Reference'),
        is('offset', 'midplane', 'angle', 'tangent'),
        { optional: (f) => f.mode === 'angle' || f.mode === 'tangent',
          prompt: (f) => (f.mode === 'angle' || f.mode === 'tangent' ? 'Select a zero-angle reference plane' : 'Select a plane or planar face') }),
      cref('base2', 'plane', 'Plane 2', is('midplane')),
      cref('edge1', 'line', 'Edge 1', is('two_edges')),
      cref('edge2', 'line', 'Edge 2', is('two_edges')),
      cref('p1', 'point', 'Point 1', is('points')),
      cref('p2', 'point', 'Point 2', is('points')),
      cref('p3', 'point', 'Point 3', is('points')),
      ...pathFields,
      { key: 'offset', type: 'expr', label: 'Distance', show: (f) => (f.mode || 'offset') === 'offset' },
      { key: 'angle', type: 'expr', label: (f) => ((f.mode || 'offset') === 'offset' ? 'Tilt angle' : 'Angle'),
        show: (f) => f.mode === 'angle' || f.mode === 'tangent' || ((f.mode || 'offset') === 'offset' && f.angle != null && +f.angle !== 0) },
    ],
    markers: typedPoints,
  },
  axis: {
    title: 'CONSTRUCTION AXIS', icon: 'axis',
    defaults: () => ({ mode: 'ref', ref: null }),
    onChange,
    fields: [
      { key: 'mode', type: 'select', label: typeLabel, options: AXIS_MODES },
      cref('ref', 'line', 'Object', is('ref'), { accept: ['axisface'] }),
      cref('face', 'face', 'Face', is('perp_at_point', 'point_face'), { accept: ['plane'] }),
      cref('point', 'point', 'Point', is('perp_at_point', 'point_face'), {
        optional: (f) => f.mode === 'perp_at_point',
        prompt: (f) => (f.mode === 'perp_at_point' ? 'Select a point (default: where the face was clicked)' : 'Select a point'),
      }),
      cref('base', 'plane', 'Plane 1', is('two_planes')),
      cref('base2', 'plane', 'Plane 2', is('two_planes')),
      cref('p1', 'point', 'Point 1', is('points')),
      cref('p2', 'point', 'Point 2', is('points')),
      { key: 'flip', type: 'check', label: 'Flip direction' },
    ],
    markers: typedPoints,
  },
  point: {
    title: 'CONSTRUCTION POINT', icon: 'cpoint',
    // no TYPE_NAMES / ID_PREFIXES entry needed: Point1 / pt1 come from here
    defaults: (app) => {
      const fs = app.project.features;
      return { id: nextFree(new Set(fs.map((f) => f.id)), 'pt'), name: nextFree(new Set(fs.map((f) => f.name)), 'Point'), mode: 'at', point: null };
    },
    onChange,
    fields: [
      { key: 'mode', type: 'select', label: typeLabel, options: POINT_MODES },
      cref('point', (f) => (f.mode === 'center' ? 'center' : 'point'), (f) => (f.mode === 'center' ? 'Circle / sphere' : 'Vertex'), is('at', 'center')),
      cref('edge1', 'line', 'Edge 1', is('two_edges')),
      cref('edge2', 'line', 'Edge 2', is('two_edges')),
      cref('base', 'plane', 'Plane 1', is('three_planes')),
      cref('base2', 'plane', 'Plane 2', is('three_planes')),
      cref('base3', 'plane', 'Plane 3', is('three_planes')),
      cref('edge', 'line', 'Edge', is('edge_plane')),
      cref('plane', 'plane', 'Plane', is('edge_plane')),
      ...pathFields,
      { key: 'position', type: 'vec3', label: 'Position', show: is('coords') },
    ],
    markers: typedPoints,
  },
};
