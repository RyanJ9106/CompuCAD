// Axis: canvas pick (sketch line, body edge, cylindrical face) + drop-down of X / Y / Z and construction axes.
import { edgeItem, faceItem } from '../../selection.js';

function axisLabel(a) {
  if (!a) return 'Select axis';
  if (typeof a === 'string') return `${a} axis` + (['X', 'Y'].includes(a) ? ' (sketch)' : '');
  if (a.entity) return `Sketch line ${a.entity}`;
  if (a.edge) return 'Body edge';
  if (a.face) return 'Cylinder axis';
  if (a.axis) return 'Axis ' + a.axis;
  const w = worldAxisName(a);
  if (w) return `${w} axis (world)`;
  return 'Custom axis';
}

const WORLD = { X: [1, 0, 0], Y: [0, 1, 0], Z: [0, 0, 1] };
// 'X' | 'Y' | 'Z' when the spec is a world axis through the origin ({origin:[0,0,0], dir:<unit axis>})
function worldAxisName(a) {
  if (!a || !Array.isArray(a.dir) || !Array.isArray(a.origin) || a.origin.some((v) => +v !== 0)) return null;
  return Object.keys(WORLD).find((k) => WORLD[k].every((v, i) => +a.dir[i] === v)) || null;
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    const idx = app.project.features.indexOf(f);
    const axes = app.project.features.slice(0, idx < 0 ? undefined : idx).filter((x) => x.type === 'axis');
    const box = dlg.selBox(fd);
    if (!fd.noSketch && !axes.length) return box;
    wrap.className = 'row'; wrap.appendChild(box);
    const s = document.createElement('select'); s.title = 'Standard / construction axes';
    const opts = [['', '…'], ['X', 'X'], ['Y', 'Y'], ['Z', 'Z'], ...axes.map((a) => ['ax:' + a.id, a.name || a.id])];
    for (const [v, l] of opts) { const o = document.createElement('option'); o.value = v; o.textContent = l; s.appendChild(o); }
    s.style.maxWidth = '70px';
    s.onchange = () => { if (!s.value) return; f[fd.key] = s.value.startsWith('ax:') ? { axis: s.value.slice(3) } : s.value; dlg.change(true); };
    wrap.appendChild(s);
    return wrap;
  },
  summary(dlg, fd) { return axisLabel(dlg.f[fd.key]); },
  clear(dlg, fd) { dlg.f[fd.key] = null; },  // never a silent 'Z' (V6): the backend reports "Select an axis"
  pickMode: () => ({ edges: true, sketchLines: true, faces: true, axes: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f, app = dlg.app;
    if (hit.kind === 'axis') {
      // origin axis: plain 'X'/'Y'/'Z' where that means the world axis; next to a sketch 'X'/'Y' are the
      // sketch's own axes, so store the world axis explicitly
      if (hit.id) f[fd.key] = { axis: hit.id };
      else if (hit.name === 'Z' || fd.noSketch) f[fd.key] = hit.name;
      else f[fd.key] = { origin: [0, 0, 0], dir: WORLD[hit.name] };
    } else if (hit.kind === 'sketchline') f[fd.key] = { entity: hit.entity, sketch: hit.sketch };
    else if (hit.kind === 'edge') f[fd.key] = { edge: edgeItem(hit.info, hit.bodyId) };
    else if (hit.kind === 'face' && (hit.info.t === 'cylinder' || hit.info.t === 'cone')) f[fd.key] = { face: faceItem(hit) };
    else { if (hit.kind === 'face') app.toast('Pick an edge, a sketch line or a cylindrical face', 'err'); return false; }
    return true;
  },
  highlights(dlg, fd, out) {
    const f = dlg.f, app = dlg.app;
    if (f[fd.key] && f[fd.key].face) { const h = app.matchFace(f[fd.key].face); if (h) out.push(h); }
    if (f[fd.key] && f[fd.key].edge) { const h = app.matchEdge(f[fd.key].edge); if (h) out.push(h); }
    const v = f[fd.key];
    if (v && v.axis) out.push({ kind: 'axis', id: v.axis });
    else if (typeof v === 'string' && (v === 'Z' || (fd.noSketch && WORLD[v]))) out.push({ kind: 'axis', name: v });
    else if (worldAxisName(v)) out.push({ kind: 'axis', name: worldAxisName(v) });
  },
};
