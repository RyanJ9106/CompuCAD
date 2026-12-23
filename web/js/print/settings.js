// Automatic print settings in the PRINT panel (Stage 9; backend cad/slicing/, payload contract in its __init__.py):
// the on/off checkbox, goal and preset pickers, the list of changed settings with their reasons (edit / reset, whole
// plate or one part) and the test slice ("Estimate"). Only choices are stored (project.print.autoSettings / .slicing),
// each edit is one undo step and never a rebuild. Nothing here waits in front of the 3D view: requests run in the
// background, one at a time, and an answer that a newer request has overtaken is dropped.
import { api } from '../api.js';
import { Compare } from './compare.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const GOALS = [['strong', 'Strong'], ['balanced', 'Balanced'], ['fast', 'Fast'], ['least', 'Least filament']];
const GROUPS = ['Quality', 'Strength', 'Support', 'Adhesion', 'Speed', 'Filament', 'Plate', 'Other'];
const SOURCE = { project: 'picked for this print', preference: 'your default', 'last used': 'last used', 'printer default': 'printer default' };
const PICKS = [['process', 'Process', 'processes'], ['filament', 'Filament', 'filaments']];
const FACTOR = /^[x×*]\s*(\d*\.?\d+)$/;

export const fmtTime = (s) => {
  const m = Math.max(1, Math.round((+s || 0) / 60)), h = Math.floor(m / 60);
  return h ? `${h} h ${String(m % 60).padStart(2, '0')} min` : `${m} min`;
};
const fmtG = (g) => `${g >= 100 ? Math.round(g) : (+g).toFixed(1)} g`;

// Takes out what "Use this" of the comparison stored (print.slicing.fromCompare: [[scope, key, value]]); a value that was
// changed since is the user's own and stays. `only` = [scope, key]: just forget that one, keeping its value.
export function dropCompared(s, only) {
  const rows = s.fromCompare;
  if (!Array.isArray(rows)) return;
  if (only) {
    s.fromCompare = rows.filter(([scope, key]) => scope !== only[0] || key !== only[1]);
    if (!s.fromCompare.length) delete s.fromCompare;
    return;
  }
  delete s.fromCompare;
  const ov = s.overrides;
  if (!ov) return;
  for (const [scope, key, value] of rows) {
    const d = scope === 'plate' ? ov.plate : (ov.bodies || {})[scope];
    if (d && String(d[key]) === String(value)) delete d[key];
    if (d && !Object.keys(d).length) { if (scope === 'plate') delete ov.plate; else delete ov.bodies[scope]; }
  }
  if (ov.bodies && !Object.keys(ov.bodies).length) delete ov.bodies;
  if (!Object.keys(ov).length) delete s.overrides;
}

export class AutoSettings {
  constructor(mode) {
    this.mode = mode;
    this.compare = new Compare(this);   // "Compare…" (compare.js)
    this.reset();
  }

  get app() { return this.mode.app; }
  get project() { return this.app.project; }
  get on() { return !!(this.project.print && this.project.print.autoSettings); }
  get choices() { return (this.project.print && this.project.print.slicing) || {}; }

  reset() {
    this._gen = (this._gen || 0) + 1;     // a load still on its way belongs to the old project: it is left alone
    this.path = null;
    this.presets = null;       // /api/slicing/presets answer (null = not known yet)
    this.data = null;          // /api/slicing/settings payload
    this.loading = false;
    this.again = false;
    this.error = '';
    this.showAll = false;
    this.scope = 'plate';
    this.errors = {};          // "scope|key" -> {msg, text}: typed values that were not stored
    this.est = null;           // {sig, base, id, status, progress, message, res, error}
    this.note = '';            // why the last send / download went out without settings
    this._est = (this._est || 0) + 1;
  }

  _checkPath() {
    if (this.path === this.app.path) return;
    if (this.est && this.est.id && this._running()) this.cancel();
    if (this.compare.open) this.compare.close();
    this.reset();
    this.path = this.app.path;
  }

