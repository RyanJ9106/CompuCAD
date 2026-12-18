// Joint limits (Stage 5B): per free DOF a "limit" checkbox and min / max / rest expressions (f.limits[key] =
// {min, max, rest}). The backend clamps the value to [min, max] with a warning; dragging, driving and play stop at the
// limits; rest = the value the Drive Joints "rest" button returns to.
import { exprInput } from '../util.js';
import { DOF_LABEL, jointDof } from '../../joints.js';

export default {
  full: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    wrap.className = 'jmotion';
    const dof = jointDof(f);
    if (!dof.length) { const s = document.createElement('div'); s.className = 'muted'; s.textContent = 'Rigid: no motion to limit'; wrap.appendChild(s); return wrap; }
    const build = () => {
      wrap.innerHTML = '';
      f.limits = f.limits || {};
      for (const [key, kind] of dof) {
        const L = f.limits[key];
        const head = document.createElement('label'); head.className = 'row'; head.style.gap = '6px';
        const cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = !!L; cb.dataset.lim = key;
        const lab = document.createElement('span'); lab.textContent = `Limit ${DOF_LABEL[key] || key} ${kind === 'rot' ? '(°)' : '(mm)'}`;
        head.append(cb, lab);
        wrap.appendChild(head);
        cb.onchange = () => {
          if (cb.checked) f.limits[key] = kind === 'rot' ? { min: '0', max: '90', rest: '0' } : { min: '0', max: '10', rest: '0' };
          else delete f.limits[key];
          if (!Object.keys(f.limits).length) delete f.limits;
          build(); dlg.change(false);
        };
        if (L) {
          for (const [n, label] of [['min', 'Min'], ['max', 'Max'], ['rest', 'Rest']]) {
            const row = document.createElement('div'); row.className = 'row'; row.dataset.limrow = `${key}.${n}`;
            const l2 = document.createElement('span'); l2.className = 'muted'; l2.style.minWidth = '64px'; l2.textContent = label;
            row.append(l2, exprInput(app, L[n] ?? '', (v) => { if (v === '') delete L[n]; else L[n] = v; dlg.change(false); }));
            wrap.appendChild(row);
          }
          const rb = document.createElement('button'); rb.className = 'btn'; rb.dataset.rest = key; rb.textContent = 'Set value to rest';
          rb.title = 'Put this motion at its rest value';
          rb.onclick = () => { f.value = f.value || {}; f.value[key] = L.rest !== undefined && L.rest !== '' ? String(L.rest) : '0'; dlg.change(true); };
          wrap.appendChild(rb);
        }
      }
    };
    build();
    return wrap;
  },
};
