// "Compare…" of the automatic print settings (backend cad/slicing/compare.py): the four goals and the lightest settings
// that still hold, side by side with time, filament, supports and strength. The panel floats over the 3D view, which
// stays usable; the work runs in the background and rows fill as they finish. Nothing is changed until "Use this",
// which is one undo step: the goal, plus the values listed in print.slicing.fromCompare.
import { api } from '../api.js';
import { fmtTime, dropCompared } from './settings.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const fmtG = (g) => `${g >= 100 ? Math.round(g) : (+g).toFixed(1)} g`;
const num = (x) => (+x).toFixed(x >= 10 ? 0 : x >= 1 ? 1 : 2);
const RUNNING = ['starting', 'queued', 'running'];

export class Compare {
  constructor(auto) {
    this.auto = auto;
    this.job = null;       // status record of /api/slicing/compare
    this.open = false;
    this._token = 0;
  }

  get app() { return this.auto.app; }
  get project() { return this.app.project; }
  running() { return !!this.job && RUNNING.includes(this.job.status); }

  // ---------------------------------------------------------------- what the table depends on
  // everything that can change it, except what "Use this" itself sets (every goal is in the table)
  _sig() {
    const p = this.project;
    const print = JSON.parse(JSON.stringify(p.print || {}));
    delete print.autoSettings;
    const s = print.slicing || {};
    dropCompared(s);
    delete s.goal;
    if (!Object.keys(s).length) delete print.slicing;
    const bodies = Object.fromEntries(Object.entries(p.bodies || {}).map(([k, v]) => [k, v.visible]));
    const sims = (p.simulations || []).map((x) => { const c = { ...x }; delete c.sweeps; delete c.snapshots; delete c.compare; return c; });
    return JSON.stringify([p.features, p.parameters, p.rollback, p.material, p.materials, bodies, p.components, p.joints,
      p.rigidGroups, p.motionLinks, sims, print]);
  }

  stale() {
    if (!this.job || this.running()) return false;
    if (this.sig !== this._sig()) return true;
    const b = this.auto.data && this.auto.data.base;
    return !!(b && this.base && ['machine', 'process', 'filament', 'plateType'].some((k) => this.base[k] !== b[k]));
  }

  _choice(goal, set) { return JSON.stringify([goal, (set || []).map((x) => x.join('|')).sort()]); }

  _now() {
    const s = this.auto.choices;
    return this._choice(s.goal || (this.job && this.job.goal), s.fromCompare);
  }

  isCurrent(row) {
    if (this._now() === this.choice0) return !!row.current;
    return !!row.apply && this._choice(row.apply.goal, row.apply.set) === this._now();
  }

  // ---------------------------------------------------------------- the job
  async start(sim) {
    this.cancel();
    if (sim && !(this.project.simulations || []).some((x) => x.id === sim)) sim = null;    // deleted since
    const token = ++this._token;
    this.open = true;
    this.sig = this._sig();
    this.base = this.auto.data && this.auto.data.base;
    this.path = this.app.path;
    const s = this.auto.choices;
    this.choice0 = this._choice(s.goal, s.fromCompare);
    const goalUnset = !s.goal;
    this.job = { status: 'starting', progress: 0, message: 'Starting', rows: [], notes: [], sims: (this.job && this.job.sims) || [], sim: sim || null };
    this.render();
    try {
      let st = await api.post('/api/slicing/compare', { project: this.project, sim: sim || null });
      if (token !== this._token) { api.post('/api/slicing/compare/cancel', { id: st.id }).catch(() => {}); return; }
      for (;;) {
        if (this.job.stopping) st = { ...st, stopping: true };
        this.job = st;
        if (goalUnset && st.goal) this.choice0 = this._choice(st.goal, s.fromCompare);
        this.render();
        if (!RUNNING.includes(st.status)) break;
        await new Promise((r) => setTimeout(r, 300));
        if (token !== this._token) return;
        st = await api.get('/api/slicing/compare/status?id=' + encodeURIComponent(st.id));
        if (token !== this._token) return;
      }
    } catch (e) {
      if (token !== this._token) return;
      this.job = { ...this.job, status: 'error', error: e.message };
      this.render();
    }
  }

  cancel() {
    if (!this.running()) return;
    this.job.stopping = true;
    if (this.job.id) api.post('/api/slicing/compare/cancel', { id: this.job.id }).catch(() => {});
    else { this._token++; this.job.status = 'cancelled'; }
    this.render();
  }

