// Dialog schema: Split Body.
//   toolType 'plane'  -> plane (origin plane / construction plane / planar face); keep all | above | below
//   toolType 'object' -> tool (F5 object: plane, planar or curved face, or body)
//   toolType 'sketch' -> sketch + entities (sketch curves swept along the sketch normal)
//   toolType 'body'   -> toolBody; keep all | above (= outside the tool) | below (= inside the tool)
//   extendTool (default on): a face / sketch line is grown so it crosses the whole body
// Bodies empty = every body the tool crosses. A tool body itself is never split and stays.
const toolType = (f) => f.toolType || (f.toolBody ? 'body' : f.sketch && !f.tool ? 'sketch' : f.tool ? 'object' : 'plane');
const isBody = (f) => toolType(f) === 'body' || (toolType(f) === 'object' && f.tool && f.tool.kind === 'body');

export default {
  split_body: {
    title: 'SPLIT BODY', icon: 'split_body',
    defaults: () => ({ bodies: [], toolType: 'plane', plane: 'XY', toolBody: null, keep: 'all', extendTool: true }),
    fields: [
      { key: 'bodies', type: 'bodies', label: 'Bodies', placeholder: 'all' },
      { key: 'toolType', type: 'seg', label: 'Splitting tool',
        options: [['plane', 'Plane'], ['object', 'Face / body'], ['sketch', 'Sketch'], ['body', 'Body']] },
      { key: 'plane', type: 'plane', label: 'Splitting plane', show: (f) => toolType(f) === 'plane' },
      { key: 'tool', type: 'object', label: 'Splitting tool', accept: ['face', 'plane', 'body'], show: (f) => toolType(f) === 'object' },
      { key: 'curves', type: 'curves', label: 'Sketch curves', closed: true, show: (f) => toolType(f) === 'sketch' },
      { key: 'toolBody', type: 'body', label: 'Tool body', show: (f) => toolType(f) === 'body' },
      { key: 'extendTool', type: 'check', label: 'Extend splitting tool', show: (f) => ['object', 'sketch'].includes(toolType(f)) && !isBody(f) },
      { key: 'keep', type: 'seg', label: 'Keep', show: (f) => !isBody(f), options: [['all', 'Both'], ['above', 'Normal side'], ['below', 'Back side']] },
      { key: 'keep', type: 'seg', label: 'Keep', show: isBody, options: [['all', 'Both'], ['above', 'Outside tool'], ['below', 'Inside tool']] },
    ],
    note: 'Leave Bodies empty to split every body the tool crosses. A curved face or sketch curves split along their '
      + 'own shape; Extend splitting tool grows them across the whole body. Handy for printing big parts in pieces.',
  },
};
