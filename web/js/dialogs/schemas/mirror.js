// Dialog schema: Mirror. Object type Faces | Bodies | Features (shared with pattern.js); mirrored bodies are a new body by
// default, Join fuses the copy only when it touches the source. The plane may be an origin / construction
// plane or any planar face.
import { objectFields } from './pattern.js';

export default {
  mirror: {
    title: 'MIRROR', icon: 'mirror', defaults: () => ({ features: [], operation: 'new', plane: 'YZ' }),
    fields: [...objectFields(), { key: 'plane', type: 'plane', label: 'Mirror plane' }],
  },
};