  // ---------------------------------------------------------------- loading
  // one request at a time; a change while it runs makes its answer stale: it is dropped and asked again
  async load() {
    this._checkPath();
    if (this.loading) { this.again = true; return; }
    this.loading = true;
    this._head();
    const gen = this._gen;
    do {
      this.again = false;
      const path = this.app.path, body = { project: this.project }, on = this.on;
      let presets = null, data = null, error = '';
      try {
        [presets, data] = await Promise.all([api.post('/api/slicing/presets', body), on ? api.post('/api/slicing/settings', body) : null]);
      } catch (e) { error = e.message; }
      if (gen !== this._gen) return;
      if (path !== this.app.path) { this.loading = false; if (this.mode.active) this.load(); return; }
      if (this.again || on !== this.on) { this.again = true; continue; }
      this.error = error;
      if (presets) this.presets = presets;
      if (data || !on) this.data = data;
      if (data && data.bodies && this.scope !== 'plate' && !data.bodies.some((b) => b.id === this.scope)) this.scope = 'plate';
    } while (this.again && this.mode.active);
    this.loading = false;
    this.mode._renderPanel();
  }

  _head() {
    const s = document.querySelector('#print-panel .as-spin'); if (s) s.classList.toggle('hidden', !this.loading);
  }

  // ---------------------------------------------------------------- storing choices (each one undo step)
  _commit(fn) {
    this.app.pushUndo();
    const pb = this.mode.printBlock();
    fn(pb);
    this.app.scheduleSave();
    this.note = '';
    this.mode._renderStale();
    this.load();
  }

  _slicing(pb) { return (pb.slicing = pb.slicing || {}); }

  setChoice(key, value) {
    this._commit((pb) => {
      const s = this._slicing(pb);
      if (key === 'goal') dropCompared(s);       // the values that came with the compared goal go with it
      if (value) s[key] = value; else delete s[key];
    });
  }

  // value null = back to automatic (the key is deleted)
  setValue(scope, key, value) {
    delete this.errors[scope + '|' + key];
    this._commit((pb) => {
      const s = this._slicing(pb), ov = (s.overrides = s.overrides || {});
      dropCompared(s, [scope, key]);
      let d;
      if (scope === 'plate') d = ov.plate = ov.plate || {};
      else { ov.bodies = ov.bodies || {}; d = ov.bodies[scope] = ov.bodies[scope] || {}; }
      if (value === null) delete d[key]; else d[key] = value;
      if (scope !== 'plate' && !Object.keys(d).length) delete ov.bodies[scope];
      if (ov.bodies && !Object.keys(ov.bodies).length) delete ov.bodies;
      if (ov.plate && !Object.keys(ov.plate).length) delete ov.plate;
      if (!Object.keys(ov).length) delete s.overrides;
    });
  }

  toggle(on) {
    this._commit((pb) => { pb.autoSettings = on; });
    this.mode._renderPanel();
    api.post('/api/slicing/prefs', { autoSettings: on }).catch(() => {});   // the default for new projects
  }

  async makeDefault(kind) {
    const v = this.data && this.data.base[kind]; if (!v) return;
    try {
      await api.post('/api/slicing/prefs', { [kind]: v });
      this.app.toast(`${v} is now your default`, 'ok');
      this.load();
    } catch (e) { this.app.toast('Could not save the default: ' + e.message, 'err'); }
  }

  // ---------------------------------------------------------------- test slice
  _running() { return !!this.est && (this.est.status === 'queued' || this.est.status === 'running' || this.est.status === 'starting'); }

  // everything that can change the sliced result
  _sig() {
    const p = this.project;
    const bodies = Object.fromEntries(Object.entries(p.bodies || {}).map(([k, v]) => [k, v.visible]));
    return JSON.stringify([p.features, p.parameters, p.rollback, p.material, bodies, p.components, p.joints, p.rigidGroups, p.motionLinks,
      p.simulations, p.print]);
  }

  stale() {
    const e = this.est; if (!e || !e.res) return false;
    if (e.sig !== this._sig()) return true;
    const b = this.data && this.data.base;      // a new default preset changes the base without touching the project
    return !!(b && e.base && ['machine', 'process', 'filament', 'plateType'].some((k) => e.base[k] !== b[k]));
  }

  async estimate() {
    const token = ++this._est;
    const e = this.est = { sig: this._sig(), status: 'starting', progress: 0, message: 'Preparing the file', res: null, error: '' };
    this.mode._renderPanel();
    try {
      let st = await api.post('/api/slicing/slice', { project: this.project });
      e.id = st.id; e.base = st.base;
      if (e.cancel) await api.post('/api/slicing/cancel', { id: st.id });
      for (;;) {
        if (token !== this._est) return;
        Object.assign(e, { status: st.status, progress: st.progress || 0, message: st.message || '' });
        if (st.status !== 'queued' && st.status !== 'running') break;
        this._progress();
        await new Promise((r) => setTimeout(r, 300));
        st = await api.get('/api/slicing/status?id=' + encodeURIComponent(e.id));
      }
      if (st.status === 'done') e.res = st.result;
      else if (st.status === 'error') e.error = st.error || st.message || 'The test slice failed';
    } catch (err) {
      if (token !== this._est) return;
      e.status = 'error'; e.error = err.message;
    }
    this.mode._renderPanel();
  }

