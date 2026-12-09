// List of rows (f[key] = [row, ...]) with ▲ ▼ ✕ per row, one active row and per-row sub-fields.
// Covers loft sections, fillet blend sets, variable-radius points, hole points, per-face thickness, ...
//
// Schema options:
//   fields: [fd, ...]          sub-fields; keys are relative to the row object (any field type, `show(row)` works,
//                              selection sub-fields pick into the active row)
//   newRow(dlg, rows) -> row   template for a new row (default {})
//   addOnPick: true            while no row is active ("add mode", the + button) every canvas pick creates a row
//                              and applies the pick to its first selection sub-field (hole points, loft sections)
//   toggleRow(row, hit) -> bool   with addOnPick: a pick that matches an existing row removes that row instead
//   rowLabel(row, i, dlg)      header text of a row (default: summary of its first selection sub-field)
//   min / max                  row count limits (✕ hidden at min, + hidden at max)
//   addLabel                   text of the + button (default "Add")
//   reorder: false             hide ▲ ▼
//
// Only the active row shows its sub-fields; the active selection sub-field gets the canvas picks. The list
// is one top-level selection field for FeatureDialog: activate / pickMode / pick / highlights are delegated
// to the active row's sub-field through a row-scoped dialog proxy (proxy.f = the row).
import { FIELDS } from './index.js';
import { activeField } from '../util.js';

const STATE = new WeakMap();  // root dialog -> {listKey: {row, sub}}

const rootOf = (dlg) => dlg.root || dlg;
const rowsOf = (dlg, fd) => (Array.isArray(dlg.f[fd.key]) ? dlg.f[fd.key] : (dlg.f[fd.key] = []));
const isSel = (sfd) => !!(FIELDS[sfd.type] && FIELDS[sfd.type].select);
const firstSel = (fd) => (fd.fields || []).find(isSel) || null;

export function listState(dlg, fd) {
  const root = rootOf(dlg);
  const m = STATE.get(root) || {};
  STATE.set(root, m);
  const rows = rowsOf(dlg, fd);
  if (!m[fd.key]) m[fd.key] = { row: fd.addOnPick || !rows.length ? -1 : 0, sub: null };
  const s = m[fd.key];
  if (s.row >= rows.length) s.row = fd.addOnPick ? -1 : rows.length - 1;
  return s;
}

// active row index of list `key` (-1 = none / add mode), for schema hooks such as numbered markers
export function activeRow(dlg, key) {
  const fd = dlg.def.fields.find((x) => x.key === key);
  return fd ? listState(dlg, fd).row : -1;
}

function newRow(dlg, fd) {
  const rows = rowsOf(dlg, fd);
  const r = fd.newRow ? fd.newRow(dlg, rows) : {};
  return JSON.parse(JSON.stringify(r || {}));
}

// dialog proxy whose f is row i; re-rendering / activation go to the real dialog
export function rowDlg(dlg, fd, i) {
  const p = Object.create(dlg);
  p.root = rootOf(dlg);
  p.parentDlg = dlg;
  p.f = rowsOf(dlg, fd)[i];
  p.rowIndex = i;
  p.change = (r) => dlg.change(r);
  p.renderFields = () => dlg.renderFields();
  p.setError = (m) => dlg.setError(m);
  p.activate = (subKey) => setActive(dlg, fd, i, subKey);
  return p;
}

function setActive(dlg, fd, i, subKey) {
  const s = listState(dlg, fd);
  s.row = i;
  s.sub = subKey || null;
  dlg.activate(fd.key);   // makes the list the dialog's active field (and sets the pick mode)
  dlg.renderFields();     // re-render: the active row expands, its selection box lights up
}

function activeSub(fd, s) {
  return (s.sub && (fd.fields || []).find((x) => x.key === s.sub && isSel(x))) || firstSel(fd);
}

const boxKey = (fd, i, sub) => `${fd.key}/${i}/${sub}`;

function subControl(pdlg, sfd, prefix) {
  const ft = FIELDS[sfd.type];
  let el;
  if (ft && ft.control) el = ft.control(pdlg, sfd, document.createElement('div'));
  else if (ft && ft.select) el = pdlg.selBox(sfd);
  else el = document.createElement('div');
  // row selection boxes get unique keys, so the dialog's own active-box toggling never lights them up
  const boxes = el.classList.contains('selbox') ? [el] : [...el.querySelectorAll('.selbox')];
  boxes.forEach((b) => { if (b.dataset.key === sfd.key) b.dataset.key = prefix + sfd.key; });
  return el;
}

function btn(text, title, fn, disabled) {
  const b = document.createElement('button'); b.className = 'btn'; b.textContent = text; b.title = title;
  if (disabled) b.disabled = true;
  b.onclick = (e) => { e.stopPropagation(); fn(); };
  return b;
}

