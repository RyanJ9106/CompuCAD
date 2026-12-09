// Dialog schema: Combine.
//   target (body), tools (bodies; the target is ignored if also listed), operation join | cut | intersect,
//   keepTools. The rebuild status carries `participants` = [target, ...tools].
import { OPS } from './common.js';

export default {
  combine: {
    title: 'COMBINE', icon: 'combine', defaults: () => ({ target: null, tools: [], operation: 'join', keepTools: false }),
    fields: [
      { key: 'target', type: 'body', label: 'Target body' }, { key: 'tools', type: 'bodies', label: 'Tool bodies' },
      { key: 'operation', type: 'select', label: 'Operation', options: OPS.slice(0, 3) }, { key: 'keepTools', type: 'check', label: 'Keep tools' },
    ],
    note: 'Join: tools that do not touch the target stay separate. Cut / intersect only use tools that overlap the target.',
  },
};
