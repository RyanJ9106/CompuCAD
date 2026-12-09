// Drop-down of the sketches before this feature (sets f.sketch).
export default {
  control(dlg) {
    const f = dlg.f, app = dlg.app;
    const s = document.createElement('select');
    for (const sk of app.sketchesBefore()) { const o = document.createElement('option'); o.value = sk.id; o.textContent = sk.name || sk.id; s.appendChild(o); }
    s.value = f.sketch || '';
    s.onchange = () => { f.sketch = s.value; dlg.change(false); };
    return s;
  },
};