export default {
  select: true,
  full: true,
  control(dlg, fd, wrap) {
    const rows = rowsOf(dlg, fd);
    const s = listState(dlg, fd);
    wrap.className = 'flist';
    wrap.dataset.list = fd.key;
    const move = (i, d) => {
      const j = i + d; if (j < 0 || j >= rows.length) return;
      [rows[i], rows[j]] = [rows[j], rows[i]];
      if (s.row === i) s.row = j; else if (s.row === j) s.row = i;
      dlg.change(true);
    };
    const del = (i) => {
      rows.splice(i, 1);
      if (s.row === i) s.row = rows.length ? Math.min(i, rows.length - 1) : -1;
      else if (s.row > i) s.row--;
      dlg.change(true);
    };
    rows.forEach((row, i) => {
      const pdlg = rowDlg(dlg, fd, i);
      const el = document.createElement('div');
      el.className = 'frow' + (i === s.row ? ' active' : '');
      el.dataset.row = String(i);
      const head = document.createElement('div'); head.className = 'frow-head';
      const num = document.createElement('span'); num.className = 'frow-num'; num.textContent = String(i + 1);
      const title = document.createElement('span'); title.className = 'frow-title';
      const fs = firstSel(fd);
      title.textContent = fd.rowLabel ? fd.rowLabel(row, i, dlg)
        : fs && FIELDS[fs.type].summary ? FIELDS[fs.type].summary(pdlg, fs) : `${fd.itemName || 'Row'} ${i + 1}`;
      head.append(num, title);
      if (fd.reorder !== false) {
        head.appendChild(btn('▲', 'Move up', () => move(i, -1), i === 0));
        head.appendChild(btn('▼', 'Move down', () => move(i, 1), i === rows.length - 1));
      }
      head.appendChild(btn('✕', 'Remove', () => del(i), fd.min != null && rows.length <= fd.min));
      head.onclick = () => setActive(dlg, fd, i, null);
      el.appendChild(head);
      if (i === s.row) {
        const body = document.createElement('div'); body.className = 'frow-body';
        for (const sfd of fd.fields || []) {
          if (sfd.show && !sfd.show(row)) continue;
          const r = document.createElement('div');
          r.className = 'field' + (FIELDS[sfd.type] && FIELDS[sfd.type].full ? ' full' : '');
          const lab = document.createElement('label'); lab.textContent = typeof sfd.label === 'function' ? sfd.label(row) : (sfd.label || '');
          r.append(lab, subControl(pdlg, sfd, `${fd.key}/${i}/`));
          body.appendChild(r);
        }
        el.appendChild(body);
      }
      wrap.appendChild(el);
    });
    if (fd.max == null || rows.length < fd.max) {
      const add = btn('+ ' + (fd.addLabel || 'Add'), fd.addOnPick ? 'Click in the view to add rows' : 'Add a row', () => {
        if (fd.addOnPick) { setActive(dlg, fd, -1, null); return; }
        rows.push(newRow(dlg, fd));
        s.row = rows.length - 1; s.sub = null;
        dlg.activate(fd.key);
        dlg.change(true);
      });
      add.classList.add('flist-add');
      add.dataset.key = `${fd.key}/add`;
      if (fd.addOnPick && s.row < 0) add.classList.add('on');
      wrap.appendChild(add);
    }
    if (!rows.length && fd.empty) { const e = document.createElement('div'); e.className = 'muted flist-empty'; e.textContent = fd.empty; wrap.insertBefore(e, wrap.lastChild); }
    return wrap;
  },
  summary(dlg, fd) { const n = rowsOf(dlg, fd).length; return `${n} row${n === 1 ? '' : 's'}`; },
  clear(dlg, fd) { dlg.f[fd.key] = []; listState(dlg, fd).row = -1; },
  pickMode(dlg, fd) {
    fd = fd && fd.fields ? fd : activeField(dlg);
    if (!fd.fields) return {};
    const rows = rowsOf(dlg, fd);
    const s = listState(dlg, fd);
    const adding = s.row < 0 || s.row >= rows.length;
    const sub = adding ? firstSel(fd) : activeSub(fd, s);
    // light up the box that receives the picks (FeatureDialog.activate only knows top-level boxes)
    const body = rootOf(dlg).body;
    if (body) {
      const k = adding ? `${fd.key}/add` : boxKey(fd, s.row, sub && sub.key);
      body.querySelectorAll(`[data-list="${fd.key}"] .selbox, [data-list="${fd.key}"] .flist-add`).forEach((b) => b.classList.toggle('active', b.dataset.key === k));
    }
    if (!sub || (adding && !fd.addOnPick)) return {};
    const ft = FIELDS[sub.type];
    const pd = adding ? Object.assign(Object.create(dlg), { f: newRow(dlg, fd), root: rootOf(dlg) }) : rowDlg(dlg, fd, s.row);
    return (ft.pickMode && ft.pickMode(pd, sub)) || {};
  },
  pick(dlg, fd, hit, e) {
    const rows = rowsOf(dlg, fd);
    const s = listState(dlg, fd);
    if (s.row < 0 || s.row >= rows.length) {
      if (!fd.addOnPick) return false;
      const sub = firstSel(fd);
      if (!sub) return false;
      if (fd.toggleRow) {
        const k = rows.findIndex((r) => fd.toggleRow(r, hit));
        if (k >= 0) { rows.splice(k, 1); return true; }
      }
      if (fd.max != null && rows.length >= fd.max) { dlg.app.toast(`At most ${fd.max} rows`, 'err'); return false; }
      rows.push(newRow(dlg, fd));
      const ok = FIELDS[sub.type].pick(rowDlg(dlg, fd, rows.length - 1), sub, hit, e);
      if (!ok) rows.pop();
      return !!ok;
    }
    const sub = activeSub(fd, s);
    if (!sub) return false;
    return FIELDS[sub.type].pick(rowDlg(dlg, fd, s.row), sub, hit, e);
  },
  highlights(dlg, fd, out) {
    const rows = rowsOf(dlg, fd);
    const s = listState(dlg, fd);
    if (s.row >= 0 && s.row < rows.length) {
      const sub = activeSub(fd, s);
      const ft = sub && FIELDS[sub.type];
      if (ft && ft.highlights) ft.highlights(rowDlg(dlg, fd, s.row), sub, out);
      return;
    }
    const sub = firstSel(fd);
    const ft = sub && FIELDS[sub.type];
    if (ft && ft.highlights) rows.forEach((_, i) => ft.highlights(rowDlg(dlg, fd, i), sub, out));
  },
};
