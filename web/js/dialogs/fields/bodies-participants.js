// Participants ("Objects to cut" / "Participant bodies"): Auto or an explicit body list.
//   key absent / null  -> Auto: the backend chooses the bodies. The box shows "Auto (N bodies)" when the
//                         feature's rebuild status carries `participants` (list of body ids or a count).
//   key = [ids]        -> explicit list, toggled by clicking bodies ([] = explicit but nothing picked yet).
// Clicking a body while in Auto switches to an explicit list holding that body; ✕ returns to Auto.
// Default key: 'targets' (the backend's apply_operation input).
import { count as n } from '../util.js';

const keyOf = (fd) => fd.key || 'targets';

function status(dlg) {
  const root = dlg.root || dlg, app = dlg.app;
  const fid = root.f && root.f.id;
  return (app.payload && app.payload.features && app.payload.features.find((s) => s.id === fid)) || null;
}

// body ids the backend reports as participating (Auto mode), or null when unknown
export function autoParticipants(dlg) {
  const st = status(dlg);
  if (!st) return null;
  const v = st.participants != null ? st.participants : st.affected;
  if (Array.isArray(v)) return v;
  if (Number.isFinite(v)) return v;
  return null;
}

export default {
  select: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, k = keyOf(fd);
    wrap.className = 'ptlist';
    const seg = document.createElement('div'); seg.className = 'seg';
    const auto = !Array.isArray(f[k]);
    for (const [v, label] of [['auto', 'Auto'], ['list', 'Select']]) {
      const b = document.createElement('button'); b.textContent = label; b.dataset.v = v;
      if ((v === 'auto') === auto) b.classList.add('on');
      b.onclick = () => {
        if (v === 'auto') delete f[k];
        else if (!Array.isArray(f[k])) f[k] = [];
        dlg.change(true);
        if (v === 'list') dlg.activate(fd.key);
      };
      seg.appendChild(b);
    }
    wrap.append(seg, dlg.selBox(fd));
    return wrap;
  },
  summary(dlg, fd) {
    const f = dlg.f, app = dlg.app, v = f[keyOf(fd)];
    if (Array.isArray(v)) return n(v) ? v.map((b) => app.bodyName(b)).join(', ') : 'Select bodies';
    const p = autoParticipants(dlg);
    if (p == null) return 'Auto';
    const c = Array.isArray(p) ? p.length : p;
    return `Auto (${c} bod${c === 1 ? 'y' : 'ies'})`;
  },
  clear(dlg, fd) { delete dlg.f[keyOf(fd)]; },
  pickMode: () => ({ bodies: true }),
  pick(dlg, fd, hit) {
    const f = dlg.f, k = keyOf(fd);
    if (!hit.bodyId) return false;
    const list = f[k] = Array.isArray(f[k]) ? f[k] : [];
    const i = list.indexOf(hit.bodyId);
    if (i >= 0) list.splice(i, 1); else list.push(hit.bodyId);
    return true;
  },
  highlights(dlg, fd, out) {
    const v = dlg.f[keyOf(fd)];
    const ids = Array.isArray(v) ? v : autoParticipants(dlg);
    if (Array.isArray(ids)) ids.forEach((b) => out.push({ kind: 'body', bodyId: b }));
  },
};