  _progress() {
    const e = this.est, el = document.querySelector('#print-panel .as-prog');
    if (!el) return;
    el.querySelector('.as-bar i').style.width = `${Math.round(100 * Math.max(0.04, e.progress))}%`;
    el.querySelector('.as-msg').textContent = e.cancel ? 'Cancelling…' : (e.status === 'queued' ? 'Waiting for the slicer' : e.message) + '…';
  }

  cancel() {
    const e = this.est; if (!e) return;
    e.cancel = true;
    if (e.id) api.post('/api/slicing/cancel', { id: e.id }).catch(() => {});
    this._progress();
  }

  // ---------------------------------------------------------------- rendering
  // why the checkbox can't be used ('' = it can, null = still looking)
  unavailable() {
    const sl = ((this.project.print || {}).printer || {}).slicer;
    if (sl && sl !== 'auto' && sl !== 'bambu') return 'Only for Bambu Studio: choose it in Setup > Slicer.';
    if (!this.presets) return this.error ? `Could not read the presets: ${this.error}` : null;
    if (!this.presets.available) return this.presets.message || 'Bambu Studio is not available.';
    return '';
  }

  toggleHtml() {
    const why = this.unavailable(), on = this.on;
    const dis = !on && why !== '';       // switching off is always possible
    return `<label class="pp-toggle as-toggle${dis ? ' off' : ''}" title="Start from one of Bambu Studio's presets, adjust what these parts need and put it all in the file">
        <input type="checkbox" data-as="auto"${on ? ' checked' : ''}${dis ? ' disabled' : ''}> Set print settings automatically</label>
      ${why ? `<div class="as-reason">${esc(why)}</div>` : why === null && !on ? '<div class="as-reason"><span class="as-dot"></span>Looking for Bambu Studio…</div>' : ''}`;
  }

  sectionHtml() {
    if (!this.on || this.unavailable()) return '';
    const d = this.data;
    const head = `<div class="pp-sec">Print settings<span class="as-spin as-dot${this.loading ? '' : ' hidden'}" title="Updating"></span></div>`;
    if (!d || !this.presets) {
      return head + (this.error ? `<div class="as-pad as-bad">${esc(this.error)}</div>`
        : '<div class="as-pad as-wait"><span class="as-dot"></span>Reading the presets and looking at your parts… The first time can take a while.</div>');
    }
    if (!d.available) return head + `<div class="as-pad as-bad">${esc(d.message)}</div>`;
    return head + `<div class="as-pad">${this._picksHtml()}</div>${this._listHtml()}`;
  }

  _field(label, control, under) {
    return `<div class="as-field"><label>${esc(label)}</label>${control}${under || ''}</div>`;
  }

