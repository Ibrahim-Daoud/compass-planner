// ui.js: small DOM helpers used by every view.
// Rule: never put API data into innerHTML. Build nodes with h(); strings become text nodes.

import { relative, dueState, now as nowStr } from './dates.js';
import { isInProgress, inProgressLabel } from './examkit.js';
import { store } from './store.js';
import { words, roleReason } from './rolekit.js';

// ---------------------------------------------------------------------------
// Element builder
// ---------------------------------------------------------------------------

const PROP_ATTRS = new Set(['value', 'checked', 'selected', 'indeterminate', 'muted']);

function flatten(children, out = []) {
  for (const c of children) {
    if (c === null || c === undefined || c === false || c === true) continue;
    if (Array.isArray(c)) flatten(c, out);
    else if (c instanceof Node) out.push(c);
    else out.push(document.createTextNode(String(c)));
  }
  return out;
}

function classString(v) {
  if (!v) return '';
  if (typeof v === 'string') return v;
  if (Array.isArray(v)) return v.map(classString).filter(Boolean).join(' ');
  if (typeof v === 'object') return Object.keys(v).filter((k) => v[k]).join(' ');
  return '';
}

/**
 * True for a link Compass may put on the page: web (http, https) or relative (#/..., /api/...). Anything else,
 * javascript: above all, would run or read in the app's own origin. Parsed the way the browser parses it, so
 * spaces, tabs, line breaks and capitals cannot hide the scheme.
 */
export function safeHref(value) {
  try {
    const { protocol } = new URL(String(value), 'http://compass.invalid/');
    return protocol === 'http:' || protocol === 'https:';
  } catch {
    return false;
  }
}

function applyAttrs(el, attrs) {
  for (const [key, val] of Object.entries(attrs)) {
    if (val === undefined || val === null || val === false) continue;
    if (key === 'href' && !safeHref(val)) continue;
    if (key === 'class' || key === 'className') {
      const cls = classString(val);
      if (cls) el.classList.add(...cls.split(/\s+/).filter(Boolean));
    } else if (key === 'style') {
      if (typeof val === 'string') el.style.cssText = val;
      else for (const [p, v] of Object.entries(val)) {
        if (v === undefined || v === null) continue;
        if (p.startsWith('--')) el.style.setProperty(p, v);
        else el.style[p] = v;
      }
    } else if (key === 'dataset') {
      for (const [d, v] of Object.entries(val)) if (v !== undefined && v !== null) el.dataset[d] = v;
    } else if (key === 'ref') {
      val(el);
    } else if (key === 'text') {
      el.textContent = String(val);
    } else if (key.startsWith('on') && typeof val === 'function') {
      el.addEventListener(key.slice(2).toLowerCase(), val);
    } else if (PROP_ATTRS.has(key)) {
      el[key] = val;
    } else if (val === true) {
      el.setAttribute(key, '');
    } else {
      el.setAttribute(key, String(val));
    }
  }
}

/**
 * h('div.card.stack', { id: 'x', onClick: fn }, 'text', otherNode, [more])
 * Tag may carry classes and an id: 'section#today.card'. attrs is optional.
 */
