// Object pick: one face (of any surface type), plane, body or vertex, stored as a tagged reference
//   {kind: 'face', body, p, n, t, q, a, r?}     p = face centroid, n = normal at p (planar) / at the click,
//                                                 t = surface type, q = clicked point, a = area, r = radius
//   {kind: 'plane', name: 'XY'} | {kind: 'plane', id: '<plane feature id>'}
//   {kind: 'body', body: '<body id>'}
//   {kind: 'vertex', p: [x, y, z], body}
// Schema options:
//   accept: ['face', 'plane', 'body', 'vertex']   allowed kinds (default all). With 'body' and another kind a
//                                                  Face / Body filter appears: a click on a body then picks the
//                                                  face under the cursor (or vertex / plane) or the whole body.
import { activeField, r6 } from '../util.js';

const ALL = ['face', 'plane', 'body', 'vertex'];
const accepts = (fd) => new Set(fd.accept || ALL);
// Face / Body filter, remembered per dialog field (UI state, not saved in the feature)
const FILTER = new WeakMap();  // root dialog -> {key: 'any' | 'body'}

function filterOf(dlg, fd) {
  const acc = accepts(fd);
  if (!acc.has('body')) return 'any';
  if (acc.size === 1) return 'body';
  const m = FILTER.get(dlg.root || dlg) || {};
  const v = m[fd.key];
  if (v) return v;
  const cur = dlg.f[fd.key];
  return cur && cur.kind === 'body' ? 'body' : 'any';
}

export function objectLabel(app, o) {
  if (!o || !o.kind) return null;
  const bn = (id) => (id ? app.bodyName(id) : 'body');
  if (o.kind === 'face') return `Face (${o.t || '?'}) of ${bn(o.body)}`;
  if (o.kind === 'plane') return o.name ? `${o.name} plane` : `Plane ${o.id}`;
  if (o.kind === 'body') return bn(o.body);
  if (o.kind === 'vertex') return `Vertex (${o.p.map((v) => +(+v).toFixed(2)).join(', ')})`;
  return 'Object';
}

export function objectFromHit(fd, hit, filter = 'any') {
  const acc = accepts(fd);
  if (filter === 'body') return hit.bodyId && acc.has('body') ? { kind: 'body', body: hit.bodyId } : null;
  if (hit.kind === 'plane' && acc.has('plane')) return hit.name ? { kind: 'plane', name: hit.name } : { kind: 'plane', id: hit.id };
  if (hit.kind === 'point' && hit.src === 'vertex' && acc.has('vertex')) return { kind: 'vertex', p: hit.p.map(r6), body: hit.bodyId };
  if (hit.kind === 'face' && hit.info) {
    if (acc.has('face')) {
      const inf = hit.info;
      const n = inf.n || (hit.nrm ? [hit.nrm.x, hit.nrm.y, hit.nrm.z] : null);
      const o = { kind: 'face', body: hit.bodyId, p: inf.p.map(r6), t: inf.t, a: +(+inf.a).toPrecision(8) };
      if (n) o.n = n.map(r6);
      if (hit.point) o.q = [hit.point.x, hit.point.y, hit.point.z].map(r6);
      if (inf.r) o.r = r6(inf.r);
      if (inf.tag) o.tag = inf.tag;   // Stage 3 face name
      return o;
    }
    if (acc.has('body')) return { kind: 'body', body: hit.bodyId };
  }
  return null;
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    const acc = accepts(fd);
    const box = dlg.selBox(fd);
    if (!acc.has('body') || acc.size === 1) return box;
    wrap.className = 'row';
    wrap.appendChild(box);
    const s = document.createElement('select'); s.title = 'Selection filter'; s.style.maxWidth = '64px';
    const others = [...acc].filter((k) => k !== 'body').join(' / ');
    for (const [v, l, t] of [['any', 'Any', 'Pick ' + others], ['body', 'Body', 'Pick a whole body']]) {
      const o = document.createElement('option'); o.value = v; o.textContent = l; o.title = t; s.appendChild(o);
    }
    s.value = filterOf(dlg, fd);
    s.onchange = () => {
      const root = dlg.root || dlg;
      const m = FILTER.get(root) || {}; m[fd.key] = s.value; FILTER.set(root, m);
      dlg.activate(fd.key);
    };
    wrap.appendChild(s);
    return wrap;
  },
  summary(dlg, fd) { return objectLabel(dlg.app, dlg.f[fd.key]) || 'Select ' + [...accepts(fd)].join(' / '); },
  clear(dlg, fd) { delete dlg.f[fd.key]; },
  pickMode(dlg, fd) {
    fd = fd || activeField(dlg);
    const acc = accepts(fd);
    if (filterOf(dlg, fd) === 'body') return { bodies: true };
    return { faces: acc.has('face') || acc.has('body'), planes: acc.has('plane'), points: acc.has('vertex') ? { vertex: true } : undefined };
  },
  pick(dlg, fd, hit) {
    const o = objectFromHit(fd, hit, filterOf(dlg, fd));
    if (!o) { dlg.app.toast('Pick ' + [...accepts(fd)].join(', '), 'err'); return false; }
    dlg.f[fd.key] = o;
    return true;
  },
  highlights(dlg, fd, out) {
    const o = dlg.f[fd.key], app = dlg.app;
    if (!o || !o.kind) return;
    if (o.kind === 'face') { const h = app.matchFace({ p: o.p, n: o.n }); if (h) out.push(h); }
    else if (o.kind === 'plane') out.push(o.name ? { kind: 'plane', name: o.name } : { kind: 'plane', id: o.id });
    else if (o.kind === 'body') out.push({ kind: 'body', bodyId: o.body });
    else if (o.kind === 'vertex') out.push({ kind: 'point', p: o.p });
  },
};
