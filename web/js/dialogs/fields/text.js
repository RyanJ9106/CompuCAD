// Plain text input.
export default {
  control(dlg, fd) {
    const f = dlg.f;
    const inp = document.createElement('input'); inp.type = 'text'; inp.value = f[fd.key] ?? '';
    inp.onchange = () => { f[fd.key] = inp.value; dlg.change(false); };
    return inp;
  },
};
