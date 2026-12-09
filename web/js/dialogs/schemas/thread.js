// Dialog schema: Thread ("Thread"). Pick a cylindrical face: with Modeled on the thread is cut into it
// (external: groove into the shaft at the major Ø; internal: into the hole at the tap / minor Ø); with Modeled
// off it is a cosmetic thread (no geometry, drawn on the face by viewer/cosmetic.js). The size is detected from
// the face and can be changed (ISO metric table from GET /api/threads). Without Full length, on-canvas arrows
// set the offset and the length (manipulators/thread.js).
// Features written before the face reference keep their absolute position / direction / diameter / pitch,
// shown as legacy fields until a face is picked.

const legacy = (f) => !f.face && (f.position != null || f.diameter != null);

export default {
  thread: {
    title: 'THREAD', icon: 'thread',
    defaults: () => ({ face: null, modeled: true, fullLength: true, offset: '0', length: '10', clearance: '0.15' }),
    fields: [
      { key: 'face', type: 'cylface', label: 'Face' },
      { key: 'modeled', type: 'check', label: 'Modeled', def: true, show: (f) => !legacy(f), tip: 'On: the thread groove is cut (needed to print a real thread). Off: cosmetic thread, drawn on the face only.' },
      { key: 'size', type: 'threadsize', label: 'Size', auto: 'Auto (from face)', show: (f) => !legacy(f) },
      { key: 'fullLength', type: 'check', label: 'Full length', show: (f) => !legacy(f) },
      { key: 'offset', type: 'expr', label: 'Offset', show: (f) => !legacy(f) && !f.fullLength },
      { key: 'length', type: 'expr', label: 'Length', show: (f) => legacy(f) || !f.fullLength },
      { key: 'flip', type: 'check', label: 'Start at other end', show: (f) => !legacy(f) && !f.fullLength },
      { key: 'leftHand', type: 'check', label: 'Left-hand' },
      { key: 'clearance', type: 'expr', label: 'Print clearance', show: (f) => f.modeled !== false },
      // legacy absolute placement (old features without a face reference)
      { key: 'internal', type: 'check', label: 'Internal (in a hole)', show: legacy },
      { key: 'diameter', type: 'expr', label: 'Nominal ⌀', show: legacy },
      { key: 'pitch', type: 'expr', label: 'Pitch', show: legacy },
      { key: 'position', type: 'vec3', label: 'Start point', show: legacy },
      { key: 'direction', type: 'vec3', label: 'Direction', show: legacy },
      { key: 'operation', type: 'select', label: 'Operation', show: (f) => f.modeled !== false, options: [['', 'Cut into face'], ['new', 'New body (threaded rod)']] },
    ],
    note: 'Pick a shaft (model it at the nominal ⌀, e.g. 8 for M8) or a hole (model it at the tap drill, e.g. 6.8 for M8). '
      + 'The ISO 60° thread is cut into the face. Print clearance is a radial allowance for FDM (external smaller, internal larger).',
  },
};
