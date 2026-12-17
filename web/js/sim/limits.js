// Strength check, limits and what-ifs (Stage 7C): parameter sweep (run the load case over a range of one parameter, chart,
// smallest value that meets the safety target, "Use this value"), a kept reference + side by side comparison of two
// results, and the one-page PDF report. Hooks used by SimMode (mode.js); the data lives in the load case entry:
//   sim.sweeps    [{id, param, from, to, steps, level, metric, date, points, target, threshold, text}]  newest first, max 5
//   sim.snapshots [{id, label, date, metrics}]                                                          kept results, max 6
//   sim.compare   {a, b}   "sim:<id>" (a load case's current result) | "snap:<sim id>:<snapshot id>"
// Backend: POST /api/sim/sweep (one job, poll /api/sim/status: `points` so far, result.threshold), POST /api/sim/report (PDF).
import { api } from '../api.js';
import { fmtForce, fmtPressure, fmtSF, faceLabel, sig3 } from './format.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const sleep = (ms) => new Promise((r) => setTimeout(r, ms));
const LEVELS = [['draft', 'Draft (fast)'], ['normal', 'Normal'], ['fine', 'Fine (slow)']];
export const SWEEP_METRICS = [['sf', 'Safety factor'], ['maxLoad', 'Max load'], ['deflection', 'Deflection']];
const MAX_SWEEPS = 5, MAX_SNAPS = 6;

// ------------------------------------------------------------------------------------------------ metrics
/** The numbers compared / kept from a result summary (plain data, stored in snapshots). */
export function metricsOf(sum, params) {
  const ml = sum.maxLoad || {};
  const ms = sum.minSafety || {};
  return {
    sf: ms.value ?? null, mode: ms.mode || null, weakest: ms.tag || null,
    maxLoad: ml.N != null ? { kind: 'force', N: ml.N } : ml.pressure ? { kind: 'pressure', MPa: ml.pressure.MPa } : ml.torque ? { kind: 'torque', Nmm: ml.torque.Nmm } : null,
    deflection: (sum.maxDeflection || {}).value ?? null, maxStress: (sum.maxStress || {}).value ?? null,
    mass: (sum.mass || {}).g ?? null, verdict: sum.verdict || null, target: sum.target ?? null,
    snapPercent: sum.snap ? sum.snap.percent : null, burstBar: sum.burst ? sum.burst.bar : null,
    material: (sum.material || {}).name || null, params: params || null,
  };
}

function fmtMaxLoad(m, unit) {
  if (!m) return '-';
  if (m.kind === 'force') return fmtForce(m.N, unit);
  if (m.kind === 'pressure') return fmtPressure(m.MPa);
  return `${sig3(m.Nmm / 1000)} N*m`;
}
const loadNum = (m) => (m ? (m.kind === 'force' ? m.N : m.kind === 'pressure' ? m.MPa : m.Nmm) : null);

export function currentParams(app) {
  const p = (app.payload && app.payload.params) || {};
  const out = {};
  for (const [k, v] of Object.entries(p)) if (typeof v === 'number' && Number.isFinite(v)) out[k] = +v.toPrecision(6);
  return out;
}

// ------------------------------------------------------------------------------------------------ sweep chart (SVG)
export function pointValue(pt, metric) {
  if (pt.error) return null;
  if (metric === 'maxLoad') { const m = pt.maxLoad || {}; return m.N ?? (m.pressure ? m.pressure.MPa : m.torque ? m.torque.Nmm : null); }
  if (metric === 'deflection') return pt.deflection;
  return pt.sf;
}