  close() {
    this.open = false;       // first: cancel() draws, and a draw closes a panel that no longer belongs on screen
    this.cancel();
    this._token++;
    this.job = null;
    const el = document.querySelector('#compare-panel'); if (el) el.remove();
  }

  // ---------------------------------------------------------------- using a row
  use(id) {
    const row = this.job && this.job.rows.find((r) => r.id === id);
    if (!row || !row.apply || this.stale()) return;
    const { goal, set } = row.apply;
    this.app.pushUndo();
    const pb = this.auto.mode.printBlock();
    const s = (pb.slicing = pb.slicing || {});
    dropCompared(s);
    s.goal = goal;
    if (set.length) {
      const ov = (s.overrides = s.overrides || {});
      for (const [scope, key, value] of set) {
        let d;
        if (scope === 'plate') d = ov.plate = ov.plate || {};
        else { ov.bodies = ov.bodies || {}; d = ov.bodies[scope] = ov.bodies[scope] || {}; }
        d[key] = value;
      }
      s.fromCompare = set.map((x) => x.slice());
    }
    this.app.scheduleSave();
    this.auto.note = '';
    this.auto.errors = {};
    this.auto.mode._renderStale();
    this.auto.load();
    this.render();
    this.app.toast(`${row.label} is now used`, 'ok');
  }

  // ---------------------------------------------------------------- rendering
  _wait() { return '<span class="as-dot"></span>'; }

  _pattern(v) {
    const items = (this.auto.data && this.auto.data.settings) || [];
    const it = items.find((i) => i.key === 'sparse_infill_pattern');
    const c = it && (it.choices || []).find((x) => x[0] === v);
    const label = { adaptivecubic: 'adaptive cubic' }[v] || (c ? c[1] : v);
    return label.toLowerCase();
  }

  _strength(row) {
    const s = row.strength;
    if (!s) return row.state === 'done' || !this.running() ? '—' : this._wait();
    if (s.error) return `<span class="cp-dash">—</span><div class="cp-sub cp-bad">${esc(s.error)}</div>`;
    const load = String(s.maxLoad || '').replace(/ \(.*\)$/, '');
    const sf = s.sf == null ? 'very high' : num(s.sf);
    return `<div class="cp-main">${esc(load || '—')}</div><div class="cp-sub ${s.meets ? 'cp-ok' : 'cp-bad'}">safety ${esc(sf)}${s.meets ? '' : `, below ${esc(this.job.target)}`}</div>`;
  }

  _row(row, strength, stale) {
    const v = row.values, sl = row.slice;
    const cur = this.isCurrent(row);
    const twin = row.sameAs && this.job.rows.find((r) => r.id === row.sameAs);
    const name = `<div class="cp-main">${esc(row.label)}${cur ? '<span class="cp-cur">current</span>' : ''}</div>
      ${v ? `<div class="cp-sub">${v.walls} walls · ${num0(v.infill)} % ${esc(this._pattern(v.pattern))} · ${+v.layer.toFixed(2)} mm</div>` : ''}
      ${twin ? `<div class="cp-sub">Same settings as ${esc(twin.label)}</div>` : ''}`;
    const span = strength ? 6 : 5;
    if (row.none) return `<tr data-row="${row.id}"><td><div class="cp-main">${esc(row.label)}</div></td><td colspan="${span - 1}" class="cp-bad">${esc(row.none)}</td></tr>`;
    if (row.id === 'lightest' && !v) {
      return `<tr data-row="lightest"><td>${name}</td><td colspan="${span - 1}">${sl && sl.error ? `<span class="cp-bad">${esc(sl.error)}</span>` : this.running() ? `${this._wait()}Searching…` : '—'}</td></tr>`;
    }
    let time = row.state === 'running' && !sl ? this._wait() : '—', grams = '', sup = '', ok = '';
    if (sl && sl.error) time = `<span class="cp-bad">${esc(sl.error)}</span>`;
    else if (sl) {
      time = `<div class="cp-main">${esc(fmtTime(sl.time_s))}</div>${sl.plates > 1 ? `<div class="cp-sub">${sl.plates} plates</div>` : ''}`;
      grams = `<div class="cp-main">${esc(fmtG(sl.grams))}</div>`;
      const s = sl.support || {};
      sup = s.used ? (s.g != null ? esc(fmtG(s.g)) : 'yes') : 'none';
      ok = sl.verified ? '<span class="cp-ok" title="Settings confirmed by Bambu Studio">✓</span>' : '<span class="cp-warn" title="Some settings did not arrive: check them in Bambu Studio">⚠ no</span>';
      if ((sl.warnings || []).length) ok += `<div class="cp-sub cp-warn" title="${esc(sl.warnings.join(' · '))}">warning</div>`;
    }
    const can = row.apply && !cur && sl && !sl.error;
    const use = can ? `<button class="btn" data-cp="use" data-id="${row.id}" data-fk="use-${row.id}"${stale ? ' disabled' : ''}>Use this</button>` : '';
    return `<tr data-row="${row.id}" class="${cur ? 'cur' : ''}"><td>${name}</td><td>${time}</td><td>${grams}</td><td>${sup}</td>
      ${strength ? `<td>${this._strength(row)}</td>` : ''}<td>${ok}</td><td>${use}</td></tr>`;
  }

