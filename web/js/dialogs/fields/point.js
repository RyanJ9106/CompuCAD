// Point pick: a body vertex, a circle / arc centre, a sketch point or the origin fills a vec3
// (f[key] = [x, y, z] expression strings, editable in the X / Y / Z boxes below the selection box).
// Schema options:
//   accept: ['vertex', 'center', 'sketch', 'origin']   which snap sources may be picked (default all)
// Clicking a straight body edge snaps to its nearer end, clicking a circular edge to its centre.
import { activeField, exprInput, r4s } from '../util.js';
import { POINT_LABELS } from '../snap.js';

const ALL = ['vertex', 'center', 'sketch', 'origin'];
const accepts = (fd) => new Set(fd.accept || ALL);

// where the current value was picked from (UI label only, not saved): value array -> source
const SRC = new WeakMap();

export function pointHitToVec(fd, hit) {
  const acc = accepts(fd);
  if (hit.kind === 'point') return acc.has(hit.src) ? { p: hit.p, src: hit.src } : null;
  if (hit.kind === 'edge' && hit.info) {
    if (hit.info.t === 'circle' && hit.info.c && acc.has('center')) return { p: hit.info.c, src: 'center' };
    if (acc.has('vertex') && hit.info.a && hit.info.b && hit.point) {
      const q = hit.point, a = hit.info.a, b = hit.info.b;
      const da = Math.hypot(a[0] - q.x, a[1] - q.y, a[2] - q.z), db = Math.hypot(b[0] - q.x, b[1] - q.y, b[2] - q.z);
      return { p: da <= db ? a : b, src: 'vertex' };
    }
  }
  return null;
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    wrap.className = 'ptlist';
    wrap.appendChild(dlg.selBox(fd));
    const r = document.createElement('div'); r.className = 'row';
    const v = f[fd.key];
    for (let k = 0; k < 3; k++) {
      const inp = exprInput(app, v ? v[k] : '', (x) => {
        const cur = Array.isArray(f[fd.key]) ? f[fd.key] : ['0', '0', '0'];
        cur[k] = x || '0'; f[fd.key] = cur;
        SRC.delete(cur);
        dlg.change(false);
      }, ['X', 'Y', 'Z'][k]);
      r.appendChild(inp);
    }
    wrap.appendChild(r);
    return wrap;
  },
  summary(dlg, fd) {
    const v = dlg.f[fd.key];
    if (!Array.isArray(v)) return 'Select a point';
    const src = SRC.get(v);
    return src ? POINT_LABELS[src] || 'Point' : 'Point (typed)';
  },
  clear(dlg, fd) { delete dlg.f[fd.key]; },
  pickMode(dlg, fd) {
    const acc = accepts(fd || activeField(dlg));
    const points = {};
    for (const s of ALL) if (acc.has(s)) points[s] = true;
    return { points, edges: acc.has('vertex') || acc.has('center') };
  },
  pick(dlg, fd, hit) {
    const r = pointHitToVec(fd, hit);
    if (!r) { dlg.app.toast('Pick a vertex, a circle centre, a sketch point or the origin', 'err'); return false; }
    const v = dlg.f[fd.key] = r.p.map(r4s);
    SRC.set(v, r.src);
    return true;
  },
  highlights(dlg, fd, out) {
    const v = dlg.f[fd.key];
    if (!Array.isArray(v)) return;
    const p = v.map((x) => dlg.app.evalExpr(x));
    if (p.every(Number.isFinite)) out.push({ kind: 'point', p });
  },
};