  _picksHtml() {
    const d = this.data, b = d.base, p = this.presets, chosen = this.choices;
    const prefs = p.prefs || {}, last = p.lastUsed || {};
    const tag = (kind, name) => (prefs[kind] === name ? ' — your default' : last[kind] === name ? ' — last used' : '');
    const opt = (kind, v, label) => `<option value="${esc(v)}"${v === b[kind] ? ' selected' : ''}>${esc(label + tag(kind, v))}</option>`;
    const under = (kind) => {
      const src = b.sources[kind];
      const text = src === 'rule' ? (b.reasons[kind] || 'chosen for these parts') : SOURCE[src] || src;
      const acts = [];
      if (prefs[kind] !== b[kind]) acts.push(`<button class="as-link" data-as="default" data-k="${kind}">Make this my default</button>`);
      if (chosen[kind]) acts.push(`<button class="as-link" data-as="unpick" data-k="${kind}" title="Choose it automatically again">Undo my choice</button>`);
      return `<div class="as-under"><span class="${src === 'rule' ? 'as-auto' : ''}">${esc(text[0].toUpperCase() + text.slice(1))}</span>${acts.join('')}</div>`;
    };
    const goal = `<select data-as="pick" data-k="goal" data-fk="goal">${GOALS.map(([v, l]) => `<option value="${v}"${v === d.goal ? ' selected' : ''}>${l}</option>`).join('')}</select>`;
    let out = this._field('Goal', goal);
    if ((p.machines || []).length > 1) {
      out += this._field('Printer', `<select data-as="pick" data-k="machine" data-fk="machine">${p.machines.map((m) => opt('machine', m.name, m.name)).join('')}</select>`, under('machine'));
    }
    for (const [kind, label, list] of PICKS) {
      const rows = p[list] || [];
      const grp = (title, user) => { const r = rows.filter((x) => x.user === user); return r.length ? `<optgroup label="${title}">${r.map((x) => opt(kind, x.name, x.name)).join('')}</optgroup>` : ''; };
      const extra = rows.some((x) => x.name === b[kind]) ? '' : opt(kind, b[kind], b[kind]);
      out += this._field(label, `<select data-as="pick" data-k="${kind}" data-fk="${kind}" title="${esc(b[kind])}">${extra}${grp('Your presets', true)}${grp('Built-in presets', false)}</select>`, under(kind));
    }
    const plates = d.plateTypes || p.plateTypes || [];
    const sel = plates.find((x) => x.value === b.plateType);
    const plate = `<select data-as="pick" data-k="plateType" data-fk="plateType">${plates.map((x) => opt('plateType', x.value, x.label + (x.filamentOk ? '' : ' (not for this filament)'))).join('')}</select>`;
    out += this._field('Plate', plate, under('plateType') + (sel && !sel.filamentOk ? '<div class="as-warn">This filament has no bed temperature for this plate. Choose another plate.</div>' : ''));
    return out;
  }

  _items() {
    const plate = new Map(), parts = new Map();
    for (const it of this.data.settings) {
      if (it.scope === 'plate') plate.set(it.key, it);
      else { if (!parts.has(it.scope)) parts.set(it.scope, new Map()); parts.get(it.scope).set(it.key, it); }
    }
    return { plate, parts };
  }

  _partName(id) {
    const b = this.data.bodies.find((x) => x.id === id);
    if (b) return b.name;
    const p = (this.app.payload ? this.app.payload.bodies : []).find((x) => x.id === id);
    return p ? p.name : id;
  }

  _rows(list, scope) {
    let out = '', group = '';
    const rank = (g) => { const i = GROUPS.indexOf(g); return i < 0 ? GROUPS.length : i; };
    for (const it of [...list].sort((a, b) => rank(a.group) - rank(b.group))) {
      if (it.group !== group) { group = it.group; out += `<div class="as-group">${esc(group)}</div>`; }
      out += this._row(it, scope);
    }
    return out;
  }

  _listHtml() {
    const d = this.data, { plate, parts } = this._items();
    const many = d.bodies.length > 1;
    const notes = d.notes.map((n) => `<div class="as-note">${esc(n)}</div>`).join('');
    const invalid = d.invalid.map((i) => `<div class="as-note bad">${esc(i.scope === 'plate' ? '' : this._partName(i.scope) + ': ')}${esc(i.message)} (not used)
        <button class="as-link" data-as="drop" data-k="${esc(i.key)}" data-s="${esc(i.scope)}">Remove</button></div>`).join('');
    const scopeSel = many ? `<div class="as-field as-scope"><label>Change values for</label><select data-as="scope" data-fk="scope"><option value="plate">The whole plate</option>${d.bodies.map((b) => `<option value="${esc(b.id)}"${b.id === this.scope ? ' selected' : ''}>Only ${esc(b.name)}</option>`).join('')}</select></div>` : '';
    let body;
    if (this.scope === 'plate' || !many) {
      const list = [...plate.values()].filter((i) => i.source !== 'preset' || (this.showAll && i.main));
      body = list.length ? this._rows(list, 'plate') : '<div class="as-empty">Nothing is changed: the preset is used as it is.</div>';
      for (const [bid, m] of parts) {
        body += `<div class="as-part" data-part="${esc(bid)}"><div class="as-partname">${esc(this._partName(bid))}<span>only this part</span></div>${this._rows([...m.values()], bid)}</div>`;
      }
    } else {
      // one part: what it gets, its own values first hand, the rest as the plate has them
      const own = parts.get(this.scope) || new Map();
      const list = [...plate.values()].filter((i) => i.level !== 'plate' && (own.has(i.key) || (this.showAll ? i.main || i.source !== 'preset' : i.main)))
        .map((i) => own.get(i.key) || i);
      for (const [k, it] of own) if (!plate.has(k)) list.push(it);
      body = '<div class="as-hint">Rows without a mark are the same as the whole plate.</div>' + this._rows(list, this.scope);
    }
    const n = d.settings.filter((i) => i.source !== 'preset').length;
    return `<div class="as-listhead"><span>${n ? `${n} changed from the preset` : 'Settings'}</span><button class="as-link" data-as="all">${this.showAll ? 'Show only changes' : 'Show all main settings'}</button></div>
      <div class="as-pad">${scopeSel}${notes}${invalid}</div>
      <div class="as-list">${body}</div>`;
  }