export function h(tag, attrs, ...children) {
  const m = /^([a-z0-9-]+)?((?:[.#][\w-]+)*)$/i.exec(tag);
  const name = (m && m[1]) || 'div';
  const el = document.createElement(name);
  if (m && m[2]) {
    for (const part of m[2].match(/[.#][\w-]+/g) || []) {
      if (part[0] === '.') el.classList.add(part.slice(1));
      else el.id = part.slice(1);
    }
  }
  // Anything that is not a plain attrs object is the first child. Checked without
  // a truthiness test so a numeric 0 (e.g. "0 absences") is still rendered.
  if (attrs !== null && attrs !== undefined && (typeof attrs !== 'object' || attrs instanceof Node || Array.isArray(attrs))) {
    children.unshift(attrs);
    attrs = null;
  }
  if (attrs) applyAttrs(el, attrs);
  el.append(...flatten(children));
  return el;
}

const SVG_NS = 'http://www.w3.org/2000/svg';

/** Same as h() but for SVG elements. */
export function svg(tag, attrs = {}, ...children) {
  const el = document.createElementNS(SVG_NS, tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if ((k === 'href' || k === 'xlink:href') && !safeHref(v)) continue;
    if (k === 'class') el.setAttribute('class', classString(v));
    else if (k === 'style') el.style.cssText = String(v);      // a style attribute would be blocked by the CSP
    else if (k.startsWith('on') && typeof v === 'function') el.addEventListener(k.slice(2).toLowerCase(), v);
    else el.setAttribute(k, String(v));
  }
  el.append(...flatten(children));
  return el;
}

/** Replace root's children. */
export function mount(root, ...children) {
  const restore = keepFocus(root);
  root.replaceChildren(...flatten(children));
  restore();
  return root;
}

const FOCUSABLE = 'button, a[href], input, select, textarea, summary, [tabindex]';
const focusName = (el) => el.getAttribute('aria-label') || el.getAttribute('name') || el.textContent.trim();

// The last button pressed: a tick circle disables itself while it saves, which drops its focus.
let pressed = null;
globalThis.document?.addEventListener?.('click', (e) => { pressed = e.target.closest?.('button') || null; }, true);

/**
 * Remember which control inside root has the keyboard focus. The returned function puts it
 * back after a redraw, so focus does not fall to the top of the page. A tick circle or title
 * that is gone hands over to the one now in its place; a plain button never does, as its
 * neighbour may do something else, so the page itself takes the focus.
 */
function keepFocus(root) {
  let was = typeof document === 'undefined' ? null : document.activeElement;
  if (was && was === document.body && pressed?.disabled) was = pressed;
  if (!was || was === root || !root.contains?.(was)) return () => {};
  const { tagName, className } = was;
  const name = focusName(was);
  const alike = () => [...root.querySelectorAll(FOCUSABLE)].filter((el) => el.tagName === tagName && el.className === className);
  const at = alike().indexOf(was);
  return () => {
    if (at < 0 || (document.activeElement && document.activeElement !== document.body)) return;
    const list = alike();
    const next = (list[at] && focusName(list[at]) === name ? list[at] : null)
      || list.find((el) => focusName(el) === name)
      || (was.classList.contains('btn') ? document.getElementById('view') : list[Math.min(at, list.length - 1)]);
    if (next) next.focus({ preventScroll: true });
  };
}

export function clear(el) {
  el.replaceChildren();
  return el;
}

export function frag(...children) {
  const f = document.createDocumentFragment();
  f.append(...flatten(children));
  return f;
}

let uidCounter = 0;
export function uid(prefix = 'id') {
  uidCounter += 1;
  return `${prefix}-${uidCounter}`;
}

export function escapeHtml(s) {
  return String(s ?? '').replace(/[&<>"']/g, (c) => ({
    '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;',
  }[c]));
}

export function debounce(fn, ms = 300) {
  let t = null;
  const d = (...args) => {
    clearTimeout(t);
    t = setTimeout(() => fn(...args), ms);
  };
  d.cancel = () => clearTimeout(t);
  return d;
}

export function plural(n, one, many = `${one}s`) {
  return `${n} ${n === 1 ? one : many}`;
}

/** localStorage wrapped in try/catch (it can throw in private windows). Values are JSON. */
export const local = {
  get(key, fallback = null) {
    try {
      const raw = window.localStorage.getItem(`compass.${key}`);
      return raw === null ? fallback : JSON.parse(raw);
    } catch {
      return fallback;
    }
  },
  set(key, value) {
    try {
      window.localStorage.setItem(`compass.${key}`, JSON.stringify(value));
      return true;
    } catch {
      return false;
    }
  },
  remove(key) {
    try { window.localStorage.removeItem(`compass.${key}`); } catch { /* ignore */ }
  },
};

// ---------------------------------------------------------------------------
// Icons (static, hand-drawn 24x24 strokes; no external data reaches these)
// ---------------------------------------------------------------------------

const ICONS = {
  compass: [['circle', { cx: 12, cy: 12, r: 9 }], ['path', { d: 'M15.5 8.5l-2 5-5 2 2-5z' }]],
  sun: [['circle', { cx: 12, cy: 12, r: 4 }], ['path', { d: 'M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4L6 18M18 6l1.4-1.4' }]],
  moon: [['path', { d: 'M20.5 13.2A8.5 8.5 0 1 1 10.8 3.5a6.6 6.6 0 0 0 9.7 9.7z' }]],
  monitor: [['rect', { x: 3, y: 4, width: 18, height: 12, rx: 2 }], ['path', { d: 'M8 20h8M12 16v4' }]],
  today: [['circle', { cx: 12, cy: 12, r: 4 }], ['path', { d: 'M12 2.5v2M12 19.5v2M4.6 4.6l1.4 1.4M18 18l1.4 1.4M2.5 12h2M19.5 12h2M4.6 19.4L6 18M18 6l1.4-1.4' }]],
  calendar: [['rect', { x: 3.5, y: 5, width: 17, height: 15.5, rx: 2.5 }], ['path', { d: 'M16 3v4M8 3v4M3.5 10h17' }]],
  tasks: [['rect', { x: 3.5, y: 3.5, width: 17, height: 17, rx: 3.5 }], ['path', { d: 'M8 12.2l2.8 2.8L16.2 9' }]],
  book: [['path', { d: 'M5 4.5h10.5a3 3 0 0 1 3 3v13H8a3 3 0 0 1-3-3z' }], ['path', { d: 'M5 17.5a3 3 0 0 1 3-3h10.5' }]],
  clipboard: [['rect', { x: 5, y: 4.5, width: 14, height: 16.5, rx: 2 }], ['rect', { x: 9, y: 2.5, width: 6, height: 4, rx: 1 }], ['path', { d: 'M9 12h6M9 16h4' }]],
  timer: [['circle', { cx: 12, cy: 13.5, r: 7.5 }], ['path', { d: 'M12 10v3.5l2.5 2M10 2.5h4' }]],
  layers: [['path', { d: 'M12 3.5l8.5 4.5-8.5 4.5L3.5 8z' }], ['path', { d: 'M3.5 12.5l8.5 4.5 8.5-4.5M3.5 16.5l8.5 4.5 8.5-4.5' }]],
  users: [['circle', { cx: 9, cy: 8, r: 3.5 }], ['path', { d: 'M2.5 20a6.5 6.5 0 0 1 13 0M16 4.7a3.5 3.5 0 0 1 0 6.6M18 14.2a6.5 6.5 0 0 1 3.5 5.8' }]],
  review: [['path', { d: 'M3.5 12a8.5 8.5 0 1 0 2.6-6.1L3.5 8.5' }], ['path', { d: 'M3.5 3.5v5h5' }], ['path', { d: 'M12 8v4l3 2' }]],
  briefcase: [['rect', { x: 3, y: 7, width: 18, height: 13, rx: 2 }], ['path', { d: 'M8.5 7V5.5a2 2 0 0 1 2-2h3a2 2 0 0 1 2 2V7M3 13h18' }]],
  settings: [['path', { d: 'M4 6.5h9M18 6.5h2M4 12h3M11 12h9M4 17.5h11M19 17.5h1' }], ['circle', { cx: 15.5, cy: 6.5, r: 2 }], ['circle', { cx: 9, cy: 12, r: 2 }], ['circle', { cx: 17, cy: 17.5, r: 2 }]],
  plus: [['path', { d: 'M12 5v14M5 12h14' }]],
  'chevron-left': [['path', { d: 'M14.5 6l-6 6 6 6' }]],
  'chevron-right': [['path', { d: 'M9.5 6l6 6-6 6' }]],
  'chevron-down': [['path', { d: 'M6 9.5l6 6 6-6' }]],
  x: [['path', { d: 'M6.5 6.5l11 11M17.5 6.5l-11 11' }]],
  check: [['path', { d: 'M5 12.5l4.5 4.5L19 7.5' }]],
  flag: [['path', { d: 'M5.5 21V4M5.5 4.5h11l-2.2 4 2.2 4h-11' }]],
  clock: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['path', { d: 'M12 7.5V12l3 2' }]],
  trash: [['path', { d: 'M4.5 7h15M10 11v6M14 11v6M6.5 7l.9 12.5a1.5 1.5 0 0 0 1.5 1.5h6.2a1.5 1.5 0 0 0 1.5-1.5L17.5 7M9.5 7V4.5h5V7' }]],
  edit: [['path', { d: 'M4.5 19.5h4l10-10a2.8 2.8 0 0 0-4-4l-10 10z' }], ['path', { d: 'M13.5 6.5l4 4' }]],
  copy: [['rect', { x: 8.5, y: 8.5, width: 12, height: 12, rx: 2 }], ['path', { d: 'M15.5 8.5V6a2 2 0 0 0-2-2H6a2 2 0 0 0-2 2v7.5a2 2 0 0 0 2 2h2.5' }]],
  menu: [['path', { d: 'M4 7h16M4 12h16M4 17h16' }]],
  play: [['path', { d: 'M8 5.5v13l10.5-6.5z' }]],
  bell: [['path', { d: 'M6.5 16.5V11a5.5 5.5 0 0 1 11 0v5.5l1.5 2h-14z' }], ['path', { d: 'M10 20.5a2 2 0 0 0 4 0' }]],
  keyboard: [['rect', { x: 2.5, y: 6, width: 19, height: 12, rx: 2 }], ['path', { d: 'M6.5 10h.01M10 10h.01M14 10h.01M17.5 10h.01M7.5 14h9' }]],
  'arrow-right': [['path', { d: 'M5 12h14M13 6l6 6-6 6' }]],
  external: [['path', { d: 'M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5' }]],
  info: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['path', { d: 'M12 11v5M12 8h.01' }]],
  alert: [['circle', { cx: 12, cy: 12, r: 8.5 }], ['path', { d: 'M12 7.5v5M12 16h.01' }]],
  more: [['path', { d: 'M6 12h.01M12 12h.01M18 12h.01', 'stroke-width': 3 }]],
  coffee: [['path', { d: 'M4.5 9h11v4.5a5 5 0 0 1-5 5h-1a5 5 0 0 1-5-5z' }], ['path', { d: 'M15.5 10.5h1.5a2.3 2.3 0 0 1 0 4.6h-1.5M8 3.5v2.5M11.5 3.5v2.5' }]],
  mail: [['rect', { x: 3, y: 5, width: 18, height: 14, rx: 2 }], ['path', { d: 'M3.5 7l8.5 6 8.5-6' }]],
  download: [['path', { d: 'M12 4v11M7 10.5l5 5 5-5M5 20h14' }]],
  upload: [['path', { d: 'M12 20V9M7 13.5l5-5 5 5M5 4h14' }]],
  search: [['circle', { cx: 11, cy: 11, r: 6.5 }], ['path', { d: 'M20 20l-4.2-4.2' }]],
  repeat: [['path', { d: 'M17 3l3 3-3 3M4 11.5V10a4 4 0 0 1 4-4h12M7 21l-3-3 3-3M20 12.5V14a4 4 0 0 1-4 4H4' }]],
  swap: [['path', { d: 'M7 4L3.5 7.5 7 11M3.5 7.5h13M17 13l3.5 3.5L17 20M20.5 16.5h-13' }]],
  pin: [['path', { d: 'M9 3.5h6l-1 6 3.5 3.5h-11L10 9.5zM12 13v7.5' }]],
  shield: [['path', { d: 'M12 3l7.5 3v5.5c0 4.5-3.2 8-7.5 9.5-4.3-1.5-7.5-5-7.5-9.5V6z' }]],
  leaf: [['path', { d: 'M5 19c0-8 5-13.5 14.5-14.5C19 13.5 13.5 19 5.5 19zM5 19l7-7' }]],
  inbox: [['path', { d: 'M3.5 13.5l2.5-8h12l2.5 8v5a1.5 1.5 0 0 1-1.5 1.5h-14a1.5 1.5 0 0 1-1.5-1.5z' }], ['path', { d: 'M3.5 13.5h5l1 2.5h5l1-2.5h5' }]],
  dot: [['circle', { cx: 12, cy: 12, r: 3, fill: 'currentColor' }]],
};

/** Inline SVG icon. Decorative unless `label` is given. */
export function icon(name, { size = 16, label, className } = {}) {
  const parts = ICONS[name] || ICONS.dot;
  const el = svg('svg', {
    class: ['icon', className],
    width: size, height: size, viewBox: '0 0 24 24',
    fill: 'none', stroke: 'currentColor', 'stroke-width': 1.75,
    'stroke-linecap': 'round', 'stroke-linejoin': 'round',
    'aria-hidden': label ? null : 'true',
    role: label ? 'img' : null,
    'aria-label': label || null,
    focusable: 'false',
  }, parts.map(([tag, a]) => svg(tag, a)));
  return el;
}

export const ICON_NAMES = Object.keys(ICONS);

// ---------------------------------------------------------------------------
// Buttons
// ---------------------------------------------------------------------------

/**
 * button(label, onClick, { variant, size, icon, iconRight, title, type, disabled, className, attrs })
 * variant: 'primary' | 'secondary' (default) | 'ghost' | 'danger' | 'quiet'
 * size: 'sm' | 'md' (default)
 * An async onClick shows a busy state and turns a thrown error into a toast.
 */
export function button(label, onClick, opts = {}) {
  const {
    variant = 'secondary', size, icon: iconName, iconRight, title, type = 'button',
    disabled, className, attrs = {},
  } = opts;
  const btn = h('button', {
    type,
    class: ['btn', `btn-${variant}`, size === 'sm' && 'btn-sm', !label && 'btn-icon', className],
    title,
    disabled,
    ...attrs,
  },
  iconName && icon(iconName),
  label ? h('span.btn-label', label) : null,
  iconRight && icon(iconRight));
  if (onClick) {
    btn.addEventListener('click', async (e) => {
      if (btn.getAttribute('aria-busy') === 'true') return;
      const result = onClick(e);
      if (result && typeof result.then === 'function') {
        btn.setAttribute('aria-busy', 'true');
        const hadFocus = document.activeElement === btn || e.detail === 0;   // detail 0: pressed from the keyboard
        btn.disabled = true;
        try {
          await result;
        } catch (err) {
          if (!err || !err.handled) toast(errorMessage(err), { tone: 'error' });
        } finally {
          btn.removeAttribute('aria-busy');
          btn.disabled = !!disabled;
          // Disabling a button drops its focus; give it back if nothing else took it.
          if (hadFocus && btn.isConnected && document.activeElement === document.body) btn.focus({ preventScroll: true });
        }
      }
    });
  }
  return btn;
}

/** Square icon-only button with an accessible name. */
export function iconButton(iconName, label, onClick, opts = {}) {
  const btn = button(null, onClick, { variant: 'ghost', ...opts, icon: iconName });
  btn.setAttribute('aria-label', label);
  if (!opts.title) btn.title = label;
  return btn;
}

/** <a> styled as a button, for navigation. */
export function linkButton(label, href, opts = {}) {
  const { variant = 'secondary', size, icon: iconName, iconRight, className, attrs = {} } = opts;
  return h('a', {
    href,
    class: ['btn', `btn-${variant}`, size === 'sm' && 'btn-sm', className],
    ...attrs,
  }, iconName && icon(iconName), h('span.btn-label', label), iconRight && icon(iconRight));
}

export function kbd(text) {
  return h('kbd.kbd', text);
}

// ---------------------------------------------------------------------------
// Toasts (aria-live region)
// ---------------------------------------------------------------------------

// A modal dialog makes the rest of the page inert, so while one is open the toasts live inside the topmost one.
function toastRegion() {
  let region = document.getElementById('toasts');
  if (!region) region = h('div#toasts.toasts', { 'aria-live': 'polite', 'aria-relevant': 'additions' });
  const host = [...document.querySelectorAll('dialog[open]')].pop() || document.body;
  if (region.parentNode !== host) host.append(region);
  return region;
}

/**
 * toast('Rescheduled to Tue.', { tone: 'success', action: { label: 'Undo', onClick }, timeout: 5000 })
 * tone: 'info' (default) | 'success' | 'warn' | 'error'. timeout 0 keeps it until closed.
 */
export function toast(message, opts = {}) {
  // An error stays until it is dismissed; an Undo gets time to be reached.
  const { tone = 'info', action, timeout = tone === 'error' ? 0 : action ? 10000 : 4500, title } = opts;
  const region = toastRegion();
  const iconName = { success: 'check', warn: 'info', error: 'alert', info: 'info' }[tone] || 'info';
  let timer = null;
  const close = () => {
    clearTimeout(timer);
    el.classList.add('toast-leave');
    setTimeout(() => el.remove(), 180);
  };
  const act = action ? h('button.btn.btn-quiet.btn-sm', {
    type: 'button',
    onClick: () => { close(); action.onClick(); },
  }, action.label) : null;
  const el = h('div', { class: ['toast', `toast-${tone}`], role: tone === 'error' ? 'alert' : 'status' },
    h('span.toast-icon', icon(iconName)),
    h('div.toast-body', title ? h('strong.toast-title', title) : null, h('span', message)),
    act,
    h('button.toast-close', { type: 'button', 'aria-label': 'Dismiss', onClick: close }, icon('x', { size: 14 })));
  region.append(el);
  while (region.children.length > 4) region.firstElementChild.remove();
  if (timeout) {
    timer = setTimeout(close, timeout);
    el.addEventListener('mouseenter', () => clearTimeout(timer));
    el.addEventListener('mouseleave', () => { timer = setTimeout(close, 2500); });
    el.addEventListener('focusin', () => clearTimeout(timer));
    el.addEventListener('focusout', () => { clearTimeout(timer); timer = setTimeout(close, 2500); });
  }
  if (opts.focusAction) act?.focus({ preventScroll: true });     // after the listeners: focus stops the countdown
  return { close };
}

export function errorMessage(err) {
  if (!err) return 'Something went wrong.';
  if (typeof err === 'string') return err;
  return err.message || 'Something went wrong.';
}

// ---------------------------------------------------------------------------
// Dialogs (native <dialog>)
// ---------------------------------------------------------------------------

/**
 * modal({ title, description, body, footer, size, dismissible, onClose, className })
 *   body:   Node | (ctrl) => Node
 *   footer: Node[] | (ctrl) => Node[]
 *   size:   'sm' | 'md' (default) | 'lg'
 * Returns ctrl = { el, close(value), result: Promise<value> }. Esc and backdrop click close
 * with undefined (unless dismissible: false). Focus returns to the opener.
 */
export function modal(opts = {}) {
  const { title, description, body, footer, size = 'md', dismissible = true, onClose, className } = opts;
  const opener = document.activeElement;
  const view = document.getElementById('view');
  const refocus = view ? keepFocus(view) : () => {};
  const titleId = uid('dlg-title');
  const descId = description ? uid('dlg-desc') : null;
  let resolve;
  const result = new Promise((r) => { resolve = r; });
  const dialog = h('dialog', {
    class: ['dialog', `dialog-${size}`, className],
    'aria-labelledby': title ? titleId : null,
    'aria-describedby': descId,
  });
  let returnValue;
  const ctrl = {
    el: dialog,
    result,
    close(value) {
      returnValue = value;
      if (dialog.open) dialog.close();
    },
  };
  const bodyNode = typeof body === 'function' ? body(ctrl) : body;
  const footerNodes = typeof footer === 'function' ? footer(ctrl) : footer;
  dialog.append(h('div.dialog-inner',
    title || dismissible ? h('header.dialog-header',
      h('div.stack-xs',
        title ? h('h2.dialog-title', { id: titleId }, title) : null,
        description ? h('p.dialog-desc', { id: descId }, description) : null),
      dismissible ? iconButton('x', 'Close', () => ctrl.close(undefined), { size: 'sm' }) : null) : null,
    h('div.dialog-body', bodyNode),
    footerNodes && footerNodes.length ? h('footer.dialog-footer', footerNodes) : null));

  dialog.addEventListener('cancel', (e) => {
    if (!dismissible) e.preventDefault();
  });
  dialog.addEventListener('mousedown', (e) => {
    dialog._downOnBackdrop = e.target === dialog;
  });
  dialog.addEventListener('click', (e) => {
    if (dismissible && e.target === dialog && dialog._downOnBackdrop) ctrl.close(undefined);
  });
  dialog.addEventListener('close', () => {
    const toasts = dialog.querySelector('#toasts');       // they outlive the dialog
    if (toasts) document.body.append(toasts);
    dialog.remove();
    if (onClose) onClose(returnValue);
    resolve(returnValue);
    if (opener && typeof opener.focus === 'function' && document.contains(opener)) opener.focus();
    else refocus();
  });
  document.body.append(dialog);
  dialog.showModal();
  const auto = dialog.querySelector('[autofocus]') ||
    dialog.querySelector('.dialog-body input, .dialog-body select, .dialog-body textarea');
  if (auto) auto.focus();
  return ctrl;
}

/** confirmDialog({ title, message, confirmLabel, cancelLabel, danger }) -> Promise<boolean> */
export function confirmDialog(opts = {}) {
  const {
    title = 'Are you sure?', message = '', confirmLabel = 'Confirm',
    cancelLabel = 'Cancel', danger = false,
  } = opts;
  const ctrl = modal({
    title,
    size: 'sm',
    body: message ? h('p.muted', message) : null,
    footer: (c) => [
      button(cancelLabel, () => c.close(false), { variant: 'ghost' }),
      button(confirmLabel, () => c.close(true), {
        variant: danger ? 'danger' : 'primary', attrs: { autofocus: true },
      }),
    ],
  });
  return ctrl.result.then((v) => v === true);
}

/**
 * formDialog({ title, description, fields, values, submitLabel, onSubmit, extraActions, size })
 *   fields:   field definitions (see buildForm)
 *   onSubmit: async (values) => result. Throw to keep the dialog open and show the message.
 *   extraActions: (ctrl, form) => Node[]  (e.g. a Delete button on the left)
 * Resolves with onSubmit's result (or the values when there is no onSubmit), or null on cancel.
 */
export function formDialog(opts = {}) {
  const {
    title, description, fields = [], values = {}, submitLabel = 'Save',
    onSubmit, extraActions, size = 'md', cancelLabel = 'Cancel',
  } = opts;
  const form = buildForm(fields, values);
  let ctrlRef = null;
  const submitBtn = h('button.btn.btn-primary', { type: 'submit', form: form.el.id }, h('span.btn-label', submitLabel));
  form.el.addEventListener('submit', async (e) => {
    e.preventDefault();
    form.setError(null);
    const vals = form.read();
    const problem = form.validate(vals);
    if (problem) {
      form.setError(problem);
      return;
    }
    submitBtn.disabled = true;
    submitBtn.setAttribute('aria-busy', 'true');
    try {
      const out = onSubmit ? await onSubmit(vals) : vals;
      ctrlRef.close(out === undefined ? vals : out);
    } catch (err) {
      form.setError(errorMessage(err));
    } finally {
      submitBtn.disabled = false;
      submitBtn.removeAttribute('aria-busy');
    }
  });
  ctrlRef = modal({
    title,
    description,
    size,
    body: form.el,
    footer: (c) => [
      extraActions ? h('div.dialog-footer-start', extraActions(c, form)) : null,
      button(cancelLabel, () => c.close(null), { variant: 'ghost' }),
      submitBtn,
    ],
  });
  return ctrlRef.result.then((v) => (v === undefined ? null : v));
}

// ---------------------------------------------------------------------------
// Form fields
// ---------------------------------------------------------------------------

/** Normalise options: ['a','b'] or [{value,label}] or [[value,label]]. */
export function normOptions(options = []) {
  return options.map((o) => {
    if (Array.isArray(o)) return { value: o[0], label: o[1] };
    if (o && typeof o === 'object') return { value: o.value, label: o.label ?? String(o.value), disabled: o.disabled };
    return { value: o, label: String(o) };
  });
}

/** Wrap a control with a label, optional hint and error slot. */
export function field(label, control, { hint, id, className, full } = {}) {
  const cid = id || control.id || uid('f');
  if (!control.id) control.id = cid;
  const hintId = hint ? `${cid}-hint` : null;
  if (hintId) control.setAttribute('aria-describedby', hintId);
  return h('div', { class: ['field', full && 'field-full', className] },
    label ? h('label.field-label', { for: cid }, label) : null,
    control,
    hint ? h('p.field-hint', { id: hintId }, hint) : null);
}

export function input(attrs = {}) {
  return h('input.input', { type: 'text', ...attrs });
}

export function textarea(attrs = {}) {
  const { value, ...rest } = attrs;
  const el = h('textarea.input.textarea', { rows: 3, ...rest });
  if (value !== undefined && value !== null) el.value = value;
  return el;
}

export function selectEl(options, value, attrs = {}) {
  const sel = h('select.input.select', attrs,
    normOptions(options).map((o) => h('option', {
      value: o.value === null || o.value === undefined ? '' : String(o.value),
      disabled: o.disabled,
    }, o.label)));
  sel.value = value === null || value === undefined ? '' : String(value);
  return sel;
}

/** Checkbox with its label to the right. Returns the wrapper; the input is `.control`. */
export function checkbox(label, checked = false, attrs = {}) {
  const box = h('input.checkbox-input', { type: 'checkbox', checked: !!checked, ...attrs });
  const wrap = h('label.checkbox', box, h('span', label));
  // label.control (a native getter) already returns the nested input.
  return wrap;
}

/** Toggle switch (a checkbox with role="switch"). onChange(checked). */
export function switchEl(label, checked, onChange, { hint } = {}) {
  const box = h('input.switch-input', { type: 'checkbox', role: 'switch', checked: !!checked });
  if (onChange) box.addEventListener('change', () => onChange(box.checked, box));
  const wrap = h('label.switch', box, h('span.switch-track', { 'aria-hidden': 'true' }, h('span.switch-thumb')),
    h('span.switch-text', h('span', label), hint ? h('span.small.muted', hint) : null));
  // label.control (a native getter) already returns the nested input.
  return wrap;
}

/**
 * Segmented control: segmented({ options, value, onChange, label, size })
 * Buttons with aria-pressed inside role="group". Returns the group; group.setValue(v).
 */
export function segmented({ options, value, onChange, label, size } = {}) {
  const opts = normOptions(options);
  const group = h('div', { class: ['segmented', size === 'sm' && 'segmented-sm'], role: 'group', 'aria-label': label });
  let current = value;
  const btns = opts.map((o) => h('button', {
    type: 'button',
    class: 'segmented-btn',
    'aria-pressed': String(String(o.value) === String(current)),
    onClick: () => {
      group.setValue(o.value);
      if (onChange) onChange(o.value);
    },
  }, o.label));
  group.append(...btns);
  group.setValue = (v) => {
    current = v;
    btns.forEach((b, i) => b.setAttribute('aria-pressed', String(String(opts[i].value) === String(v))));
  };
  group.getValue = () => current;
  return group;
}

const DOW_LETTERS = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];

/** Day-of-week toggle chips (0 = Sunday). Returns a group; group.getValue() -> number[]. */
export function daysPicker(value = [], onChange, { label = 'Days' } = {}) {
  const selected = new Set((value || []).map(Number));
  const group = h('div.days-picker', { role: 'group', 'aria-label': label });
  DOW_LETTERS.forEach((name, i) => {
    const b = h('button.day-toggle', {
      type: 'button',
      'aria-pressed': String(selected.has(i)),
      onClick: () => {
        if (selected.has(i)) selected.delete(i); else selected.add(i);
        b.setAttribute('aria-pressed', String(selected.has(i)));
        if (onChange) onChange(group.getValue());
      },
    }, name);
    group.append(b);
  });
  group.getValue = () => [...selected].sort((a, b) => a - b);
  return group;
}

/**
 * A date or number the browser cannot read yet (say a date without its time) has an empty value, which would be saved
 * as "none". Returns { field, message } for the first one on screen, or null.
 */
export function unfinished(fields, controls, wrappers = {}) {
  const field = fields.find((f) => controls[f.name]?.validity?.badInput && !wrappers[f.name]?.hidden);
  if (!field) return null;
  const what = field.type === 'datetime' ? 'needs both a date and a time' : field.type === 'number' ? 'needs a number' : 'is not complete';
  return { field, message: `${field.label || field.name} ${what}. Finish it or clear it.` };
}

/**
 * buildForm(fields, values) -> { el, read(), validate(values), setError(msg), controls }
 * Field definition:
 *   { name, label, type, options, required, hint, placeholder, min, max, step, rows,
 *     autofocus, full, show(values) -> bool, parse(raw) -> value, attrs, render(value) -> Node }
 * type: text | email | url | textarea | number | date | time | datetime | select | checkbox |
 *       switch | days | range | hidden | custom | heading
 * read(): number -> Number|null, checkbox/switch -> boolean, days -> number[], custom -> node.getValue()
 */
export function buildForm(fields, values = {}) {
  const formId = uid('form');
  const errorEl = h('p.form-error', { role: 'alert', hidden: true });
  const el = h('form.form-grid', { id: formId, novalidate: true });
  const controls = {};
  const wrappers = {};

  for (const f of fields) {
    const v = values[f.name] ?? f.default;
    let control;
    let wrapped;
    const common = {
      name: f.name, required: f.required, placeholder: f.placeholder,
      autofocus: f.autofocus, ...(f.attrs || {}),
    };
    switch (f.type) {
      case 'heading':
        wrapped = h('div.field-full.form-heading', h('h3.h4', f.label), f.hint ? h('p.small.muted', f.hint) : null);
        break;
      case 'textarea':
        control = textarea({ ...common, rows: f.rows || 3, value: v ?? '' });
        break;
      case 'select':
        control = selectEl(typeof f.options === 'function' ? f.options(values) : f.options || [], v, common);
        break;
      case 'checkbox':
        wrapped = checkbox(f.label, !!v, { name: f.name });
        control = wrapped.control;
        wrapped = h('div', { class: ['field', 'field-check', f.full && 'field-full'] }, wrapped,
          f.hint ? h('p.field-hint', f.hint) : null);
        break;
      case 'switch':
        wrapped = switchEl(f.label, !!v, null, { hint: f.hint });
        control = wrapped.control;
        control.name = f.name;
        wrapped = h('div', { class: ['field', 'field-check', f.full && 'field-full'] }, wrapped);
        break;
      case 'days':
        control = daysPicker(v || [], null, { label: f.label });
        break;
      case 'custom':
        control = f.render(v, values);
        break;
      case 'hidden':
        control = input({ type: 'hidden', name: f.name, value: v ?? '' });
        wrapped = control;
        break;
      default: {
        const type = f.type === 'datetime' ? 'datetime-local' : (f.type || 'text');
        control = input({
          ...common, type, min: f.min, max: f.max, step: f.step ?? (type === 'datetime-local' ? 60 : undefined),
          value: v ?? '',
        });
      }
    }
    if (!wrapped) wrapped = field(f.label, control, { hint: f.hint, full: f.full || f.type === 'textarea' || f.type === 'days' });
    if (f.name) {
      controls[f.name] = control;
      wrappers[f.name] = wrapped;
    }
    el.append(wrapped);
  }
  el.append(errorEl);

  function readRaw(f) {
    const c = controls[f.name];
    if (!c) return undefined;
    switch (f.type) {
      case 'checkbox':
      case 'switch': return !!c.checked;
      case 'days': return c.getValue();
      case 'custom': return typeof c.getValue === 'function' ? c.getValue() : undefined;
      case 'number':
      case 'range': return c.value === '' ? null : Number(c.value);
      case 'text': case 'textarea': case 'email': case 'url': case 'search': case undefined:
        return c.value; // text columns store '' (the server rejects null for them)
      default: return c.value === '' ? (f.type === 'select' ? '' : null) : c.value;
    }
  }

  function read() {
    const out = {};
    for (const f of fields) {
      if (!f.name || f.type === 'heading') continue;
      let v = readRaw(f);
      if (f.parse) v = f.parse(v);
      out[f.name] = v;
    }
    return out;
  }

  let invalid = null;   // the control the last validate() complained about

  function blame(name) {
    const c = controls[name];
    invalid = c && c.matches?.('input, select, textarea') ? c : null;
    if (c && c.focus) c.focus();
  }

  function validate(vals) {
    invalid = null;
    const half = unfinished(fields, controls, wrappers);
    if (half) {
      blame(half.field.name);
      return half.message;
    }
    for (const f of fields) {
      if (!f.name || !f.required) continue;
      if (wrappers[f.name] && wrappers[f.name].hidden) continue;
      const v = vals[f.name];
      if (v === null || v === undefined || v === '' || (Array.isArray(v) && !v.length)) {
        blame(f.name);
        return `${f.label || f.name} is needed.`;
      }
    }
    for (const f of fields) {
      if (f.validate && !(wrappers[f.name] && wrappers[f.name].hidden)) {
        const msg = f.validate(vals[f.name], vals);
        if (msg) {
          blame(f.name);
          return msg;
        }
      }
    }
    return null;
  }

  function refreshVisibility() {
    const vals = read();
    for (const f of fields) {
      if (f.show && wrappers[f.name]) wrappers[f.name].hidden = !f.show(vals);
    }
  }
  el.addEventListener('input', refreshVisibility);
  el.addEventListener('change', refreshVisibility);
  el.addEventListener('click', (e) => { if (e.target.closest('.day-toggle')) refreshVisibility(); });
  refreshVisibility();

  function setError(msg) {
    errorEl.textContent = msg || '';
    errorEl.hidden = !msg;
    for (const c of el.querySelectorAll('[aria-invalid]')) {
      c.removeAttribute('aria-invalid');
      c.removeAttribute('aria-errormessage');
    }
    if (msg && invalid) {
      errorEl.id = `${formId}-error`;
      invalid.setAttribute('aria-invalid', 'true');
      invalid.setAttribute('aria-errormessage', errorEl.id);
    }
    invalid = null;
  }

  return { el, read, validate, setError, controls, wrappers, refresh: refreshVisibility };
}

// ---------------------------------------------------------------------------
// Layout pieces
// ---------------------------------------------------------------------------

/** Page header: pageHeader({ title, subtitle, eyebrow, actions }) */
export function pageHeader({ title, subtitle, eyebrow, actions } = {}) {
  return h('header.page-header',
    h('div.page-heading',
      eyebrow ? h('p.eyebrow', eyebrow) : null,
      h('h1.page-title', title),
      subtitle ? h('p.page-subtitle', subtitle) : null),
    actions ? h('div.page-actions', actions) : null);
}

/**
 * card({ title, subtitle, actions, body, footer, className, tone, tag, id })
 * body/footer may be a Node or an array. tone: 'accent' | 'quiet' | 'calm' | undefined.
 */
export function card({ title, subtitle, actions, body, footer, className, tone, tag = 'section', id, label } = {}) {
  const headingId = title ? uid('card') : null;
  return h(tag, {
    class: ['card', tone && `card-${tone}`, className],
    id,
    'aria-labelledby': headingId,
    'aria-label': !title ? label : null,
  },
  title || actions ? h('header.card-header',
    h('div.card-heading',
      title ? h('h2.card-title', { id: headingId }, title) : null,
      subtitle ? h('p.card-subtitle', subtitle) : null),
    actions ? h('div.card-actions', actions) : null) : null,
  body !== undefined ? h('div.card-body', body) : null,
  footer ? h('footer.card-footer', footer) : null);
}

/** emptyState({ icon, title, message, action }) */
export function emptyState({ icon: iconName = 'leaf', title, message, action, compact } = {}) {
  return h('div', { class: ['empty', compact && 'empty-compact'] },
    h('span.empty-icon', icon(iconName, { size: compact ? 18 : 22 })),
    title ? h('p.empty-title', title) : null,
    message ? h('p.empty-message', message) : null,
    action || null);
}

/** Skeleton placeholder while data loads. */
export function loading(label = 'Loading', { lines = 3 } = {}) {
  return h('div.loading', { role: 'status', 'aria-live': 'polite' },
    h('span.visually-hidden', label),
    Array.from({ length: lines }, (_, i) => h('div.skeleton', { style: { width: `${92 - i * 17}%` } })));
}

/** Calm inline error with a retry button. */
export function errorState(err, onRetry, { title = 'This part did not load.' } = {}) {
  return h('div.error-state', { role: 'status' },
    h('span.error-state-icon', icon('info')),
    h('div.stack-xs',
      h('p.error-state-title', title),
      h('p.small.muted', errorMessage(err))),
    onRetry ? button('Try again', onRetry, { size: 'sm', variant: 'ghost', icon: 'repeat' }) : null);
}

/**
 * asyncSection(load, render, { loadingLabel, lines }) -> Node
 * Shows a skeleton, then render(data, reload). On failure shows errorState with retry,
 * so one failing request never blanks the page. node.reload() refetches.
 */
export function asyncSection(load, render, { loadingLabel = 'Loading', lines = 3, className } = {}) {
  const el = h('div', { class: ['async', className] });
  let seq = 0;
  const run = async ({ quiet = false } = {}) => {
    const mine = ++seq;
    if (!quiet || !el.firstChild) mount(el, loading(loadingLabel, { lines }));
    try {
      const data = await load();
      if (mine !== seq) return;
      mount(el, render(data, run));
    } catch (err) {
      if (mine !== seq) return;
      console.error(err);
      mount(el, errorState(err, () => run()));
    }
  };
  el.reload = run;
  run();
  return el;
}

/** Native disclosure: details({ summary, body, open }) */
export function details({ summary, body, open = false, className } = {}) {
  return h('details', { class: ['disclosure', className], open },
    h('summary.disclosure-summary', icon('chevron-right', { className: 'disclosure-chevron' }), h('span', summary)),
    h('div.disclosure-body', body));
}

export function divider() {
  return h('hr.divider');
}

/** Small progress bar: progressBar(value, max, { label }) */
export function progressBar(value, max, { label, tone } = {}) {
  const pct = max > 0 ? Math.max(0, Math.min(100, (value / max) * 100)) : 0;
  return h('div', {
    class: ['progress', tone && `progress-${tone}`],
    role: 'progressbar', 'aria-valuemin': 0, 'aria-valuemax': max, 'aria-valuenow': value, 'aria-label': label,
  }, h('div.progress-fill', { style: { width: `${pct}%` } }));
}

// ---------------------------------------------------------------------------
// Chips, categories, risk
// ---------------------------------------------------------------------------

/** A label that depends on the role setting, read when it is drawn. */
const forRole = (value, label) => ({ value, get label() { return label(store.get('settings')); } });

export const CATEGORIES = [
  forRole('academic', (s) => words(s).mainWork),        // 'academic' means "main work"; only the label changes
  { value: 'research', label: 'Research' },
  { value: 'club', label: 'Club' },
  { value: 'personal', label: 'Personal' },
  { value: 'competition', label: 'Competition' },
  { value: 'career', label: 'Career' },
  { value: 'opportunity', label: 'Opportunity' },
];

export const RISK_LEVELS = [
  { value: 'critical', label: 'Critical' },
  { value: 'high', label: 'High' },
  { value: 'medium', label: 'Medium' },
  { value: 'low', label: 'Low' },
  { value: 'unknown', label: 'Needs audit' },
];

export const STANDINGS = [
  { value: 'unknown', label: 'Not sure yet' },
  { value: 'good', label: 'Good' },
  { value: 'ok', label: 'OK' },
  { value: 'at_risk', label: 'At risk' },
  { value: 'critical', label: 'Critical' },
];

export const TASK_KINDS = [
  { value: 'study', label: 'Study' },
  { value: 'assignment', label: 'Assignment' },
  { value: 'exam_prep', label: 'Exam prep' },
  { value: 'lab_report', label: 'Lab report' },
  { value: 'reading', label: 'Reading' },
  { value: 'admin', label: 'Admin' },
  { value: 'deliverable', label: 'Deliverable' },
  { value: 'recovery', label: 'Recovery' },
  { value: 'planning', label: 'Planning' },
  { value: 'exam_setting', label: 'Exam setting' },
  { value: 'grading', label: 'Grading' },
  { value: 'other', label: 'Other' },
];

export const CONSEQUENCES = [
  forRole(5, (s) => roleReason('5 · Threatens passing or eligibility', s)),
  forRole(4, (s) => roleReason('4 · Graded work', s)),
  { value: 3, label: '3 · Promise to a person' },
  { value: 2, label: '2 · My own progress' },
  { value: 1, label: '1 · Nice to have' },
];

export const ASSESSMENT_TYPES = [
  { value: 'quiz', label: 'Quiz' },
  { value: 'assignment', label: 'Assignment' },
  { value: 'exam', label: 'Exam' },
  { value: 'midterm', label: 'Midterm' },
  { value: 'final', label: 'Final' },
  { value: 'lab_report', label: 'Lab report' },
  { value: 'project', label: 'Project' },
  { value: 'presentation', label: 'Presentation' },
  { value: 'other', label: 'Other' },
];

export const EVENT_KINDS = [
  { value: 'lecture', label: 'Lecture' },
  { value: 'lab', label: 'Lab' },
  { value: 'exam', label: 'Exam' },
  { value: 'meeting', label: 'Meeting' },
  { value: 'work', label: 'Work' },
  { value: 'event', label: 'Event' },
  { value: 'personal', label: 'Personal' },
  { value: 'course', label: 'Course' },
  { value: 'teaching', label: 'Teaching' },
  { value: 'office_hours', label: 'Office hours' },
];

export function labelFor(list, value) {
  const hit = list.find((o) => String(o.value) === String(value));
  return hit ? hit.label : (value ? String(value).replace(/_/g, ' ') : '');
}

export const categoryLabel = (c) => labelFor(CATEGORIES, c);
export const riskLabel = (r) => labelFor(RISK_LEVELS, r || 'unknown');

/** CSS color for a category, e.g. el.style.color = categoryColor('club'). */
export function categoryColor(cat) {
  return CATEGORIES.some((c) => c.value === cat) ? `var(--cat-${cat})` : 'var(--text-3)';
}

/** CSS color for a risk level (critical|high|medium|low|unknown). */
export function riskColor(level) {
  return RISK_LEVELS.some((r) => r.value === level) ? `var(--risk-${level})` : 'var(--risk-unknown)';
}

/**
 * chip(text, { tone, color, icon, title, className, dot })
 * tone: 'neutral' (default) | 'accent' | 'success' | 'warn' | 'danger' | 'info'
 * color: any CSS color (e.g. categoryColor(...)) for a tinted chip.
 */
export function chip(text, opts = {}) {
  const { tone = 'neutral', color, icon: iconName, title, className, dot: withDot } = opts;
  return h('span', {
    class: ['chip', !color && `chip-${tone}`, color && 'chip-tinted', className],
    style: color ? { '--chip': color } : null,
    title,
  }, withDot ? h('span.chip-dot', { 'aria-hidden': 'true' }) : null, iconName ? icon(iconName, { size: 12 }) : null, text);
}

export function categoryChip(cat) {
  return chip(categoryLabel(cat), { color: categoryColor(cat), dot: true, className: 'chip-cat' });
}

/** Risk chip; reasons (array) become the tooltip. */
export function riskChip(level, { reasons, prefix } = {}) {
  const lv = level || 'unknown';
  return chip(prefix ? `${prefix} ${riskLabel(lv).toLowerCase()}` : riskLabel(lv), {
    color: riskColor(lv), dot: true, className: `chip-risk chip-risk-${lv}`,
    title: reasons && reasons.length ? reasons.join(' · ') : null,
  });
}

/** Course code chip with the course's own color dot. */
export function courseChip(course) {
  if (!course) return null;
  return h('span.chip.chip-neutral.chip-course', { title: course.title || null },
    h('span.course-dot', { style: { background: course.color || 'var(--text-3)' }, 'aria-hidden': 'true' }),
    course.code || course.title);
}

/** Relative due label coloured by urgency. Calm: overdue is warm, not red. */
export function dueChip(due, now = nowStr(), { prefix = '' } = {}) {
  if (!due) return null;
  const state = dueState(due, now);
  const tone = { overdue: 'warn', soon: 'accent', near: 'info' }[state] || 'neutral';
  return chip(`${prefix}${relative(due, now)}`, { tone, icon: 'clock', className: 'chip-due', title: due.replace('T', ' ') });
}

/** The due chip of an assessment; an exam that is running says so instead of reading "overdue". */
export function assessmentDueChip(a, now = nowStr()) {
  if (!isInProgress(a, now)) return dueChip(a.due, now);
  return chip(inProgressLabel(a), { tone: 'accent', icon: 'clock', className: 'chip-due' });
}

/** Small round colour dot. */
export function dot(color, { size = 8, label } = {}) {
  return h('span.dot', {
    style: { background: color, width: `${size}px`, height: `${size}px` },
    'aria-hidden': label ? null : 'true',
    role: label ? 'img' : null,
    'aria-label': label,
  });
}

// ---------------------------------------------------------------------------
// Clipboard
// ---------------------------------------------------------------------------

/** Copy text; shows a toast. Returns true on success. */
export async function copyText(text, { success = 'Copied to clipboard.' } = {}) {
  try {
    await navigator.clipboard.writeText(text);
    toast(success, { tone: 'success' });
    return true;
  } catch {
    const ta = h('textarea', { style: { position: 'fixed', opacity: '0', left: '-9999px' } });
    ta.value = text;
    document.body.append(ta);
    ta.select();
    let ok = false;
    try { ok = document.execCommand('copy'); } catch { ok = false; }
    ta.remove();
    toast(ok ? success : 'Copy did not work here. Select the text and press Ctrl+C.', { tone: ok ? 'success' : 'warn' });
    return ok;
  }
}

/** Read-only text block with a Copy button (email drafts, prompts). */
export function copyBlock(text, { label = 'Copy', rows = 8, success } = {}) {
  const ta = textarea({ value: text, rows, readonly: true, class: 'copy-block-text', 'aria-label': 'Text to copy' });
  return h('div.copy-block', ta,
    h('div.row-end', button(label, () => copyText(ta.value, { success }), { icon: 'copy', size: 'sm' })));
}

// ---------------------------------------------------------------------------
// Misc
// ---------------------------------------------------------------------------

export function prefersReducedMotion() {
  return window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
}

/** Wrap a run of text with "visually hidden" text for screen readers. */
export function srOnly(text) {
  return h('span.visually-hidden', text);
}

/** Keyboard-safe "is the user typing in a field" check, for shortcuts. */
export function isTypingTarget(el) {
  if (!el) return false;
  const tag = el.tagName;
  return el.isContentEditable || tag === 'INPUT' || tag === 'TEXTAREA' || tag === 'SELECT';
}