export function sweepSvg(sw, metric = 'sf') {
  const W = 300, H = 150, L = 38, R = 8, T = 10, B = 26;
  const pts = (sw.points || []).filter((p) => !p.error && pointValue(p, metric) != null && Number.isFinite(pointValue(p, metric)));
  if (pts.length < 2) return '<div class="sm-none">No points to plot</div>';
  const xs = pts.map((p) => p.value), ys = pts.map((p) => pointValue(p, metric));
  let x0 = Math.min(...xs), x1 = Math.max(...xs), y0 = Math.min(...ys), y1 = Math.max(...ys);
  const target = metric === 'sf' && sw.target ? sw.target : null;
  if (target != null) { y0 = Math.min(y0, target); y1 = Math.max(y1, target); }
  if (metric !== 'sf') y0 = Math.min(y0, 0);
  if (y1 === y0) y1 = y0 + 1;
  const pad = (y1 - y0) * 0.06; y1 += pad; if (metric === 'sf' || y0 !== 0) y0 -= pad;
  const X = (v) => L + ((v - x0) / (x1 - x0 || 1)) * (W - L - R), Y = (v) => H - B - ((v - y0) / (y1 - y0)) * (H - B - T);
  const line = pts.map((p, i) => `${i ? 'L' : 'M'}${X(p.value).toFixed(1)},${Y(pointValue(p, metric)).toFixed(1)}`).join('');
  const th = sw.threshold && metric === 'sf' ? sw.threshold : null;
  const ticks = [0, 0.5, 1].map((f) => y0 + (y1 - y0) * f);
  const xt = [0, 0.5, 1].map((f) => x0 + (x1 - x0) * f);
  return `<svg class="sm-chart" viewBox="0 0 ${W} ${H}" data-n="${pts.length}" data-metric="${metric}">
    <rect x="${L}" y="${T}" width="${W - L - R}" height="${H - B - T}" fill="none" stroke="#3a4048"/>
    ${ticks.map((v) => `<line x1="${L}" x2="${W - R}" y1="${Y(v).toFixed(1)}" y2="${Y(v).toFixed(1)}" stroke="#2c3138"/><text x="${L - 4}" y="${(Y(v) + 3).toFixed(1)}" text-anchor="end" font-size="9" fill="#9aa3ad">${sig3(v)}</text>`).join('')}
    ${xt.map((v) => `<text x="${X(v).toFixed(1)}" y="${H - B + 12}" text-anchor="middle" font-size="9" fill="#9aa3ad">${sig3(v)}</text>`).join('')}
    <text x="${(L + W - R) / 2}" y="${H - 3}" text-anchor="middle" font-size="10" fill="#c3cad2">${esc(sw.param)}</text>
    ${target != null ? `<line class="sm-ch-target" x1="${L}" x2="${W - R}" y1="${Y(target).toFixed(1)}" y2="${Y(target).toFixed(1)}" stroke="#e6b74a" stroke-dasharray="4 3"/><text x="${W - R - 2}" y="${(Y(target) - 3).toFixed(1)}" text-anchor="end" font-size="9" fill="#e6b74a">target ${sig3(target)}</text>` : ''}
    ${th ? `<line class="sm-ch-th" x1="${X(th.value).toFixed(1)}" x2="${X(th.value).toFixed(1)}" y1="${T}" y2="${H - B}" stroke="#4cc38a"/>` : ''}
    <path d="${line}" fill="none" stroke="#5a96e6" stroke-width="1.8"/>
    ${pts.map((p) => `<circle${p.check ? ' class="sm-ch-check"' : ''} cx="${X(p.value).toFixed(1)}" cy="${Y(pointValue(p, metric)).toFixed(1)}" r="${p.check ? 3.2 : 2.6}" fill="${p.check ? '#1b1f24' : '#5a96e6'}" stroke="#5a96e6" stroke-width="${p.check ? 1.5 : 0}"><title>${esc(sw.param)} ${sig3(p.value)}: ${esc(metric === 'sf' ? 'safety ' + fmtSF(p.sf) : sig3(pointValue(p, metric)))}</title></circle>`).join('')}
  </svg>`;
}

// the value "Use this value" writes: rounded to 0.01 on the safe side (up for a smallest value, down for a largest one)
export function useValue(th) {
  if (!th) return null;
  const q = 100;
  return th.direction === 'max' ? Math.floor(th.value * q) / q : Math.ceil(th.value * q - 1e-9) / q;
}