  _shown(it, v) {
    if (it.type === 'bool') return v === '1' ? 'on' : 'off';
    if (it.type === 'enum') { const c = (it.choices || []).find((x) => x[0] === v); return c ? c[1] : v; }
    if (it.type === 'percent') return v;
    return it.unit ? `${v} ${it.unit}` : v;
  }

  // `it` = the item that applies in `scope` (for a part without an own value: the plate's item)
  _row(it, scope) {
    const own = it.scope === scope;
    const id = scope + '|' + it.key, err = this.errors[id];
    const source = own ? it.source : 'preset';
    const compared = source === 'user' && (this.choices.fromCompare || []).some((x) => x[0] === scope && x[1] === it.key);
    const mark = source === 'rule' ? '<span class="as-mark auto">automatic</span>' : source === 'user' ? `<span class="as-mark user">${compared ? 'from Compare' : 'yours'}</span>` : '';
    const value = err ? err.text : it.factor || (it.type === 'percent' ? it.value.replace(/%$/, '') : it.value);
    const attrs = `data-as="value" data-k="${esc(it.key)}" data-s="${esc(scope)}" data-fk="${esc(id)}" aria-label="${esc(it.label)}"`;
    const range = it.min != null && it.max != null ? `${it.min} to ${it.max}${it.unit ? ' ' + it.unit : ''}` : '';
    let control;
    if (it.type === 'bool') control = `<label class="as-check"><input type="checkbox" ${attrs}${value === '1' ? ' checked' : ''}> ${value === '1' ? 'On' : 'Off'}</label>`;
    else if (it.type === 'enum') {
      const ch = (it.choices || []).slice();
      if (!ch.some((c) => c[0] === value)) ch.unshift([value, value]);
      control = `<select ${attrs}>${ch.map(([v, l]) => `<option value="${esc(v)}"${v === value ? ' selected' : ''}>${esc(l)}</option>`).join('')}</select>`;
    } else if (it.type === 'int' || it.type === 'float' || it.type === 'percent') {
      const step = it.type === 'float' && it.max != null && it.max <= 2 ? '0.02' : it.type === 'float' && it.unit === 'mm' ? '0.1' : '1';
      control = `<span class="as-num"><input type="number" step="${step}"${it.min != null ? ` min="${it.min}"` : ''}${it.max != null ? ` max="${it.max}"` : ''} title="${esc(range)}" ${attrs} value="${esc(value)}"><em>${esc(it.unit)}</em></span>`;
    } else {
      control = `<span class="as-num"><input type="text" title="${esc(it.type === 'array' ? 'A number, or a factor such as x0.8' : '')}" ${attrs} value="${esc(value)}"><em>${esc(it.unit)}</em></span>`;
    }
    const from = source !== 'preset' && it.value !== it.base ? `<span class="as-from" title="The preset's value">${esc(this._shown(it, it.base))} →</span>` : '';
    const btn = (value_, label, title) => `<button class="as-link" data-as="set" data-k="${esc(it.key)}" data-s="${esc(scope)}" data-v="${value_ === null ? '' : esc(value_)}"${value_ === null ? ' data-del="1"' : ''} title="${esc(title)}">${label}</button>`;
    const pin = it.type === 'array' ? 'x1' : it.base;
    let acts = '';
    if (source === 'user') acts += btn(null, it.rule ? 'Back to automatic' : 'Reset', it.rule ? 'Use the automatic value again' : 'Back to the preset value');
    if (source === 'rule' || (source === 'user' && it.rule && it.value !== it.base)) acts += btn(pin, 'Use preset', `Keep the preset's ${this._shown(it, it.base)}`);
    let why = '';
    if (source === 'rule') why = it.reason;
    else if (source === 'user' && it.rule) why = `Automatic would be ${this._shown(it, it.rule.value)}: ${it.rule.reason}`;
    else if (scope !== 'plate' && it.plate !== undefined) why = `Whole plate: ${this._shown(it, it.plate)}`;
    return `<div class="as-row ${source}" data-key="${esc(it.key)}" data-scope="${esc(scope)}">
        <div class="as-l1"><span class="as-label">${esc(it.label)}</span>${mark}</div>
        <div class="as-l2">${from}${control}<span class="as-acts">${acts}</span></div>
        ${why ? `<div class="as-why">${esc(why)}</div>` : ''}
        <div class="as-err${err ? '' : ' hidden'}">${esc(err ? err.msg : '')}</div>
      </div>`;
  }

