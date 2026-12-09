// Checkbox. Schema option def: the state shown when f[key] is unset (the backend default), e.g. def: true.
export default {
  control(dlg, fd, wrap) {
    const f = dlg.f;
    const cb = document.createElement('input'); cb.type = 'checkbox'; cb.checked = !!(f[fd.key] ?? fd.def);
    cb.onchange = () => { f[fd.key] = cb.checked; dlg.change(true); };
    wrap.appendChild(cb); return wrap;
  },
};
