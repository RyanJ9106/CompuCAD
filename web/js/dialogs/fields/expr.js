// Numeric / parameter expression input.
import { exprInput } from '../util.js';

export default {
  control(dlg, fd) {
    const f = dlg.f, app = dlg.app;
    const inp = exprInput(app, f[fd.key] ?? fd.def ?? '', (v) => { if (v === '' && fd.placeholder) delete f[fd.key]; else f[fd.key] = v; dlg.change(false); }, fd.placeholder);
    return inp;
  },
};
