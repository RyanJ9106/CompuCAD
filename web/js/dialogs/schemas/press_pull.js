// Dialog schema: Press Pull / Offset Face.
//   offsetType (Offset Face "Offset Type"):
//     'automatic' (default for new press pulls): Modify existing feature when every face maps to a parameter of the
//                 feature that made it, otherwise a new offset (the reason shows as a note);
//     'modify'    Modify existing feature: the extrude distance / hole diameter or depth / fillet radius / chamfer /
//                 revolve angle / shell thickness / box or cylinder size changes instead (an error when it can't);
//     'offset'    New offset: true offset face – neighbours extend / trim, round faces change radius, adjacent fillets
//                 are re-made (absent / legacy 'auto' = this);
//     'extrude'   the old prism / thicken tool body, joined / cut / kept as a new body.
//   OK with a resolved modify writes the edits into those features and drops the press pull (the timeline
//   keeps only the edited feature). Backend: cad/features/press_pull_modify.py; status offsetResolved / modify.

const isExtrude = (f) => f.offsetType === 'extrude' || f.operation === 'new';
const isModify = (f) => f.offsetType === 'modify' || f.offsetType === 'automatic';
// offset type the fields were last rendered for (a change re-renders: the Operation row shows / hides)
const SHOWN = new WeakMap();

// obj[path] = value (path from the backend edit, e.g. ['size', 2]); missing lists are created from `fill`
function setPath(obj, path, value, fill) {
  for (let i = 0; i < path.length - 1; i++) {
    const k = path[i];
    if (obj[k] == null) obj[k] = fill && i === path.length - 2 ? [...fill] : {};
    obj = obj[k];
  }
  obj[path[path.length - 1]] = value;
}

const describe = (mods) => mods.filter((e) => !String(e.label).startsWith('position'))
  .map((e) => `${e.name} ${e.label} ${e.from} → ${e.to}${e.unit === '°' ? '°' : ' mm'}`).join('; ');

// After OK: once the fresh rebuild says the press pull resolved to Modify existing feature, write the edits into
// the features and remove the press pull. The geometry is the same; only the timeline changes.
export async function commitModify(app, f) {
  if (!isModify(f)) return false;
  await app.rebuild();
  const feats = app.project.features;
  const i = feats.indexOf(f);
  if (i < 0 || app.dialog) return false;
  const st = ((app.payload && app.payload.features) || []).find((x) => x.id === f.id);
  if (!st || !['ok', 'warning'].includes(st.status) || st.offsetResolved !== 'modify' || !(st.modify || []).length) return false;
  const targets = st.modify.map((e) => feats.find((x) => x.id === e.feature));
  if (targets.some((F) => !F || feats.indexOf(F) >= i)) return false;
  st.modify.forEach((e, k) => setPath(targets[k], e.path, e.value, e.fill));
  feats.splice(i, 1);
  if (app.project.rollback != null && i < app.project.rollback) app.project.rollback--;
  app.scheduleSave(200);
  await app.rebuild();
  app.toast('Press Pull modified ' + describe(st.modify), 'ok');
  return true;
}

export default {
  press_pull: {
    title: 'PRESS PULL', icon: 'press_pull',
    defaults: () => ({ faces: { items: [] }, distance: '2', offsetType: 'automatic' }),
    fields: [
      { key: 'faces', type: 'presspull', label: 'Faces' },
      { key: 'offsetType', type: 'select', label: 'Offset type', show: (f) => { SHOWN.set(f, f.offsetType); return true; }, options: [['automatic', 'Automatic'], ['modify', 'Modify existing feature'],
        ['offset', 'New offset'], ['extrude', 'Extrude tool']] },
      { key: 'distance', type: 'expr', label: 'Distance' },
      { key: 'operation', type: 'select', label: 'Operation', show: (f) => isExtrude(f) && !isModify(f),
        options: [['', 'Auto (+ join, − cut)'], ['join', 'Join'], ['cut', 'Cut'], ['new', 'New Body']] },
    ],
    onChange: (dlg) => SHOWN.has(dlg.f) && SHOWN.get(dlg.f) !== dlg.f.offsetType,
    afterOk: (app, d) => { commitModify(app, d.f); },
    note: 'Automatic / Modify existing feature: a face made by a feature changes that feature instead – extrude end → '
      + 'distance, hole wall / floor → diameter / depth, fillet or chamfer face → its size, revolve end → angle, shell '
      + 'inner wall → thickness, box / cylinder face → size (the note above OK says what changes). New offset moves the '
      + 'faces along their normals and the neighbouring faces follow: flat faces, holes / bosses (radius), fillets '
      + '(radius), drafted faces; fillets next to a moved face are kept. Positive = outward (adds material), negative = '
      + 'inward. Extrude tool adds a prism on the face instead. Use ↑/↓ in the box to nudge. '
      + 'Pick an edge to fillet it or a sketch profile to extrude it instead (Press Pull).',
  },
};
