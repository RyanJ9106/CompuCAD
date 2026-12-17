// Pointer / wheel event wiring for the 3D canvas. Mixed into Viewer.
//
// Navigation (see platform.js; `this.navMode()` is set by the app from the prefs, default 'mouse'):
//  - always:   right-drag (or Ctrl+click-drag on a Mac) orbits, middle-drag pans, Shift+middle-drag orbits,
//              Alt/Option+left-drag orbits, Alt/Option+Shift+left-drag pans (one-button mice / trackpad clicks),
//              pinch (Ctrl+wheel in Chrome/Edge/Firefox, gesture events in Safari) zooms at the cursor.
//  - 'mouse':  the wheel zooms at the cursor.
//  - 'trackpad': two-finger swipe pans, Shift+swipe orbits.
import { isMacCtrlClick } from '../platform.js';

export class EventsPart {
  // ---------------------------------------------------------------- events
  _setupEvents() {
    const c = this.canvas;
    let drag = null;
    c.addEventListener('contextmenu', (e) => e.preventDefault());
    c.addEventListener('pointerdown', (e) => {
      c.setPointerCapture(e.pointerId);
      // Mac Ctrl+click behaves as a right button (orbit drag / context menu); Alt+left-drag navigates
      let button = e.button;
      if (isMacCtrlClick(e)) button = 2;
      else if (e.button === 0 && e.altKey) button = e.shiftKey ? 'pan' : 'orbit';
      drag = { x: e.clientX, y: e.clientY, button, shift: e.shiftKey, moved: false, consumed: false };
      if (button === 0 && this.manip && this._manipHit(e)) { drag.manip = true; this._manipBegin(e); return; }
      if (button === 0 && this.onPointer) {
        drag.consumed = this.onPointer('down', e, this.ndc(e)) === true;
      }
    });
    c.addEventListener('pointermove', (e) => {
      if (drag) {
        const dx = e.clientX - drag.x, dy = e.clientY - drag.y;
        if (Math.abs(dx) + Math.abs(dy) > 3) drag.moved = true;
        if (drag.manip) { if (drag.moved) this._manipMove(e); return; }
        if (drag.button === 2 || drag.button === 'orbit' || (drag.button === 1 && (drag.shift || e.shiftKey))) {
          if (drag.moved) { this.orbit(dx, dy); drag.x = e.clientX; drag.y = e.clientY; }
          return;
        }
        if (drag.button === 1 || drag.button === 'pan') { this.pan(dx, dy); drag.x = e.clientX; drag.y = e.clientY; return; }
        if (drag.button === 0 && drag.consumed) { this.onPointer && this.onPointer('drag', e, this.ndc(e)); return; }
      }
      if (this.onPointer && this.onPointer('move', e, this.ndc(e)) === true) return;
      if (this.manip) { const over = this._manipHit(e); if (over !== this._manipOver) { this._manipOver = over; this._manipColor(); c.style.cursor = over ? 'grab' : ''; } if (over) return; }
      this._hoverQueue(e);
    });
    c.addEventListener('pointerup', (e) => {
      if (!drag) return;
      const d = drag; drag = null;
      if (d.manip) { this._manipEnd(); return; }
      if (d.button === 0) {
        if (d.consumed) { this.onPointer && this.onPointer('up', e, this.ndc(e)); return; }
        if (!d.moved) { const hit = this.pickAt(e); this.onPick && this.onPick(hit, e); }
      } else if (d.button === 2 && !d.moved) {
        this.onContext && this.onContext(this.pickAt(e), e);
      }
    });
    c.addEventListener('dblclick', (e) => { this.onPointer && this.onPointer('dblclick', e, this.ndc(e)); });
    c.addEventListener('wheel', (e) => {
      e.preventDefault();
      // line / page deltas (some mice, Firefox) -> pixels
      const k = e.deltaMode === 1 ? 33 : e.deltaMode === 2 ? this.height : 1;
      const dx = e.deltaX * k, dy = e.deltaY * k;
      if (e.ctrlKey) { this.zoomAt(e, Math.exp(dy * 0.01)); return; }   // pinch (or Ctrl+wheel)
      if ((this.navMode ? this.navMode() : 'mouse') === 'trackpad') {
        if (e.shiftKey) this.orbit(-dx, -dy);
        else this.pan(-dx, -dy);
        return;
      }
      this.zoomAt(e, Math.pow(1.0015, dy));
    }, { passive: false });
    // Safari reports trackpad pinches as gesture events instead of Ctrl+wheel
    let gScale = 1;
    c.addEventListener('gesturestart', (e) => { e.preventDefault(); gScale = 1; });
    c.addEventListener('gesturechange', (e) => {
      e.preventDefault();
      if (!(e.scale > 0)) return;
      this.zoomAt(e, gScale / e.scale);
      gScale = e.scale;
    });
    c.addEventListener('gestureend', (e) => e.preventDefault());
  }

  // Hover picking runs at most once per frame, with the latest pointer position (8C).
  _hoverQueue(e) {
    this._hoverEv = e;
    if (this._hoverRaf) return;
    this._hoverRaf = requestAnimationFrame(() => {
      this._hoverRaf = 0;
      const ev = this._hoverEv; this._hoverEv = null;
      if (ev) this._hover(ev);
    });
  }

  /** Zoom by factor f (> 1 = out) about the model point under the cursor of event e. */
  zoomAt(e, f) {
    if (!(f > 0) || !isFinite(f)) return;
    const p = this.cursorWorld(e);
    this.target.lerp(p, 1 - f);
    this.dist *= f;
    this.applyCamera();
  }
}
