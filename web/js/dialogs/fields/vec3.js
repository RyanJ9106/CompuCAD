// Three expression inputs (X / Y / Z).
import { exprInput } from '../util.js';

export default {
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    wrap.className = 'row';
    const v = f[fd.key] || ['0', '0', '0'];
    f[fd.key] = v;
    for (let i = 0; i < 3; i++) wrap.appendChild(exprInput(app, v[i], (x) => { v[i] = x || '0'; dlg.change(false); }));
    return wrap;
  },
};
