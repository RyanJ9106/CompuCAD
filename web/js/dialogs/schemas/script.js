// Dialog schema: Script feature (CadQuery).
import { opField } from './common.js';

export default {
  script: {
    title: 'SCRIPT (CADQUERY)', icon: 'script',
    defaults: () => ({ code: '# P = parameter values, bodies = existing bodies\nresult = cq.Workplane("XY").box(20, 20, 10)\n', operation: 'new' }),
    fields: [{ key: 'code', type: 'code', label: 'Python' }, opField],
    note: 'Any CadQuery code. Set `result` to a Workplane or Shape. P["name"] gives parameter values.',
  },
};