export function sweepPanelHtml(sm, s) {
  const sws = s.sweeps || [];
  if (!sws.length) return '';
  const sw = sws[0];
  const metric = sm.sweepMetric || sw.metric || 'sf';
  const th = sw.threshold, uv = useValue(th);
  const cur = sm.project.parameters && sm.project.parameters[sw.param];
  const del = sw.points.filter((p) => p.error).length;
  return `<div class="sm-sweep" data-sweep="${esc(sw.id)}">
    <div class="sm-sweep-h"><b>${esc(sw.param)}</b> ${sig3(sw.from)} to ${sig3(sw.to)} (${sw.steps} steps${sw.points.some((p) => p.check) ? ' + check runs' : ''}, ${esc(sw.level || 'draft')})
      <button class="sm-x" data-a="sweep-del" title="Remove this sweep">×</button></div>
    <div class="sm-maps sm-sweepmaps">${SWEEP_METRICS.map(([k, l]) => `<button class="${k === metric ? 'on' : ''}" data-sweepmetric="${k}">${l}</button>`).join('')}</div>
    ${sweepSvg(sw, metric)}
    <div class="sm-sweep-text">${esc(sw.text || '')}</div>
    ${del ? `<div class="sm-warn">${del} step${del === 1 ? '' : 's'} could not be solved (${esc(sw.points.find((p) => p.error).error).slice(0, 120)})</div>` : ''}
    ${uv != null && cur ? `<button class="btn primary sm-useval" data-a="sweep-use">Use this value: ${esc(sw.param)} = ${sig3(uv)}</button>` : ''}
    ${sws.length > 1 ? `<div class="sm-est">${sws.length - 1} older sweep${sws.length > 2 ? 's' : ''} kept in the file</div>` : ''}
  </div>`;
}

