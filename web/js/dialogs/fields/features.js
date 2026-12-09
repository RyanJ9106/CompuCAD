// Pattern / mirror "Features" (Object Type = Features): f[key] = [feature ids], picked three ways
//   - canvas: click a face -> the feature that generated it (Stage 3 face names, `featureOfTag`; a face copied by
//     a pattern / mirror instance belongs to that pattern), click again to remove it;
//   - timeline: click a feature icon while the dialog is open (FeatureDialog.timelinePick -> timelinePick here);
//   - the checklist below the selection box.
// Every earlier feature that adds, removes or changes solid material can be patterned: tool features (extrude,
// hole, ...), patterns / mirrors (their instances) and in-place features such as fillet / chamfer / shell (the
// backend patterns their recorded before/after delta, cad/features/pmm_delta.py).
const NOT_PATTERNABLE = new Set(['sketch', 'plane', 'axis', 'point', 'move', 'align', 'scale', 'remove', 'combine',
  'split_body', 'split_face']);
const PATTERN_TYPES = new Set(['pattern_rect', 'pattern_circ', 'pattern_path', 'mirror']);

// the feature that generated a face named `tag` (same rule as pmm_delta.feature_of_tag); null when unknown
export function featureOfTag(tag, feats) {
  if (!tag) return null;
  let flat = '', depth = 0;   // neighbour families inside (...) name other features: leave them out
  for (const ch of tag) {
    if (ch === '(') depth++;
    else if (ch === ')') depth = Math.max(0, depth - 1);
    else if (!depth) flat += ch;
  }
  const byId = new Map(feats.map((g) => [g.id, g]));
  let best = null;
  for (const piece of flat.replace(/\//g, '@').split('@').slice(1)) {
    if (!piece.includes(':')) continue;
    const g = byId.get(piece.split(':')[0]);
    if (g && PATTERN_TYPES.has(g.type)) best = g.id;
  }
  if (best) return best;
  const root = tag.split('/')[0].split('@')[0];
  return byId.has(root) ? root : null;
}

// earlier, not suppressed features that the dialog's feature can pattern
export function candidates(dlg) {
  const all = dlg.app.project.features, idx = all.indexOf(dlg.f);
  return all.slice(0, idx < 0 ? undefined : idx).filter((x) => !NOT_PATTERNABLE.has(x.type) && !x.suppressed && x.id !== dlg.f.id);
}

const keyOf = (fd) => (fd && fd.key) || 'features';

function toggle(dlg, fd, id) {
  const f = dlg.f, key = keyOf(fd);
  const list = f[key] = Array.isArray(f[key]) ? f[key] : [];
  const k = list.indexOf(id);
  if (k >= 0) list.splice(k, 1); else list.push(id);
  if (list.length) delete f.bodies;
  return true;
}

// a feature picked in the canvas or the timeline: patternable and before this feature?
function accept(dlg, fd, g) {
  const app = dlg.app;
  if (!g) return false;
  if (!candidates(dlg).includes(g)) {
    const all = app.project.features, me = all.indexOf(dlg.f);
    const why = g === dlg.f ? 'cannot be patterned by itself'
      : me >= 0 && all.indexOf(g) > me ? 'comes after this feature in the timeline'
        : g.suppressed ? 'is suppressed' : 'cannot be patterned – use Bodies instead';
    app.toast(`${g.name || g.id} ${why}`, 'err');
    return false;
  }
  return toggle(dlg, fd, g.id);
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, key = keyOf(fd);
    f[key] = f[key] || [];
    wrap.className = 'features-field';
    Object.assign(wrap.style, { display: 'flex', flexDirection: 'column', gap: '4px', minWidth: '0', flex: '1' });
    const box = dlg.selBox(fd);
    box.title = 'Click a face in the canvas (selects the feature that made it) or a feature in the timeline';
    wrap.appendChild(box);
    const list = document.createElement('div');
    list.className = 'checklist';
    const cands = candidates(dlg);
    if (!cands.length) list.innerHTML = '<span class="muted">No patternable features yet</span>';
    for (const c of cands) {
      const l = document.createElement('label');
      const cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = f[key].includes(c.id);
      cb.onchange = () => { toggle(dlg, fd, c.id); dlg.change(true); };
      l.append(cb, document.createTextNode(' ' + (c.name || c.id) + ` (${c.type})`));
      list.appendChild(l);
    }
    wrap.appendChild(list);
    return wrap;
  },
  summary(dlg, fd) {
    const ids = dlg.f[keyOf(fd)] || [];
    if (!ids.length) return 'Select features (face or timeline)';
    const all = dlg.app.project.features;
    return ids.map((id) => { const g = all.find((x) => x.id === id); return g ? g.name || g.id : id; }).join(', ');
  },
  clear(dlg, fd) { dlg.f[keyOf(fd)] = []; },
  pickMode: () => ({ faces: true }),
  pick(dlg, fd, hit) {
    if (hit.kind !== 'face') return false;
    const all = dlg.app.project.features;
    const fid = featureOfTag(hit.info && hit.info.tag, all);
    if (!fid) { dlg.app.toast('This face has no feature history – pick the feature in the timeline instead', 'err'); return false; }
    return accept(dlg, fd, all.find((x) => x.id === fid));
  },
  timelinePick(dlg, fd, g) { return accept(dlg, fd, g); },
  // every face the selected features generated
  highlights(dlg, fd, out) {
    const ids = new Set(dlg.f[keyOf(fd)] || []);
    if (!ids.size) return;
    const all = dlg.app.project.features;
    for (const b of dlg.app.viewer.bodies.values()) {
      (b.data.faces || []).forEach((info, i) => {
        if (ids.has(featureOfTag(info.tag, all))) out.push({ kind: 'face', bodyId: b.id, index: i, info });
      });
    }
  },
};
