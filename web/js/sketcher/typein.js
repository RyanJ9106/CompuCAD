// Sketcher part: type-in box, key handling, typed values while drawing. Mixed onto Sketcher.prototype by sketcher.js.


export class TypeinPart {
  // ------------------------------------------------------------- type-in box
  _typeinOpen(x, y, initial, cb, keepCaret) {
    const wrap = document.getElementById('typein'), inp = document.getElementById('typein-input');
    wrap.classList.remove('hidden');
    wrap.style.left = (x - 45) + 'px'; wrap.style.top = (y - 14) + 'px';
    inp.value = initial;
    inp.onblur = null;
    const done = (v) => { wrap.classList.add('hidden'); inp.onkeydown = null; inp.onblur = null; this._typeinCb = null; cb(v); };
    this._typeinCb = done;
    inp.onkeydown = (ev) => {
      ev.stopPropagation();
      if (ev.key === 'Enter') done(inp.value);
      else if (ev.key === 'Escape') done(null);
    };
    // focus after the current mouse event finishes (mousedown's default action would steal focus)
    setTimeout(() => {
      if (this._typeinCb !== done) return;
      inp.focus();
      if (keepCaret) inp.setSelectionRange(inp.value.length, inp.value.length); else inp.select();
      inp.onblur = () => { if (this._typeinCb === done) done(inp.value); };
    }, 30);
  }
  _typeinClose() {
    if (this._typeinCb) { const cb = this._typeinCb; this._typeinCb = null; document.getElementById('typein').classList.add('hidden'); void cb; }
    this._hudHide();
  }

  // typed value while drawing (called from app keydown)
  onKey(e) {
    if (!this.active) return false;
    if (this._modKey && this._modKey(e)) return true;   // Stage 4E tools (modify.js)
    if (e.key === 'Escape') {
      if (this._hudClear()) return true;  // typed heads-up values are cleared first
      if (['line', 'arc_tangent', 'spline'].includes(this.tool) && this.ts.pts.length) { this.cancelChain(); return true; }
      if (this.tool) { if (['sk_mirror', 'sk_pattern_rect', 'sk_pattern_circ', 'offset'].includes(this.tool)) this.sel = []; this.cancelTool(); this.render(); return true; }
      if (this.sel.length) { this.sel = []; this.render(); return true; }
      return false;
    }
    if (e.key === 'Enter' && this.tool) {
      if (this._hudLocks()) { this._hudEnter(); return true; }
      if (this.tool === 'spline') { this._finishSpline(); return true; }
      if (['sk_mirror', 'sk_pattern_rect', 'sk_pattern_circ'].includes(this.tool) && (this.ts.phase || 1) === 1) { this._advance(); return true; }
      if (this.tool === 'offset' && !this.ts.chain && this._selEntities().length) {
        this.ts.chain = this._buildChain(this._selEntities(), this._selEntities().length === 1);
        this.app.setHint(this._toolHint()); this.render(); return true;
      }
      return true;
    }
    if (this.tool === 'polygon' && (e.key === '+' || e.key === '=' || e.key === '-')) {
      this.polygonSides = Math.max(3, Math.min(64, this.polygonSides + (e.key === '-' ? -1 : 1)));
      this.app.setHint(this._toolHint()); this.renderPreview(); return true;
    }
    if ((e.key === 'Delete' || e.key === 'Backspace') && this.sel.length && !this.tool) { this.deleteSelection(); return true; }
    if (this.tool === 'dimension' && e.key === 'Tab' && this.ts && this.ts.items.length) {
      // circle / arc dimension: diameter <-> radius
      this.ts.dimAlt = !this.ts.dimAlt; if (e.preventDefault) e.preventDefault(); this.renderPreview(); return true;
    }
    if (this.tool && this._hudKey(e)) return true;  // heads-up dimension boxes (hud.js)
    if (this.tool && /^[0-9.]$/.test(e.key) && ['sk_fillet', 'offset'].includes(this.tool)) {
      if (this.tool === 'offset' && !this.ts.chain) return false;
      const cur = this.ts.cursor;
      const s = cur ? this.screenOf(cur.u, cur.v) : { x: 200, y: 200 };
      this._typeinOpen(s.x + 20, s.y + 20, e.key, (val) => { if (val !== null && val.trim()) this._applyTyped(val.trim()); }, true);
      e.preventDefault();
      return true;
    }
    if (!this.tool) {
      const keys = { l: 'line', r: 'rect', c: 'circle', a: 'arc', d: 'dimension', t: 'trim', p: 'project', x: 'construction', o: 'offset', e: 'extend', s: 'spline' };
      if (keys[e.key.toLowerCase()] && !e.ctrlKey && !e.metaKey) { this.setTool(keys[e.key.toLowerCase()]); return true; }
    }
    return false;
  }

  _applyTyped(val) {
    const ts = this.ts; const t = this.tool;
    const num = (s) => this.app.evalExpr(s);
    if (t === 'sk_fillet') { const r = num(val); if (r > 0) { this.app.prefs.sketchFilletR = r; this.app.toast(`Fillet radius ${r} mm`); } return; }
    if (t === 'offset') {
      const d = num(val); if (!(d > 0) || !ts.chain) return;
      const sgn = ts.cursor ? Math.sign(this._offsetDistAt([ts.cursor.u, ts.cursor.v])) || 1 : 1;
      this._commitOffset(sgn * d, val);
      return;
    }
    this.renderPreview();
  }
}
