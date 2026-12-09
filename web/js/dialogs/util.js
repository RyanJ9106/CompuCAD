// Small helpers shared by dialog field modules.
export const r6 = (v) => +(+v).toFixed(6);
export const r4s = (v) => String(+(+v).toFixed(4));
export const count = (x) => (x ? x.length : 0);
// FeatureDialog.activate() calls pickMode(dlg) without the field: field types whose pick mode depends on
// schema options look their definition up here (nested callers such as the list field pass fd themselves).
export const activeField = (dlg) => (dlg.def.fields.find((x) => x.key === dlg.activeField) || {});

export function exprInput(app, value, onChange, placeholder) {
  const wrap = document.createElement('div');
  wrap.style.display = 'flex'; wrap.style.alignItems = 'center'; wrap.style.minWidth = '0'; wrap.style.flex = '1';
  const inp = document.createElement('input'); inp.type = 'text'; inp.className = 'expr'; inp.value = value ?? ''; inp.style.flex = '1'; inp.style.minWidth = '0';
  if (placeholder) inp.placeholder = placeholder;
  const val = document.createElement('span'); val.className = 'expr-val';
  const check = () => {
    const s = inp.value.trim();
    if (!s) { inp.classList.remove('bad'); val.textContent = ''; return true; }
    const v = app.evalExpr(s);
    const ok = Number.isFinite(v);
    inp.classList.toggle('bad', !ok);
    val.textContent = ok && isNaN(Number(s)) ? '= ' + (+v.toFixed(4)) : '';
    return ok;
  };
  check();
  let t;
  inp.oninput = () => { if (check()) { clearTimeout(t); t = setTimeout(() => onChange(inp.value.trim()), 250); } };
  inp.onkeydown = (e) => {
    e.stopPropagation();
    if (e.key === 'ArrowUp' || e.key === 'ArrowDown') {
      const v = Number(inp.value);
      if (!isNaN(v)) { e.preventDefault(); const step = e.shiftKey ? 10 : e.altKey ? 0.1 : 1; inp.value = String(+(v + (e.key === 'ArrowUp' ? step : -step)).toFixed(4)); check(); onChange(inp.value); }
    }
    if (e.key === 'Enter') { clearTimeout(t); if (check()) onChange(inp.value.trim()); }
  };
  wrap.append(inp, val);
  return wrap;
}
