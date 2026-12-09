// ISO metric thread size + designation (pitch), from the /api/threads table (../iso.js).
//   f[key] = 'M8' (coarse pitch) | 'M8x1' (fine pitch) | absent = Auto (the backend detects the size from the
//   picked face: external = major Ø, internal = tap drill / minor Ø).
// Schema options: auto: label of the Auto entry (omit = no Auto entry).
import { isoTable, parseDesignation } from '../iso.js';

export default {
  control(dlg, fd, wrap) {
    const f = dlg.f;
    const tbl = isoTable(() => dlg.renderFields && dlg.renderFields());
    wrap.className = 'row';
    const cur = parseDesignation(f[fd.key]);
    const s = document.createElement('select');
    s.dataset.role = 'size';
    if (fd.auto) { const o = document.createElement('option'); o.value = ''; o.textContent = fd.auto; s.appendChild(o); }
    for (const r of tbl.sizes) { const o = document.createElement('option'); o.value = o.textContent = r.size; s.appendChild(o); }
    if (cur && !tbl.bySize[cur.size]) { const o = document.createElement('option'); o.value = o.textContent = cur.size; s.appendChild(o); }
    s.value = cur ? cur.size : (fd.auto ? '' : tbl.sizes[0].size);
    const p = document.createElement('select');
    p.dataset.role = 'pitch';
    const row = cur && tbl.bySize[cur.size];
    if (row) {
      for (const [v, lab] of [[row.P, `${row.size}×${row.P} (coarse)`], ...row.fine.map((x) => [x, `${row.size}×${x} fine`])]) {
        const o = document.createElement('option'); o.value = String(v); o.textContent = lab; p.appendChild(o);
      }
      p.value = String(cur.pitch != null ? cur.pitch : row.P);
    } else {
      const o = document.createElement('option'); o.value = ''; o.textContent = '—'; p.appendChild(o);
    }
    p.disabled = !row;
    s.onchange = () => { if (s.value) f[fd.key] = s.value; else delete f[fd.key]; delete f.pitch; dlg.change(true); };
    p.onchange = () => {
      const r = tbl.bySize[s.value];
      if (!r) return;
      f[fd.key] = +p.value === r.P ? r.size : `${r.size}x${p.value}`;
      delete f.pitch;
      dlg.change(false);
    };
    wrap.append(s, p);
    return wrap;
  },
};
