// Helpers shared by dialog schemas: operation options and defaults that depend on the open project.
export const OPS = [['join', 'Join'], ['cut', 'Cut'], ['intersect', 'Intersect'], ['new', 'New Body']];

export const opField = { key: 'operation', type: 'select', label: 'Operation', options: OPS };
export const lastSketch = (app) => { const s = [...app.project.features.slice(0, app.insertIndex())].reverse().find((f) => f.type === 'sketch'); return s ? s.id : null; };
export const defaultOp = (app) => (app.payload && app.payload.bodies.length ? 'join' : 'new');
export const sketchHasPoints = (app) => { const id = lastSketch(app); const sk = id && app.project.features.find((f) => f.id === id); return !!(sk && (sk.entities || []).some((e) => e.type === 'point')); };
// "allowConsume" (cad/core/ops.py): let a Cut / Intersect remove a whole body instead of failing
export const consumeField = { key: 'allowConsume', type: 'check', label: 'Allow removing whole bodies', show: (f) => ['cut', 'intersect', 'auto'].includes(f.operation), tip: 'Normally a cut that would delete a whole body is an error. Tick to allow it.' };
