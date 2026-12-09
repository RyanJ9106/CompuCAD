// Multi-line code editor (script feature).
export default {
  full: true,
  control(dlg, fd) {
    const f = dlg.f;
    const ta = document.createElement('textarea'); ta.className = 'code'; ta.value = f[fd.key] || ''; ta.spellcheck = false;
    ta.onkeydown = (e) => { e.stopPropagation(); if (e.key === 'Tab') { e.preventDefault(); const s = ta.selectionStart; ta.value = ta.value.slice(0, s) + '    ' + ta.value.slice(ta.selectionEnd); ta.selectionStart = ta.selectionEnd = s + 4; } };
    let t; ta.oninput = () => { clearTimeout(t); t = setTimeout(() => { f[fd.key] = ta.value; dlg.change(false); }, 700); };
    return ta;
  },
};
