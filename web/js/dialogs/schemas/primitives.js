// Dialog schema: Primitives: box, cylinder, sphere, torus, cone.
import { opField, defaultOp } from './common.js';

export default {
  box: {
    title: 'BOX', icon: 'box', defaults: (app) => ({ size: ['20', '20', '10'], position: ['0', '0', '0'], centered: true, operation: defaultOp(app) === 'join' ? 'join' : 'new' }),
    fields: [{ key: 'size', type: 'vec3', label: 'Size X/Y/Z' }, { key: 'position', type: 'vec3', label: 'Position' }, { key: 'centered', type: 'check', label: 'Centre in XY' }, opField],
  },
  cylinder: {
    title: 'CYLINDER', icon: 'cylinder', defaults: () => ({ diameter: '20', height: '10', position: ['0', '0', '0'], direction: ['0', '0', '1'], operation: 'new' }),
    fields: [{ key: 'diameter', type: 'expr', label: 'Diameter' }, { key: 'height', type: 'expr', label: 'Height' }, { key: 'position', type: 'vec3', label: 'Base centre' }, { key: 'direction', type: 'vec3', label: 'Axis' }, opField],
  },
  sphere: {
    title: 'SPHERE', icon: 'sphere', defaults: () => ({ diameter: '20', position: ['0', '0', '10'], operation: 'new' }),
    fields: [{ key: 'diameter', type: 'expr', label: 'Diameter' }, { key: 'position', type: 'vec3', label: 'Centre' }, opField],
  },
  torus: {
    title: 'TORUS', icon: 'torus', defaults: () => ({ radius1: '15', radius2: '3', position: ['0', '0', '0'], direction: ['0', '0', '1'], operation: 'new' }),
    fields: [{ key: 'radius1', type: 'expr', label: 'Major radius' }, { key: 'radius2', type: 'expr', label: 'Minor radius' }, { key: 'position', type: 'vec3', label: 'Centre' }, { key: 'direction', type: 'vec3', label: 'Axis' }, opField],
  },
  cone: {
    title: 'CONE', icon: 'cone', defaults: () => ({ radius1: '10', radius2: '0', height: '20', position: ['0', '0', '0'], direction: ['0', '0', '1'], operation: 'new' }),
    fields: [{ key: 'radius1', type: 'expr', label: 'Base radius' }, { key: 'radius2', type: 'expr', label: 'Top radius' }, { key: 'height', type: 'expr', label: 'Height' }, { key: 'position', type: 'vec3', label: 'Base centre' }, { key: 'direction', type: 'vec3', label: 'Axis' }, opField],
  },
};
