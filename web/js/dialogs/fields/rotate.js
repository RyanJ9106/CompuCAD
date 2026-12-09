// Rotation: axis drop-down (X / Y / Z) + angle expression ({axis, angle}).
import { exprInput } from '../util.js';

export default {
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    wrap.className = 'row';
    const r = f[fd.key] || { axis: 'Z', angle: '0' }; f[fd.key] = r;
    const s = document.createElement('select');
    for (const a of ['X', 'Y', 'Z']) { const o = document.createElement('option'); o.value = o.textContent = a; s.appendChild(o); }
    s.value = typeof r.axis === 'string' ? r.axis : 'Z'; s.onchange = () => { r.axis = s.value; dlg.change(false); };
    wrap.appendChild(s);
    wrap.appendChild(exprInput(app, r.angle, (x) => { r.angle = x || '0'; dlg.change(false); }));
    return wrap;
  },
};