/** Sweep dialog + run. Stores the finished sweep in the load case (one undo step). */
export async function openSweep(sm) {
  const app = sm.app, s = sm.sim();
  if (!s) return;
  if (sm.job) { app.toast('A check is already running'); return; }
  const params = Object.entries(sm.project.parameters || {});
  if (!params.length) { app.toast('The model has no parameters to sweep: add one in the Parameters dialog (e.g. wall = 2)', 'err'); return; }
  const last = (s.sweeps || [])[0];
  const pname = (last && sm.project.parameters[last.param] ? last.param : null) || params[0][0];
  const val = (n) => { const v = (app.payload && app.payload.params || {})[n]; return typeof v === 'number' ? v : parseFloat((sm.project.parameters[n] || {}).expr); };
  const body = document.createElement('div');
  body.className = 'sim-setup sim-sweepdlg';
  const v0 = val(pname);
  body.innerHTML = `
    <div class="ps-row"><label>Parameter</label><select data-k="param">${params.map(([n, p]) => `<option value="${esc(n)}"${n === pname ? ' selected' : ''}>${esc(n)}${p.comment ? ` (${esc(p.comment)})` : ''}</option>`).join('')}</select></div>
    <div class="ps-row"><label>From</label><input data-k="from" type="text" value="${esc(last && last.param === pname ? last.from : Number.isFinite(v0) ? +(v0 * 0.5).toPrecision(3) : 1)}"></div>
    <div class="ps-row"><label>To</label><input data-k="to" type="text" value="${esc(last && last.param === pname ? last.to : Number.isFinite(v0) ? +(v0 * 1.5).toPrecision(3) : 2)}"></div>
    <div class="ps-row"><label>Steps</label><input data-k="steps" type="text" value="${esc(last ? last.steps : 6)}"></div>
    <div class="ps-row"><label>Mesh</label><select data-k="level">${LEVELS.map(([v, l]) => `<option value="${v}"${v === ((last && last.level) || 'draft') ? ' selected' : ''}>${l}</option>`).join('')}</select></div>
    <div class="ps-row"><label></label><label class="sm-showl"><input data-k="confirm" type="checkbox" checked> Check the answer with one more run</label></div>
    <div class="dlg-note">The load case runs once per step on a copy of the model: the parameter itself is not changed. A coarse mesh (Draft) is fast but its results jump a little from step to step.</div>
    <div class="sweep-run hidden"><progress max="1" value="0" style="width:100%"></progress><div class="sweep-msg"></div></div>`;
  const q = (k) => body.querySelector(`[data-k="${k}"]`);
  body.querySelectorAll('input').forEach((x) => x.addEventListener('keydown', (e) => e.stopPropagation()));
  q('param').onchange = () => { const v = val(q('param').value); if (Number.isFinite(v)) { q('from').value = +(v * 0.5).toPrecision(3); q('to').value = +(v * 1.5).toPrecision(3); } };
  let state = { running: false, job: null, cancel: false };
  const wrap = document.querySelector('#modal-wrap');
  const run = async () => {
    const from = parseFloat(q('from').value), to = parseFloat(q('to').value), steps = parseInt(q('steps').value, 10);
    if (!Number.isFinite(from) || !Number.isFinite(to) || from === to) { app.toast('Enter two different numbers for From and To', 'err'); return false; }
    if (!(steps >= 2 && steps <= 40)) { app.toast('Steps: 2 to 40', 'err'); return false; }
    if (state.running) return false;
    state.running = true;
    const param = q('param').value, level = q('level').value, confirm = q('confirm').checked;
    body.querySelectorAll('.ps-row, .dlg-note').forEach((e) => e.classList.add('hidden'));
    const pr = body.querySelector('.sweep-run'); pr.classList.remove('hidden');
    const bar = pr.querySelector('progress'), msg = pr.querySelector('.sweep-msg');
    msg.textContent = 'Starting…';
    sm.job = { simId: s.id, id: null, progress: 0, message: 'Sweep', sweep: true };
    sm._renderPanel();
    try {
      let st = await api.post('/api/sim/sweep', { project: sm.project, sim: s.id, param, vfrom: from, vto: to, steps, level, confirm, metric: 'sf' });
      state.job = st.id;
      if (state.cancel) api.post('/api/sim/cancel', { id: st.id }).catch(() => {});
      while (st.status === 'queued' || st.status === 'running') {
        bar.value = st.progress || 0;
        msg.textContent = `${st.message || 'Working'}${st.points ? ` (${st.points.length} of ${st.steps} done)` : ''}`;
        await sleep(250);
        st = await api.get(`/api/sim/status?id=${encodeURIComponent(st.id)}&surface=false`);
      }
      if (st.status === 'done') {
        const r = st.result;
        const sw = { id: sm._newId('sw', s.sweeps || []), param, from, to, steps, level, metric: 'sf', date: new Date().toISOString().slice(0, 16), points: r.points, target: r.target, threshold: r.threshold, text: r.text };
        sm.edit1(() => { s.sweeps = [sw, ...(s.sweeps || [])].slice(0, MAX_SWEEPS); });
        app.toast(r.text, r.threshold ? 'ok' : '');
      } else if (st.status === 'cancelled') app.toast('Sweep cancelled');
      else app.toast('Sweep failed: ' + (st.error || st.message), 'err');
    } catch (e) {
      app.toast('Sweep failed: ' + e.message, 'err');
    } finally {
      sm.job = null; state.running = false;
      wrap.classList.add('hidden');
      sm.app.renderBrowser(); sm.redraw();
    }
    return false;
  };
  app.modal('Parameter sweep', body, [
    ['Cancel', () => { if (state.running) { state.cancel = true; if (state.job) api.post('/api/sim/cancel', { id: state.job }).catch(() => {}); return false; } return true; }],
    ['Run sweep', run, 'primary']]);
}

export function useSweepValue(sm) {
  const s = sm.sim(), sw = s && (s.sweeps || [])[0];
  if (!sw || !sw.threshold) return;
  const v = useValue(sw.threshold), app = sm.app;
  const prm = app.project.parameters && app.project.parameters[sw.param];
  if (!prm) { app.toast(`The parameter ${sw.param} no longer exists`, 'err'); return; }
  app.pushUndo();
  app.project.parameters[sw.param] = { ...prm, expr: String(v) };
  app.scheduleSave();
  app.rebuild();
  app.toast(`${sw.param} set to ${sig3(v)}: Ctrl+Z undoes it`, 'ok');
}

export function deleteSweep(sm) {
  const s = sm.sim(); if (!s || !(s.sweeps || []).length) return;
  sm.edit1(() => { s.sweeps = s.sweeps.slice(1); if (!s.sweeps.length) delete s.sweeps; });
}

