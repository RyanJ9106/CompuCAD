// Segmented button group (fd.options = [[value, label], ...]).
// Schema option: value(f) -> the value to show as selected when f[key] is unset (e.g. derived from legacy keys).
export default {
  control(dlg, fd, wrap) {
    const f = dlg.f;
    wrap.className = 'seg';
    for (const [v, label] of fd.options) {
      const b = document.createElement('button'); b.textContent = label; if ((f[fd.key] ?? (fd.value ? fd.value(f) : fd.options[0][0])) === v) b.classList.add('on');
      b.onclick = () => { f[fd.key] = v; dlg.change(true); };
      wrap.appendChild(b);
    }
    return wrap;
  },
};
