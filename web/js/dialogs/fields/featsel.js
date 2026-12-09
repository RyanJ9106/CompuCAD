// Feature selection of a Fillet / Chamfer set (Stage 3 / 3C, "select edges, faces, or features"):
// f[key] = [feature ids] (key defaults to 'features'). The backend takes the sharp edges of every face the
// features made, found by the persistent face names on each rebuild (cad/features/fillet_chamfer.py), so the
// selection stays live when the features change size or gain faces.
// Picking: with the box active, click a face to toggle the feature that made it (payload faces[i].tag; a copy
// made by a pattern / mirror / move belongs to that feature), or add an earlier feature from the drop-down
// (features without visible faces too). Only features before the edited one can be selected.
// Highlights: every face that belongs to a selected feature. Schema options: empty (summary when nothing is picked).

// the feature a face name belongs to: creator, or the pattern / mirror / move that copied it (= backend owner())
export function tagOwner(tag) {
  if (!tag) return '';
  const k = tag.lastIndexOf('@');
  if (k >= 0) return tag.slice(k + 1).split(/[:/#@]/)[0];
  return tag.split('/')[0];
}

const NO_FACES = new Set(['sketch', 'plane', 'axis', 'point']);
const keyOf = (fd) => (fd && fd.key) || 'features';
const ids = (dlg, fd) => (Array.isArray(dlg.f[keyOf(fd)]) ? dlg.f[keyOf(fd)] : []);

// earlier features of the edited one (a list-row proxy has the real dialog in dlg.root)
function earlier(dlg) {
  const feats = dlg.app.project.features, me = (dlg.root || dlg).f;
  const i = feats.indexOf(me);
  return feats.slice(0, i < 0 ? feats.length : i);
}

const label = (f) => f.name || f.id;

function toggle(dlg, fd, id) {
  const cur = ids(dlg, fd);
  const next = cur.includes(id) ? cur.filter((x) => x !== id) : [...cur, id];
  if (next.length) dlg.f[keyOf(fd)] = next; else delete dlg.f[keyOf(fd)];
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    wrap.className = 'featsel';
    wrap.style.display = 'flex'; wrap.style.gap = '4px'; wrap.style.minWidth = '0'; wrap.style.flex = '1';
    const box = dlg.selBox(fd); box.style.flex = '1'; box.style.minWidth = '0';
    const sel = document.createElement('select');
    sel.title = 'Add a feature from the timeline'; sel.style.maxWidth = '34px';
    const head = document.createElement('option'); head.value = ''; head.textContent = '+'; sel.appendChild(head);
    const have = ids(dlg, fd);
    for (const f of earlier(dlg)) {
      if (NO_FACES.has(f.type) || f.suppressed) continue;
      const o = document.createElement('option'); o.value = f.id;
      o.textContent = `${have.includes(f.id) ? '✓ ' : ''}${label(f)} (${f.type})`;
      sel.appendChild(o);
    }
    sel.onchange = () => { if (sel.value) { toggle(dlg, fd, sel.value); dlg.change(true); } sel.value = ''; };
    wrap.append(box, sel);
    return wrap;
  },
  summary(dlg, fd) {
    const v = ids(dlg, fd);
    if (!v.length) return (fd && fd.empty) || 'Select features';
    const byId = new Map(dlg.app.project.features.map((f) => [f.id, f]));
    const names = v.map((id) => (byId.has(id) ? label(byId.get(id)) : `${id} (deleted)`));
    return names.length <= 2 ? names.join(', ') : `${names.length} features`;
  },
  clear(dlg, fd) { delete dlg.f[keyOf(fd)]; },
  pickMode: () => ({ faces: true }),
  pick(dlg, fd, hit) {
    if (hit.kind !== 'face' || !hit.info) return false;
    const own = tagOwner(hit.info.tag);
    if (!own || !earlier(dlg).some((f) => f.id === own)) return false;
    toggle(dlg, fd, own);
    return true;
  },
  highlights(dlg, fd, out) {
    const want = new Set(ids(dlg, fd));
    if (!want.size) return;
    for (const b of dlg.app.viewer.bodies.values()) {
      (b.data.faces || []).forEach((f, i) => { if (f.tag && want.has(tagOwner(f.tag))) out.push({ kind: 'face', bodyId: b.id, index: i, info: f }); });
    }
  },
};
