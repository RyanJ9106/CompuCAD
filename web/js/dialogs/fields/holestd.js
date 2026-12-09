// Standard hole size (ISO metric, table from GET /api/threads via ../iso.js) + fit, or Custom (then the
// diameter field is used). f.standard = {size, fit} | absent. Shows the resolved drill diameter (plus
// f.diameterOffset, the FDM allowance) next to the selectors.
import { isoTable } from '../iso.js';

const FIT_KEY = { clearance: 'medium_c', close: 'fine_c', loose: 'coarse_c', tap: 'tap', insert: 'insert' };

export function standardDiameter(std, tbl = isoTable()) {
  if (!std) return null;
  const r = tbl.bySize[std.size];
  if (!r) return null;
  const v = r[FIT_KEY[std.fit || 'clearance']];
  return Number.isFinite(v) ? v : null;
}

export default {
  control(dlg, fd, wrap) {
    const f = dlg.f, app = dlg.app;
    const tbl = isoTable(() => dlg.renderFields && dlg.renderFields());
    wrap.className = 'row';
    const s = document.createElement('select'); s.dataset.role = 'size';
    const o0 = document.createElement('option'); o0.value = ''; o0.textContent = 'Custom'; s.appendChild(o0);
    for (const r of tbl.sizes) { const o = document.createElement('option'); o.value = o.textContent = r.size; s.appendChild(o); }
    if (f.standard && !tbl.bySize[f.standard.size]) { const o = document.createElement('option'); o.value = o.textContent = f.standard.size; s.appendChild(o); }
    const fit = document.createElement('select'); fit.dataset.role = 'fit';
    for (const [k, l] of tbl.fits) { const o = document.createElement('option'); o.value = k; o.textContent = l; fit.appendChild(o); }
    s.value = f.standard ? f.standard.size : ''; fit.value = f.standard ? (f.standard.fit || 'clearance') : 'clearance';
    fit.disabled = !f.standard;
    s.onchange = () => {
      if (s.value) f.standard = { size: s.value, fit: fit.value };
      else { const d = standardDiameter(f.standard, tbl); delete f.standard; f.diameter = f.diameter || (d ? String(d) : '5'); }
      dlg.change(true);
    };
    fit.onchange = () => { if (f.standard) f.standard.fit = fit.value; dlg.change(true); };
    wrap.append(s, fit);
    const d = standardDiameter(f.standard, tbl);
    if (f.standard) {
      const val = document.createElement('span'); val.className = 'expr-val'; val.dataset.role = 'resolved';
      const off = f.diameterOffset ? app.evalExpr(f.diameterOffset) : 0;
      val.textContent = d == null ? 'n/a' : `⌀${+(d + (Number.isFinite(off) ? off : 0)).toFixed(3)}`;
      wrap.appendChild(val);
    }
    return wrap;
  },
};
