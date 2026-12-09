// Click points on the model to fill p1 / p2 (/ p3) in turn (axis: 2 points, plane: 3 points).
import { r4s } from '../util.js';

export default {
  select: true,
  summary(dlg) { return `Click on model: point ${((dlg.f._pk || 0) % (dlg.type === 'axis' ? 2 : 3)) + 1}`; },
  clear(dlg) { dlg.f._pk = 0; },
  pickMode: () => ({ faces: true, edges: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f;
    const q = hit.point; if (!q) return false;
    const keys = dlg.type === 'axis' ? ['p1', 'p2'] : ['p1', 'p2', 'p3'];
    const i = (f._pk || 0) % keys.length;
    let pt = [q.x, q.y, q.z];
    if (hit.kind === 'edge' && hit.info.c && hit.info.t === 'circle') pt = hit.info.c;  // snap to circle centre
    f[keys[i]] = pt.map(r4s); f._pk = i + 1;
    return true;
  },
};