// ------------------------------------------------------------------------------------------------ report
export async function downloadReport(sm) {
  const s = sm.sim(); if (!s) return;
  const app = sm.app;
  const btn = document.querySelector('#sim-panel [data-a=report]');
  if (btn) { btn.disabled = true; btn.textContent = 'Writing report…'; }
  try {
    const rec = sm.results[s.id];
    const field = rec && rec.res && rec.res.summary && rec.res.summary.snap ? 'strain' : sm.map;
    const res = await fetch('/api/sim/report', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ project: sm.project, sim: s.id, field: ['vm', 'sf', 'dispMag', 'layer', 'strain'].includes(field) ? field : null, level: (s.mesh && s.mesh.level) || null }) });
    if (!res.ok) { let m = res.statusText; try { m = (await res.json()).error || m; } catch { /* */ } throw new Error(m); }
    const blob = await res.blob();
    const cd = res.headers.get('Content-Disposition') || '', m = cd.match(/filename="([^"]+)"/);
    const a = document.createElement('a'); a.href = URL.createObjectURL(blob); a.download = m ? m[1] : 'strength check.pdf'; a.click();
    app.lastSimReport = { name: m ? m[1] : null, size: blob.size, saved: res.headers.get('X-Saved-Path') };
    app.toast(`Report saved (${res.headers.get('X-Saved-Path') || m && m[1]})`, 'ok');
  } catch (e) {
    app.toast('Report failed: ' + e.message, 'err');
  } finally {
    if (btn) { btn.disabled = false; btn.textContent = 'Report (PDF)'; }
  }
}

// ------------------------------------------------------------------------------------------------ reference + compare
export function keepReference(sm) {
  const s = sm.sim(), rec = s && sm.results[s.id];
  if (!rec || !rec.res || !rec.res.summary) { sm.app.toast('Run the check first'); return; }
  const n = ((s.snapshots || []).reduce((m, x) => Math.max(m, +String(x.id).replace(/\D/g, '') || 0), 0)) + 1;
  const d = new Date();
  const snap = { id: 'r' + n, label: `Reference ${n} (${String(d.getHours()).padStart(2, '0')}:${String(d.getMinutes()).padStart(2, '0')})`, date: d.toISOString().slice(0, 16),
    metrics: metricsOf(rec.res.summary, sm._runParams && sm._runParams[s.id] || currentParams(sm.app)) };
  sm.edit1(() => { s.snapshots = [...(s.snapshots || []), snap].slice(-MAX_SNAPS); });
  sm.app.toast(`Result kept as "${snap.label}": change the design, run again, then Compare`, 'ok');
}

function sources(sm) {
  const out = [];
  for (const s of sm.sims()) {
    const rec = sm.results[s.id];
    if (rec && rec.res && rec.res.summary) out.push({ key: `sim:${s.id}`, label: `${s.name || s.id} (current result${sm.stale(s.id) ? ', out of date' : ''})`, m: metricsOf(rec.res.summary, sm._runParams && sm._runParams[s.id] || currentParams(sm.app)) });
  }
  for (const s of sm.sims()) for (const k of s.snapshots || []) out.push({ key: `snap:${s.id}:${k.id}`, label: `${s.name || s.id}: ${k.label}`, m: k.metrics });
  return out;
}

const ROWS = [
  { k: 'maxLoad', label: 'Max load', better: 1, val: (m) => loadNum(m.maxLoad), fmt: (m, u) => fmtMaxLoad(m.maxLoad, u) },
  { k: 'sf', label: 'Safety factor', better: 1, val: (m) => m.sf, fmt: (m) => (m.sf == null ? 'very high' : fmtSF(m.sf)) },
  { k: 'deflection', label: 'Deflection', better: -1, val: (m) => m.deflection, fmt: (m) => (m.deflection == null ? '-' : `${sig3(m.deflection)} mm`) },
  { k: 'mass', label: 'Mass (solid)', better: -1, val: (m) => m.mass, fmt: (m) => (m.mass == null ? '-' : `${sig3(m.mass)} g`) },
  { k: 'weakest', label: 'Weakest spot', better: 0, val: () => null, fmt: (m, u, f) => esc(m.weakest ? faceLabel(m.weakest, f) : '-') },
];

