// Thin client for the Python backend.
async function req(method, url, body) {
  const res = await fetch(url, {
    method,
    headers: body ? { 'Content-Type': 'application/json' } : {},
    body: body ? JSON.stringify(body) : undefined,
  });
  if (!res.ok) {
    let msg = res.statusText;
    try { const j = await res.json(); msg = j.error || j.detail || msg; } catch { /* ignore */ }
    throw new Error(msg);
  }
  return res;
}

export const api = {
  async post(url, body) { return (await req('POST', url, body)).json(); },
  async get(url) { return (await req('GET', url)).json(); },
  async projects() { return (await req('GET', '/api/projects')).json(); },
  async load(path) { return (await req('GET', '/api/project' + (path ? '?path=' + encodeURIComponent(path) : ''))).json(); },
  async save(path, project) { return (await req('PUT', '/api/project', { path, project })).json(); },
  async create(name) { return (await req('POST', '/api/project/new', { name })).json(); },
  async rebuild(project, have, upto, preview) { return (await req('POST', '/api/rebuild', { project, have, upto, preview })).json(); },
  async solve(feature, parameters, plane, drag) { return (await req('POST', '/api/solve', { feature, parameters, plane, drag })).json(); },
  // Stage 4C: would the constraints `ids` (already in feature.constraints) over-constrain it? -> {check: {id: ok|redundant|conflict}}
  async checkConstraints(feature, parameters, ids) { return (await req('POST', '/api/solve', { feature, parameters, check: ids })).json(); },
  async exportFile(project, format, bodies, tolerance, angular, name, split) {
    const res = await req('POST', '/api/export', { project, format, bodies, tolerance, angular, name, split: split || null });
    const blob = await res.blob();
    const cd = res.headers.get('Content-Disposition') || '';
    const m = cd.match(/filename="([^"]+)"/);
    return { blob, filename: m ? m[1] : 'export.' + format, saved: res.headers.get('X-Saved-Path') };
  },
};

// 8C: a mesh is decoded once (decodedMesh) and the typed arrays are what the viewer's mesh cache keeps;
// decodeF32 / decodeU32 pass already decoded arrays through.
export function decodedMesh(m) {
  if (!m || m._dec) return m;
  const o = { ...m, _dec: true };
  if (typeof m.pos === 'string') o.pos = decodeF32(m.pos);
  if (typeof m.nrm === 'string') o.nrm = decodeF32(m.nrm);
  if (typeof m.idx === 'string') o.idx = decodeU32(m.idx);
  if (typeof m.edgePos === 'string') o.edgePos = decodeF32(m.edgePos);
  o.bytes = (o.pos ? o.pos.byteLength : 0) + (o.nrm ? o.nrm.byteLength : 0) + (o.idx ? o.idx.byteLength : 0) + (o.edgePos ? o.edgePos.byteLength : 0);
  return o;
}

export function decodeF32(b64) {
  if (typeof b64 !== 'string') return b64;
  const bin = atob(b64); const buf = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
  return new Float32Array(buf.buffer);
}
export function decodeU32(b64) {
  if (typeof b64 !== 'string') return b64;
  const bin = atob(b64); const buf = new Uint8Array(bin.length);
  for (let i = 0; i < bin.length; i++) buf[i] = bin.charCodeAt(i);
  return new Uint32Array(buf.buffer);
}

export function connectLive(onMessage, onState) {
  let ws;
  const open = () => {
    ws = new WebSocket(`${location.protocol === 'https:' ? 'wss' : 'ws'}://${location.host}/ws`);
    ws.onopen = () => onState(true);
    ws.onclose = () => { onState(false); setTimeout(open, 1500); };
    ws.onmessage = (ev) => { try { onMessage(JSON.parse(ev.data), ws); } catch (e) { console.error(e); } };
  };
  open();
  return { send: (m) => ws && ws.readyState === 1 && ws.send(JSON.stringify(m)) };
}