  footHtml() {
    if (!this.on || this.unavailable() || !this.data || !this.data.available) return this.note ? `<div class="as-est"><div class="as-warn">${esc(this.note)}</div></div>` : '';
    const e = this.est;
    let out = '', estimate = '';
    if (this._running()) {
      out = `<div class="as-prog"><div class="as-bar"><i style="width:${Math.round(100 * Math.max(0.04, e.progress))}%"></i></div>
        <div class="as-line"><span class="as-msg">${esc(e.message)}…</span><button class="btn" data-as="cancel">Cancel</button></div></div>`;
    } else {
      if (e && e.res) out += this._resultHtml(e.res);
      else if (e && e.error) out += `<div class="as-bad">No estimate: ${esc(e.error)}</div>`;
      else if (e && e.status === 'cancelled') out += '<div class="muted">Estimate cancelled.</div>';
      const label = e && e.res ? 'Estimate again' : 'Estimate time and material';
      estimate = `<button class="btn as-go" data-as="estimate" title="Slice in the background (no window opens) to get the real time and grams">${label}</button>`;
    }
    out += `<div class="as-btns">${estimate}<button class="btn as-go" data-as="compare" title="Strong, Balanced, Fast and Least filament side by side, and the lightest that still holds">Compare…</button></div>`;
    return `<div class="as-est">${this.note ? `<div class="as-warn">${esc(this.note)}</div>` : ''}${out}</div>`;
  }

  _resultHtml(r) {
    const stale = this.stale();
    const sup = r.support || {};
    const supText = sup.used ? `Uses supports${sup.g != null ? ` (${fmtG(sup.g)}${sup.time_s ? ', ' + fmtTime(sup.time_s) : ''})` : ''}` : 'No supports';
    const label = (k) => { const it = this.data.settings.find((i) => i.key === k); return it ? it.label : k.replace(/_/g, ' '); };
    const missing = r.missing || [];
    const lost = missing.slice(0, 5).map((m) => `<li>${esc(m.scope === 'plate' ? '' : this._partName(m.scope) + ': ')}${esc(label(m.key))}: wanted ${esc(Array.isArray(m.want) ? m.want[0] : m.want)}${m.got == null ? '' : `, got ${esc(m.got)}`}</li>`).join('');
    return `<div class="as-result${stale ? ' stale' : ''}">
      ${stale ? '<div class="as-stale">Out of date: something changed since this estimate.</div>' : ''}
      <div class="as-big"><b>${esc(fmtTime(r.time_s))}</b><b>${esc(fmtG(r.grams))}</b>${r.plates.length > 1 ? `<span>${r.plates.length} plates</span>` : ''}</div>
      <div class="as-sup">${esc(supText)}</div>
      ${r.verified ? '<div class="as-okline">✓ Settings confirmed by Bambu Studio</div>'
        : `<div class="as-warn">⚠ Not confirmed: some settings did not arrive. Check them in Bambu Studio before printing.<ul>${lost}${missing.length > 5 ? `<li>and ${missing.length - 5} more</li>` : ''}</ul></div>`}
      ${(r.warnings || []).map((w) => `<div class="as-warn">${esc(w)}</div>`).join('')}
    </div>`;
  }

