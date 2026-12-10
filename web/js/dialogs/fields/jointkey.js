// A joint's motion (Stage 5B motion links): two drop-downs, the joint and which of its free motions; stores
// f[fd.key] = {joint: id, key: 'rot' | 'slide' | ...}. fd.exclude = key of the other end (its own motion is not offered).
import { DOF_LABEL, jointDof } from '../../joints.js';

export default {
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    const v = f[fd.key] = f[fd.key] || { joint: null, key: null };
    wrap.style.display = 'flex'; wrap.style.gap = '6px'; wrap.style.flex = '1'; wrap.style.minWidth = '0';
    const joints = (app.project.joints || []).filter((j) => jointDof(j).length);
    const sj = document.createElement('select'), sk = document.createElement('select');
    sj.style.flex = '1'; sk.style.flex = '1';
    sj.dataset.k = fd.key + '.joint'; sk.dataset.k = fd.key + '.key';
    const blank = document.createElement('option'); blank.value = ''; blank.textContent = 'Select a joint'; sj.appendChild(blank);
    for (const j of joints) { const o = document.createElement('option'); o.value = j.id; o.textContent = j.name || j.id; sj.appendChild(o); }
    sj.value = v.joint || '';
    const fill = () => {
      sk.innerHTML = '';
      const j = joints.find((x) => x.id === sj.value);
      for (const [k, kind] of j ? jointDof(j) : []) { const o = document.createElement('option'); o.value = k; o.textContent = `${DOF_LABEL[k] || k} (${kind === 'rot' ? '°' : 'mm'})`; sk.appendChild(o); }
      if (v.key && [...sk.options].some((o) => o.value === v.key)) sk.value = v.key; else { v.key = sk.options.length ? sk.options[0].value : null; if (v.key) sk.value = v.key; }
    };
    fill();
    sj.onchange = () => { v.joint = sj.value || null; v.key = null; fill(); dlg.change(false); };
    sk.onchange = () => { v.key = sk.value || null; dlg.change(false); };
    wrap.append(sj, sk);
    return wrap;
  },
};
