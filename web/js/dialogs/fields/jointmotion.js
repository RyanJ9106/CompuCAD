// Joint values (Stage 5A): one expression box per free DOF of the joint type (f.value[key], degrees / mm) and a
// play button that runs through the motion once (App.playJoint; client side, no rebuild).
import { exprInput } from '../util.js';
import { DOF_LABEL, jointDof } from '../../joints.js';

export default {
  full: true,
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    wrap.className = 'jmotion';
    const dof = jointDof(f);
    f.value = f.value || {};
    if (!dof.length) { const s = document.createElement('div'); s.className = 'muted'; s.textContent = 'Rigid: no motion'; wrap.appendChild(s); return wrap; }
    for (const [key, kind] of dof) {
      const row = document.createElement('div'); row.className = 'row'; row.dataset.jv = key;
      const lab = document.createElement('span'); lab.className = 'muted'; lab.style.minWidth = '64px';
      lab.textContent = `${DOF_LABEL[key] || key}${kind === 'rot' ? ' (°)' : ' (mm)'}`;
      row.append(lab, exprInput(app, f.value[key] ?? '0', (v) => { f.value[key] = v || '0'; dlg.change(false); }));
      wrap.appendChild(row);
    }
    const play = document.createElement('button'); play.className = 'btn'; play.dataset.a = 'play';
    play.textContent = app._jointPlay ? 'Stop' : 'Play motion';
    play.onclick = () => { app.playJoint(f, () => { play.textContent = 'Play motion'; }); play.textContent = app._jointPlay ? 'Stop' : 'Play motion'; };
    wrap.appendChild(play);
    return wrap;
  },
};
