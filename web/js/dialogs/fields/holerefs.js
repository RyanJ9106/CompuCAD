// Hole reference edges (Hole "Reference"): up to two straight edges of the hole face, each with a
// distance from the first hole centre. f[key] = [{...edge item (selection.js edgeItem), distance: expr}].
// The backend re-finds the edges on rebuild and moves the hole so it keeps those distances (the hole follows
// a resized part). Picking an edge stores the current distance, so the hole does not jump; the distances are
// edited in the rows below the box or by dragging the on-canvas dimension arrows (manipulators/hole.js).
import { exprInput, r4s } from '../util.js';
import { edgeItem } from '../../selection.js';

const MAX = 2;

function firstCentre(dlg) {
  const f = dlg.f;
  const p = f.points3d && f.points3d[0];
  if (!p) return null;
  const v = p.map((x) => dlg.app.evalExpr(x));
  return v.every(Number.isFinite) ? v : null;
}

// in-plane distance from the point p to the line (m, dir)
function lineDistance(p, m, dir) {
  const w = [p[0] - m[0], p[1] - m[1], p[2] - m[2]];
  const t = w[0] * dir[0] + w[1] * dir[1] + w[2] * dir[2];
  return Math.hypot(w[0] - t * dir[0], w[1] - t * dir[1], w[2] - t * dir[2]);
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    wrap.className = 'ptlist';
    wrap.appendChild(dlg.selBox(fd));
    (f[fd.key] || []).forEach((r, i) => {
      const row = document.createElement('div'); row.className = 'row'; row.dataset.role = 'ref';
      const lab = document.createElement('span'); lab.textContent = `Edge ${i + 1}`; lab.style.minWidth = '48px';
      row.appendChild(lab);
      row.appendChild(exprInput(app, r.distance, (x) => { r.distance = x || '0'; dlg.change(false); }, 'distance'));
      const del = document.createElement('button'); del.className = 'btn'; del.textContent = '✕'; del.title = 'Remove reference';
      del.onclick = () => { f[fd.key].splice(i, 1); if (!f[fd.key].length) delete f[fd.key]; dlg.change(true); };
      row.appendChild(del);
      wrap.appendChild(row);
    });
    return wrap;
  },
  summary(dlg, fd) {
    const k = (dlg.f[fd.key] || []).length;
    if (!dlg.f.face) return 'Place the hole first';
    return k ? `${k} reference edge${k > 1 ? 's' : ''}` + (k < MAX ? ' — click another' : '') : 'Click 1–2 straight edges (optional)';
  },
  clear(dlg, fd) { delete dlg.f[fd.key]; },
  pickMode: () => ({ edges: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f, app = dlg.app;
    if (!hit || hit.kind !== 'edge' || !hit.info || hit.info.t !== 'line' || !hit.info.dir) { app.toast('Pick a straight edge', 'err'); return false; }
    const p0 = firstCentre(dlg);
    if (!f.face || !p0) { app.toast('Click the hole position on a face first', 'err'); return false; }
    const n = f.face.normal, d = hit.info.dir;
    if (Math.abs(n[0] * d[0] + n[1] * d[1] + n[2] * d[2]) > 0.01) { app.toast('The reference edge must lie in the hole face plane', 'err'); return false; }
    const list = f[fd.key] || [];
    const it = edgeItem(hit.info, hit.bodyId);
    const dup = list.findIndex((r) => Math.hypot(r.m[0] - it.m[0], r.m[1] - it.m[1], r.m[2] - it.m[2]) < 1e-4);
    if (dup >= 0) { list.splice(dup, 1); if (list.length) f[fd.key] = list; else delete f[fd.key]; return true; }
    if (list.length >= MAX) { app.toast('A hole takes at most two reference edges – remove one first', 'err'); return false; }
    if (list.length === 1) {
      const d0 = list[0].dir || [0, 0, 0];
      if (Math.abs(d0[0] * d[0] + d0[1] * d[1] + d0[2] * d[2]) > 0.996) { app.toast('Pick an edge that is not parallel to the first one', 'err'); return false; }
    }
    it.distance = r4s(lineDistance(p0, hit.info.m, d));
    list.push(it);
    f[fd.key] = list;
    return true;
  },
  highlights(dlg, fd, out) {
    for (const r of dlg.f[fd.key] || []) { const h = dlg.app.matchEdge(r); if (h) out.push(h); }
  },
};
