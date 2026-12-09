// Test schema for the shared dialog field types (roadmap F5). Evaluated in the page by tests/f5_fields_browser.py:
// it registers FEATURES.f5test, which uses every F5 field type, and loads a small in-memory project
// (no file on disk, saving disabled) to pick from.
(async () => {
  const core = await import('/js/dialogs/core.js');
  const { group } = await import('/js/dialogs/fields/seg-group.js');
  core.FEATURES.f5test = {
    title: 'F5 FIELD TEST', icon: 'box',
    defaults: () => ({ sketch: 'sk' }),
    fields: [
      { key: 'obj', type: 'object', label: 'To object' },
      { key: 'targets', type: 'participants', label: 'Participants' },
      ...group('f5test.adv', 'Advanced', [
        { key: 'pt', type: 'point', label: 'Point' },
        { key: 'ax', type: 'axis2', label: 'Axis' },
      ], { collapsed: true }),
      {
        key: 'sets', type: 'list', label: 'Blend sets', addLabel: 'Add set',
        newRow: () => ({ edges: { items: [] }, radius: '1' }),
        fields: [{ key: 'edges', type: 'edges', label: 'Edges' }, { key: 'radius', type: 'expr', label: 'Radius' }],
      },
      {
        key: 'pts', type: 'list', label: 'Points', addOnPick: true, addLabel: 'Add points',
        fields: [{ key: 'p', type: 'point', label: 'Point' }],
      },
    ],
  };
  const app = window.app;
  app.scheduleSave = () => {}; app.save = async () => {};
  app.closeDialog(false, true);
  app.path = null;
  app.project = {
    format: 'cadproj', version: 1, name: 'f5 fields test', units: 'mm', material: 'PLA', parameters: {},
    features: [
      { id: 'bx', type: 'box', name: 'Block', size: [40, 30, 20], position: [40, 0, 0] },
      { id: 'cy', type: 'cylinder', name: 'Boss', diameter: 10, height: 15, position: [40, 0, 20], operation: 'new' },
      { id: 'sk', type: 'sketch', name: 'Sketch1', plane: 'XY', points: { p1: [-20, 20] }, entities: [{ id: 'h1', type: 'point', p: 'p1' }], constraints: [] },
    ],
    bodies: {}, rollback: null,
  };
  app.undoStack = []; app.redoStack = [];
  await app.rebuild();
  app.setNamedView('iso');
  await new Promise((r) => setTimeout(r, 400));
  app.viewer.fit();
  await new Promise((r) => setTimeout(r, 600));
  return { bodies: app.payload.bodies.map((b) => b.id), errors: app.payload.features.filter((f) => f.status === 'error').map((f) => f.id) };
})()
