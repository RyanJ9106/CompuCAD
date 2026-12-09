// Drop-down (fd.options = [[value, label], ...] or (app) => options). Empty value deletes the key.
export default {
  control(dlg, fd) {
    const f = dlg.f, app = dlg.app;
    const s = document.createElement('select');
    const opts = typeof fd.options === 'function' ? fd.options(app) : fd.options;
    for (const [v, label] of opts) { const o = document.createElement('option'); o.value = v; o.textContent = label; s.appendChild(o); }
    s.value = f[fd.key] ?? opts[0][0];
    s.onchange = () => { if (s.value === '') delete f[fd.key]; else f[fd.key] = s.value; dlg.change(false); };
    return s;
  },
};
