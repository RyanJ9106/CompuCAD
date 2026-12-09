// Axis v2: drop-down (Sketch H / V, World X / Y / Z, construction axes) plus a canvas pick (sketch line,
// straight or circular body edge, cylindrical / conical face, origin or construction axis). Stores
//   {world: 'X'|'Y'|'Z'}  {sketch_axis: 'u'|'v'}  {axis: id}  {entity, sketch}  {edge: {m, t}}  {face: {p, n}}
// and never invents a default: a cleared axis is null (the backend then reports "Select an axis").
// Legacy values ('X' / 'Y' / 'Z' strings) are shown as they were saved and replaced on the next choice.
// Schema options:
//   noSketch: true   the feature has no sketch (pattern, construction): hide Sketch H / V
import { r6 } from '../util.js';

function hasSketch(dlg, fd) { return !fd.noSketch && !!(dlg.root || dlg).f.sketch; }

export function axisLabel(app, a, sketch) {
  if (a == null || a === '') return 'Select axis';
  if (typeof a === 'string') return ['X', 'Y'].includes(a.toUpperCase()) && sketch ? `Sketch ${a.toUpperCase()} axis` : `${a} axis`;
  if (a.world) return `World ${String(a.world).toUpperCase()}`;
  if (a.sketch_axis) return String(a.sketch_axis).toLowerCase() === 'v' ? 'Sketch V axis' : 'Sketch H axis';
  if (a.entity) return `Sketch line ${a.entity}`;
  if (a.edge) return a.edge.t === 'circle' ? 'Circular edge axis' : 'Body edge';
  if (a.face) return 'Cylinder axis';
  if (a.axis) {
    const f = app && app.project.features.find((x) => x.id === a.axis);
    return 'Axis ' + (f ? f.name || f.id : a.axis);
  }
  return 'Custom axis';
}

// drop-down value <-> axis value
function optValue(a) {
  if (!a || typeof a !== 'object') return '';
  if (a.world) return 'w:' + String(a.world).toUpperCase();
  if (a.sketch_axis) return 's:' + String(a.sketch_axis).toLowerCase();
  if (a.axis) return 'ax:' + a.axis;
  return '';
}
function fromOpt(v) {
  if (v.startsWith('w:')) return { world: v.slice(2) };
  if (v.startsWith('s:')) return { sketch_axis: v.slice(2) };
  if (v.startsWith('ax:')) return { axis: v.slice(3) };
  return null;
}

export function axisFromHit(hit) {
  if (hit.kind === 'axis') return hit.name ? { world: String(hit.name).toUpperCase() } : hit.id ? { axis: hit.id } : null;
  if (hit.kind === 'sketchline') return { entity: hit.entity, sketch: hit.sketch };
  if (hit.kind === 'edge' && hit.info && (hit.info.t === 'line' || hit.info.t === 'circle')) return { edge: { m: hit.info.m.map(r6), t: hit.info.t } };
  if (hit.kind === 'face' && hit.info && (hit.info.t === 'cylinder' || hit.info.t === 'cone')) return { face: { p: hit.info.p.map(r6), n: (hit.info.n || [0, 0, 0]).map(r6), ...(hit.info.tag ? { tag: hit.info.tag } : {}) } };
  return null;
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    const root = dlg.root || dlg;
    const idx = app.project.features.indexOf(root.f);
    const axes = app.project.features.slice(0, idx < 0 ? undefined : idx).filter((x) => x.type === 'axis');
    wrap.className = 'row';
    wrap.appendChild(dlg.selBox(fd));
    const s = document.createElement('select'); s.title = 'Sketch / world / construction axes'; s.style.maxWidth = '84px';
    const opts = [['', '…']];
    if (hasSketch(dlg, fd)) opts.push(['s:u', 'Sketch H'], ['s:v', 'Sketch V']);
    opts.push(['w:X', 'World X'], ['w:Y', 'World Y'], ['w:Z', 'World Z'], ...axes.map((a) => ['ax:' + a.id, a.name || a.id]));
    for (const [v, l] of opts) { const o = document.createElement('option'); o.value = v; o.textContent = l; s.appendChild(o); }
    s.value = opts.some(([v]) => v === optValue(f[fd.key])) ? optValue(f[fd.key]) : '';
    s.onchange = () => { if (!s.value) return; f[fd.key] = fromOpt(s.value); dlg.change(true); };
    wrap.appendChild(s);
    return wrap;
  },
  summary(dlg, fd) { return axisLabel(dlg.app, dlg.f[fd.key], hasSketch(dlg, fd)); },
  clear(dlg, fd) { dlg.f[fd.key] = null; },
  pickMode: () => ({ edges: true, sketchLines: true, faces: true, axes: true }),
  pick(dlg, fd, hit) {
    const a = axisFromHit(hit);
    if (!a) { dlg.app.toast('Pick an axis, a sketch line, a straight or circular edge, or a cylindrical face', 'err'); return false; }
    dlg.f[fd.key] = a;
    return true;
  },
  highlights(dlg, fd, out) {
    const a = dlg.f[fd.key], app = dlg.app;
    if (!a || typeof a !== 'object') return;
    if (a.face) { const h = app.matchFace(a.face); if (h) out.push(h); }
    if (a.edge) { const h = app.matchEdge(a.edge); if (h) out.push(h); }
  },
};
