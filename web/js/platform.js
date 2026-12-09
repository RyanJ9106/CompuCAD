// Platform differences (macOS vs Windows / Linux) in one place, so the app behaves the same on both.
//  - Mac: Cmd is the shortcut / multi-select modifier, Ctrl+click is a right-click, the "delete" key reports Backspace,
//    shortcut labels use the Mac symbols.
//  - Navigation: 'mouse' (wheel zooms, right-drag orbits, middle-drag pans) or 'trackpad' (the usual trackpad scheme:
//    two-finger swipe pans, Shift + swipe orbits, pinch zooms). Pref `nav`: 'auto' (default: trackpad on a Mac) | 'mouse' | 'trackpad'.

const plat = (navigator.userAgentData && navigator.userAgentData.platform) || navigator.platform || navigator.userAgent || '';
export const IS_MAC = /mac|iphone|ipad/i.test(plat);

/** Shift, or the platform's multi-select modifier (Cmd on a Mac, Ctrl elsewhere). */
export const isMultiSelect = (e) => !!(e.shiftKey || (IS_MAC ? e.metaKey : e.ctrlKey));

/** Ctrl+click on a Mac is a right-click. */
export const isMacCtrlClick = (e) => IS_MAC && e.button === 0 && e.ctrlKey && !e.metaKey;

/** Either Delete key (a Mac keyboard's "delete" reports Backspace). */
export const isDeleteKey = (e) => e.key === 'Delete' || e.key === 'Backspace';

/** Held while drawing in a sketch: suspends snapping and inference (Ctrl, Cmd on a Mac). */
export const isSnapSuspend = (e) => !!(e && (IS_MAC ? e.metaKey : e.ctrlKey));

/** The navigation scheme in effect for the given prefs. */
export const navMode = (prefs) => {
  const v = prefs && prefs.nav;
  return v === 'mouse' || v === 'trackpad' ? v : (IS_MAC ? 'trackpad' : 'mouse');
};

/** Shortcut text for this platform: "Ctrl+Z" -> "⌘Z", "Ctrl+Shift+Z" -> "⇧⌘Z", "Del" -> "⌫" on a Mac. */
export function keyLabel(s) {
  if (!IS_MAC || !s) return s;
  return String(s)
    .replace(/Ctrl\+Shift\+/g, '⇧⌘')
    .replace(/Ctrl\+/g, '⌘')
    .replace(/Shift\+/g, '⇧')
    .replace(/\bAlt\+/g, '⌥')
    .replace(/\bDel\b/g, '⌫');
}

/** Rewrite title="..." tooltips under `root` for this platform (static HTML says Ctrl+…). */
export function localizeTitles(root = document) {
  if (!IS_MAC) return;
  root.querySelectorAll('[title]').forEach((el) => { el.title = keyLabel(el.title); });
}

if (IS_MAC) document.documentElement.classList.add('mac');
