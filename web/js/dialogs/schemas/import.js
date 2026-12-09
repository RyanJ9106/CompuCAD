// Dialog schema: Import STEP.
import { opField } from './common.js';

export default {
  import: {
    title: 'IMPORT STEP', icon: 'import', defaults: () => ({ file: 'imports/part.step', operation: 'new' }),
    fields: [{ key: 'file', type: 'text', label: 'File path' }, { key: 'scale', type: 'expr', label: 'Scale', def: '1' }, { key: 'translate', type: 'vec3', label: 'Translate' }, opField],
    note: 'Path relative to the CompuCAD folder (put files in /imports).',
  },
};
