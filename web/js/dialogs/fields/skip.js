// Suppressed pattern instances (f.skip = [index, ...]; rectangular [i, j], circular / path k; see
// cad/features/pattern_mirror_move.py). Instances are suppressed by clicking their dots in the canvas
// (manipulators/pattern.js); this row shows how many are suppressed and restores them all.
export default {
  control(dlg, fd, wrap) {
    const f = dlg.f;
    wrap.className = 'row';
    const n = Array.isArray(f[fd.key]) ? f[fd.key].length : 0;
    const t = document.createElement('span');
    t.className = 'skip-summary';
    t.style.flex = '1'; t.style.opacity = '0.85';
    t.textContent = n ? `${n} suppressed` : 'None (click an instance dot)';
    wrap.appendChild(t);
    if (n) {
      const b = document.createElement('button');
      b.textContent = 'Restore all'; b.className = 'skip-restore';
      b.onclick = () => { delete f[fd.key]; dlg.change(true); };
      wrap.appendChild(b);
    }
    return wrap;
  },
};
