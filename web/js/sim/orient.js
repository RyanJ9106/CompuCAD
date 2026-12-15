// "Try orientations" for the strength check (7B): runs a load case for the PRINT tab's candidate orientations of its body and
// lists the safety factor / max load of each, best first; clicking one writes print.bodies[id].rot (one undo step).
//
// Hook for the SIMULATE tab:   import { tryOrientations } from './orient.js';
//   button.onclick = () => tryOrientations(app, simId);        // simId = project.simulations[i].id
// A load case with print.layerDir "print" then follows the chosen orientation (the layer direction is the build Z of the
// body's print rotation). Backend: POST /api/sim/orient (same job protocol as /api/sim/run, poll /api/sim/status).
import { api } from '../api.js';

const esc = (s) => String(s ?? '').replace(/[&<>"]/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));
const LAYER_NAMES = (d) => {
  const ax = ['X', 'Y', 'Z'];
  const k = d.map(Math.abs).indexOf(Math.max(...d.map(Math.abs)));
  return Math.abs(d[k]) > 0.99 ? `layers normal to ${ax[k]}` : `layers tilted (${d.map((v) => v.toFixed(2)).join(', ')})`;
};

/** Write one option's rotation into the project's print block (one undo step). */
export function applyOrientation(app, printKey, rot) {
  app.pushUndo();
  const pb = (app.project.print = app.project.print || {});
  pb.bodies = pb.bodies || {};
  pb.bodies[printKey] = { ...(pb.bodies[printKey] || {}), rot };
  app.scheduleSave();
  if (app.print && app.print.active) app.print.refresh(true);
}

/** Run the orientations and show the list in a modal. Resolves with the result (or null on error / cancel). */
export async function tryOrientations(app, simId, { level } = {}) {
  const body = document.createElement('div');
  body.innerHTML = '<div class="orient-status">Starting…</div><progress max="1" value="0" style="width:100%"></progress><div class="orient-list"></div>';
  const status = body.querySelector('.orient-status');
  const bar = body.querySelector('progress');
  const list = body.querySelector('.orient-list');
  let job = null;
  let result = null;
  let closed = false;
  app.modal('Try print orientations', body, [['Close', () => { closed = true; if (job && !result) api.post('/api/sim/cancel', { id: job }).catch(() => {}); return true; }]]);
  try {
    let st = await api.post('/api/sim/orient', { project: app.project, sim: simId, level: level || null });
    job = st.id;
    while (!closed && st.status !== 'done') {
      if (st.status === 'error' || st.status === 'cancelled') throw new Error(st.error || st.message);
      status.textContent = st.message || 'Working…';
      bar.value = st.progress || 0;
      await new Promise((r) => setTimeout(r, 300));
      st = await api.get('/api/sim/status?id=' + job + '&surface=false');
    }
    if (closed) return null;
    result = st.result;
    bar.remove();
    status.innerHTML = esc(result.summary.text) + ' <span style="opacity:.7">(estimate)</span>';
    for (const o of result.options) {
      const row = document.createElement('div');
      row.className = 'orient-row';
      row.style.cssText = 'padding:6px 8px;margin:3px 0;border:1px solid #555;border-radius:4px;cursor:pointer;display:flex;gap:10px;align-items:baseline';
      const sf = o.sf == null ? 'no limit' : 'safety ' + (+o.sf).toPrecision(2);
      row.innerHTML = `<b>#${o.rank + 1}</b><span>${esc(LAYER_NAMES(o.layer))}</span><span>${sf}${o.mode === 'across layers' ? ' (layer adhesion)' : ''}</span>`
        + `<span>${esc((o.maxLoad && o.maxLoad.text) ? 'holds ' + o.maxLoad.text : '')}</span><span style="opacity:.7">${o.support > 1 ? 'needs support' : 'no support'}${o.fits ? '' : ', does not fit the bed'}${o.current ? ', current' : ''}</span>`;
      row.title = 'Use this print orientation';
      row.onclick = () => {
        applyOrientation(app, result.printKey, o.rot);
        app.toast('Print orientation set' + (o.rank === 0 ? ' (best)' : ''), 'ok');
        document.querySelector('#modal-wrap').classList.add('hidden');
      };
      list.appendChild(row);
    }
    return result;
  } catch (e) {
    if (!closed) status.textContent = 'Failed: ' + e.message;
    bar && bar.remove();
    return null;
  }
}