  // ---------------------------------------------------------------- events
  _check(item, input) {
    if (item.type === 'bool') return { value: input.checked ? '1' : '0' };
    const text = input.value.trim().replace(',', '.');
    if (item.type === 'enum') return { value: text };
    const lab = item.label, unit = item.unit ? ' ' + item.unit : '';
    if (item.type === 'text') return /^[\w .,+/()#:%-]{1,120}$/.test(text) ? { value: text } : { msg: `${lab}: not a valid value` };
    if (item.type === 'array') {
      const m = text.match(FACTOR);
      if (m) return +m[1] >= 0.05 && +m[1] <= 5 ? { value: 'x' + +m[1] } : { msg: 'The factor must be between 0.05 and 5' };
    }
    const x = Number(text);
    if (text === '' || !Number.isFinite(x)) return { msg: `${lab}: a number is needed` };
    if (item.type === 'int' && !Number.isInteger(x)) return { msg: `${lab}: a whole number is needed` };
    if (item.min != null && x < item.min) return { msg: `${lab}: at least ${item.min}${unit}` };
    if (item.max != null && x > item.max) return { msg: `${lab}: at most ${item.max}${unit}` };
    return { value: item.type === 'percent' ? `${x}%` : String(x) };
  }

  _edit(input) {
    const key = input.dataset.k, scope = input.dataset.s, id = scope + '|' + key;
    const item = this.data.settings.find((i) => i.key === key && i.scope === scope) || this.data.settings.find((i) => i.key === key && i.scope === 'plate');
    if (!item) return;
    const r = this._check(item, input);
    const row = input.closest('.as-row'), line = row.querySelector('.as-err');
    line.classList.toggle('hidden', !r.msg);
    line.textContent = r.msg ? r.msg + '. Not saved.' : '';
    input.classList.toggle('bad', !!r.msg);
    if (r.msg) { this.errors[id] = { msg: line.textContent, text: input.value }; return; }
    delete this.errors[id];
    const now = item.factor || item.value;
    if (item.scope === scope && r.value === now) return;
    if (input.type === 'checkbox') input.parentElement.lastChild.textContent = input.checked ? ' On' : ' Off';
    this.setValue(scope, key, r.value);
  }

  _history(ev) {
    const k = ev.key.toLowerCase();
    if (!(ev.ctrlKey || ev.metaKey) || (k !== 'z' && k !== 'y')) return;
    ev.preventDefault(); ev.stopPropagation();
    if (k === 'y' || ev.shiftKey) this.app.redo(); else this.app.undo();
  }

  bind(el) {
    el.querySelectorAll('[data-as]').forEach((c) => {
      const a = c.dataset.as;
      if (a === 'auto') c.onchange = () => this.toggle(c.checked);
      else if (a === 'pick') c.onchange = () => this.setChoice(c.dataset.k, c.value);
      else if (a === 'scope') c.onchange = () => { this.scope = c.value; this.mode._renderPanel(); };
      else if (a === 'value') {
        c.onchange = () => this._edit(c);
        if (c.tagName === 'INPUT' && c.type !== 'checkbox') {
          // Enter commits and leaves the box, so Ctrl+Z works again; Esc puts the stored value back
          c.onkeydown = (ev) => {
            if (ev.key === 'Enter') c.blur();
            else if (ev.key === 'Escape') { delete this.errors[c.dataset.s + '|' + c.dataset.k]; c.value = c.defaultValue; c.blur(); this.mode._renderPanel(); }
          };
          // letters leave a number box "empty" without a change event: say so when it is left
          c.onblur = () => { if (c.validity && c.validity.badInput) this._edit(c); };
        }
      } else if (a === 'set') c.onclick = () => this.setValue(c.dataset.s, c.dataset.k, c.dataset.del ? null : c.dataset.v);
      else if (a === 'drop') c.onclick = () => this.setValue(c.dataset.s, c.dataset.k, null);
      else if (a === 'all') c.onclick = () => { this.showAll = !this.showAll; this.mode._renderPanel(); };
      else if (a === 'default') c.onclick = () => this.makeDefault(c.dataset.k);
      else if (a === 'unpick') c.onclick = () => this.setChoice(c.dataset.k, null);
      else if (a === 'estimate') c.onclick = () => this.estimate();
      else if (a === 'cancel') c.onclick = () => this.cancel();
      else if (a === 'compare') c.onclick = () => this.compare.start(this.compare.job && this.compare.job.sim);
      // the app leaves keys typed into form controls alone: on a list or a tick box undo / redo still mean the model
      if (c.tagName === 'SELECT' || c.type === 'checkbox') c.addEventListener('keydown', (ev) => this._history(ev));
    });
  }
}