export function compareTable(a, b, unit, features) {
  const rows = [...ROWS];
  if (a.snapPercent != null || b.snapPercent != null) rows.splice(2, 0, { k: 'snap', label: 'Snap strain (of allowed)', better: -1, val: (m) => m.snapPercent, fmt: (m) => (m.snapPercent == null ? '-' : `${sig3(m.snapPercent)} %`) });
  if (a.burstBar != null || b.burstBar != null) rows.splice(1, 0, { k: 'burst', label: 'Burst pressure', better: 1, val: (m) => m.burstBar, fmt: (m) => (m.burstBar == null ? '-' : `${sig3(m.burstBar)} bar`) });
  const diffs = Object.keys({ ...(a.params || {}), ...(b.params || {}) }).filter((k) => (a.params || {})[k] !== (b.params || {})[k]).slice(0, 5);
  const cell = (m, win) => `<td class="${win ? 'better' : ''}">`;
  const body = rows.map((r) => {
    const va = r.val(a), vb = r.val(b);
    let wa = false, wb = false;
    if (r.better && va != null && vb != null && Math.abs(va - vb) > 0.005 * Math.max(Math.abs(va), Math.abs(vb), 1e-12)) { wa = (va - vb) * r.better > 0; wb = !wa; }
    return `<tr data-k="${r.k}"><th>${r.label}</th>${cell(a, wa)}${r.fmt(a, unit, features)}</td>${cell(b, wb)}${r.fmt(b, unit, features)}</td></tr>`;
  }).join('');
  const dp = diffs.length ? `<tr data-k="params"><th>Parameters that differ</th><td>${diffs.map((k) => `${esc(k)} ${sig3((a.params || {})[k] ?? NaN)}`).join(', ')}</td><td>${diffs.map((k) => `${esc(k)} ${sig3((b.params || {})[k] ?? NaN)}`).join(', ')}</td></tr>` : '';
  return `<table class="sm-cmp"><tbody>${body}${dp}</tbody></table>`;
}

export async function openCompare(sm) {
  const app = sm.app, s = sm.sim(); if (!s) return;
  await Promise.all(sm.sims().map((x) => sm._peek(x.id)));
  const src = sources(sm);
  if (src.length < 2) { app.toast('Compare needs two results: run another load case, or use "Keep as reference", change the design and run again'); return; }
  const cur = `sim:${s.id}`;
  const keep = (s.compare && src.some((x) => x.key === s.compare.a) && src.some((x) => x.key === s.compare.b)) ? s.compare : null;
  const refSnap = (s.snapshots || []).slice(-1)[0];
  let A = keep ? keep.a : cur;
  let B = keep ? keep.b : refSnap ? `snap:${s.id}:${refSnap.id}` : (src.find((x) => x.key !== cur) || src[1]).key;
  const body = document.createElement('div');
  body.className = 'sim-setup sim-compare';
  const draw = () => {
    const a = src.find((x) => x.key === A), b = src.find((x) => x.key === B);
    const opt = (sel) => src.map((x) => `<option value="${esc(x.key)}"${x.key === sel ? ' selected' : ''}>${esc(x.label)}</option>`).join('');
    body.innerHTML = `<div class="cmp-pick"><select data-k="a">${opt(A)}</select><select data-k="b">${opt(B)}</select></div>
      ${a && b ? compareTable(a.m, b.m, sm.unit(), sm.project.features) : ''}
      <div class="dlg-note">Green marks the better value. Kept references stay in the load case; "current result" is the result shown in the panel.</div>`;
    body.querySelector('[data-k=a]').onchange = (e) => { A = e.target.value; draw(); };
    body.querySelector('[data-k=b]').onchange = (e) => { B = e.target.value; draw(); };
  };
  draw();
  app.modal('Compare', body, [['Close', () => {
    if (!s.compare || s.compare.a !== A || s.compare.b !== B) sm.edit1(() => { s.compare = { a: A, b: B }; });
    return true;
  }, 'primary']]);
}