  render() {
    if (!this.open) return;
    if (!this.auto.mode.active || this.path !== this.app.path || !this.auto.on) { this.close(); return; }
    let el = document.querySelector('#compare-panel');
    if (!el) { el = document.createElement('div'); el.id = 'compare-panel'; document.querySelector('#viewport').appendChild(el); }
    const j = this.job, running = this.running(), stale = this.stale();
    const strength = !!j.sim && !j.simProblem && !!j.sims.length;
    const sel = j.sims.length > 1 ? `<label class="cp-case">Load case <select data-cp="sim" data-fk="cp-sim">${j.sims.map((s) => `<option value="${esc(s.id)}"${s.id === j.sim ? ' selected' : ''}>${esc(s.name)}</option>`).join('')}</select></label>`
      : strength ? `<span class="cp-case">Load case: ${esc(j.sims[0].name)}</span>` : '';
    let top = '';
    if (running) {
      top = `<div class="cp-prog"><div class="as-bar"><i style="width:${Math.round(100 * Math.max(0.04, j.progress || 0))}%"></i></div>
        <div class="cp-line"><span class="cp-msg">${this._wait()}${j.stopping ? 'Cancelling…' : esc(j.message) + '…'}</span><button class="btn" data-cp="cancel" data-fk="cp-cancel">Cancel</button></div></div>`;
    } else {
      const why = j.status === 'error' ? `<span class="cp-bad">Could not compare: ${esc(j.error)}</span>` : j.status === 'cancelled' ? '<span>Cancelled.</span>'
        : stale ? '<span class="cp-stale">Out of date: something changed since this comparison.</span>' : '<span></span>';
      top = `<div class="cp-line">${why}<button class="btn" data-cp="again" data-fk="cp-again">Compare again</button></div>`;
    }
    const table = j.rows.length ? `<table class="cp-table${stale ? ' stale' : ''}"><thead><tr><th>Settings</th><th>Time</th><th>Filament</th><th>Supports</th>${strength ? '<th>Holds</th>' : ''}<th>Confirmed</th><th></th></tr></thead>
      <tbody>${j.rows.map((r) => this._row(r, strength, stale)).join('')}</tbody></table>` : '';
    const notes = [j.simProblem, ...(j.notes || [])].filter(Boolean).map((n) => `<div class="cp-note">${esc(n)}</div>`).join('');
    const old = el.querySelector('.cp-body'), y = old ? old.scrollTop : 0;
    const act = document.activeElement, fk = act && el.contains(act) ? act.dataset.fk : null;
    const html = `<div class="cp-head"><span class="cp-title">Compare settings</span>${sel}<button class="cp-x" data-cp="close" title="Close (Esc)">✕</button></div>
      <div class="cp-body">${top}${table}${notes}</div>`;
    if (html === el._html) return;       // nothing new: an open list or a hovered button is left alone
    el._html = html;
    el.innerHTML = html;
    el.querySelector('.cp-body').scrollTop = y;
    el.querySelectorAll('[data-cp]').forEach((c) => {
      const a = c.dataset.cp;
      if (a === 'close') c.onclick = () => this.close();
      else if (a === 'cancel') c.onclick = () => this.cancel();
      else if (a === 'again') c.onclick = () => this.start(this.job.sim);
      else if (a === 'use') c.onclick = () => this.use(c.dataset.id);
      else if (a === 'sim') {
        c.onchange = () => this.start(c.value);
        c.addEventListener('keydown', (ev) => this.auto._history(ev));
      }
    });
    if (fk) { const n = el.querySelector(`[data-fk="${CSS.escape(fk)}"]`); if (n) n.focus({ preventScroll: true }); }
  }
}

const num0 = (x) => +(+x).toFixed(1);
