// app.js: boot, shell (sidebar + mobile top bar), hash router, keyboard shortcuts,
// theme toggle, reminders.
//
// View contract (see docs/FRONTEND.md):
//   export async function render(root, ctx) { ...; return optionalCleanup; }
//   ctx = { params: { id, segments }, query: URLSearchParams, path, route, signal }
// The router gives each render a fresh `root` element and aborts `ctx.signal` when
// the user navigates away, so listeners registered with { signal } clean themselves up.

import { api, saveSettings } from './api.js';
import { store, currentDay } from './store.js';
import {
  h, mount, icon, button, iconButton, kbd, modal, toast, local, isTypingTarget, errorState, loading, confirmDialog,
} from './ui.js';
import { quickAdd } from './taskkit.js';
import { openTell, tellButton } from './tell.js';
import { shouldOpenOnKey } from './tellkit.js';
import { initUpdateBanner } from './updatebanner.js';
import { startReminders } from './reminders.js';
import { now as nowStr, isDateStr } from './dates.js';
import * as F from './focuscore.js';
import { routeVisible, pageHidden, ROUTE_MODULE, MODULE_LABELS } from './modulekit.js';
import { words, groupName, roleOf } from './rolekit.js';

export const ROUTES = [
  { name: 'today', label: 'Today', icon: 'today', group: 'Plan', g: 't' },
  { name: 'calendar', label: 'Calendar', icon: 'calendar', group: 'Plan', g: 'c' },
  { name: 'tasks', label: 'Tasks', icon: 'tasks', group: 'Plan', g: 'k' },
  { name: 'triage', label: 'Triage', icon: 'clipboard', group: 'Academics', g: 'a' },
  { name: 'courses', label: 'Courses', icon: 'book', group: 'Academics', g: 'o' },
  { name: 'study', label: 'Study', icon: 'layers', group: 'Academics', g: 's' },
  { name: 'focus', label: 'Focus', icon: 'timer', group: 'Academics', g: 'f' },
  { name: 'club', label: 'Club', icon: 'users', group: 'Commitments', g: 'i' },
  { name: 'career', label: 'Career', icon: 'briefcase', group: 'Commitments', g: 'e' },
  { name: 'work', label: 'Work hours', icon: 'clock', group: 'Commitments', g: 'w' },
  { name: 'review', label: 'Weekly review', icon: 'review', group: 'Reflect', g: 'r' },
  { name: 'settings', label: 'Settings', icon: 'settings', group: null, g: ',' },
  { name: 'setup', label: 'Welcome', icon: 'compass', group: null, g: null },   // first-run wizard: not in the sidebar
];
const ROUTE_MAP = Object.fromEntries(ROUTES.map((r) => [r.name, r]));

/** Page and group names follow the role; route names never change. */
function routeLabel(route, settings = store.get('settings')) {
  return route.name === 'courses' ? words(settings).page : route.label;
}

const appEl = document.getElementById('app');
const sidebarEl = document.getElementById('sidebar');
const topbarEl = document.getElementById('topbar');
const viewEl = document.getElementById('view');
const navLinks = new Map();
let topbarTitle = null;
let menuBtn = null;
let current = { controller: null, cleanup: null };
let firstRoute = true;

// ------------------------------------------------------------------ theme
const THEMES = ['auto', 'light', 'dark'];
const THEME_LABEL = { auto: 'Theme: match system', light: 'Theme: light', dark: 'Theme: dark' };
const THEME_ICON = { auto: 'monitor', light: 'sun', dark: 'moon' };
let themeBtn = null;

export function getTheme() {
  const t = local.get('theme', 'auto');
  return THEMES.includes(t) ? t : 'auto';
}

/** Paint a theme without remembering it (boot: the server may still have a saved one). */
function applyTheme(theme) {
  const t = THEMES.includes(theme) ? theme : 'auto';
  if (t === 'auto') document.documentElement.removeAttribute('data-theme');
  else document.documentElement.setAttribute('data-theme', t);
  if (themeBtn) {
    themeBtn.replaceChildren(icon(THEME_ICON[t]), h('span.btn-label', THEME_LABEL[t]));
  }
  return t;
}

export function setTheme(theme, { persistServer = true } = {}) {
  const t = applyTheme(theme);
  local.set('theme', t);
  if (persistServer) api.patch('settings', { theme: t }, { quiet: true }).catch(() => {});
  store.emit('theme', t);
}

// ------------------------------------------------------------------ shell
function navLink(route) {
  const a = h('a.nav-link', { href: `#/${route.name}` },
    icon(route.icon, { size: 17 }),
    h('span.nav-label', routeLabel(route)),
    route.g ? h('span.nav-hint', { 'aria-hidden': 'true' }, `g ${route.g}`) : null);
  a.addEventListener('click', () => setNavOpen(false));
  navLinks.set(route.name, a);
  return a;
}

// ------------------------------------------------------- running-focus chip
// "Focus 12:30" in the sidebar and top bar while a session runs; links to the Focus page.
const focusChips = [];
let focusApi = null; // { currentSession, onFocusChange } once focus.js has loaded
let focusChipTimer = null;

function focusChip() {
  const text = h('span.focus-chip-text.num', '');
  const el = h('a.focus-chip', { href: '#/focus', hidden: true, title: 'Open the running focus session' }, icon('timer', { size: 14 }), text);
  focusChips.push({ el, text, last: '' });
  return el;
}

function updateFocusChips() {
  const session = focusApi ? focusApi.currentSession() : null;
  const onFocusPage = parseHash().name === 'focus';
  const label = onFocusPage ? null : F.chipText(session, Date.now());
  for (const chipRec of focusChips) {
    chipRec.el.hidden = !label;
    if (label && label !== chipRec.last) {
      chipRec.text.textContent = label;
      chipRec.last = label;
    }
  }
  const running = !!session && !session.stale && !F.isPaused(session);
  if (running && !focusChipTimer) focusChipTimer = setInterval(updateFocusChips, 1000);
  else if (!running && focusChipTimer) { clearInterval(focusChipTimer); focusChipTimer = null; }
}

function initFocusChip(mod) {
  focusApi = { currentSession: mod.currentSession, onFocusChange: mod.onFocusChange };
  focusApi.onFocusChange(updateFocusChips);
  updateFocusChips();
}

/** The sidebar groups, leaving out the pages of optional modules that are switched off. */
function navGroups(settings = store.get('settings')) {
  const groups = [];
  for (const r of ROUTES) {
    if (!r.group || !routeVisible(r.name, settings)) continue;
    let g = groups.find((x) => x.name === r.group);
    if (!g) groups.push(g = { name: r.group, routes: [] });
    g.routes.push(r);
  }
  return groups;
}

function navContent() {
  return navGroups().map((g) => {
    const name = g.name === 'Academics' ? groupName(store.get('settings')) : g.name;
    return h('div.nav-group', { role: 'group', 'aria-label': name },
      h('p.nav-group-label', { 'aria-hidden': 'true' }, name),
      g.routes.map(navLink));
  });
}

/** Redraw the sidebar links after a module was switched on or off. */
function redrawNav() {
  const nav = sidebarEl.querySelector('nav.nav');
  if (!nav) return;
  for (const name of [...navLinks.keys()]) if (name !== 'settings') navLinks.delete(name);
  nav.replaceChildren(...navContent());
  updateNav(parseHash().name);
}

function renderShell() {
  themeBtn = button(THEME_LABEL[getTheme()], () => {
    const next = THEMES[(THEMES.indexOf(getTheme()) + 1) % THEMES.length];
    setTheme(next);
  }, { variant: 'ghost', size: 'sm', icon: THEME_ICON[getTheme()], title: 'Switch theme' });

  mount(sidebarEl,
    h('a.brand', { href: '#/today', 'aria-label': 'Compass, go to Today' },
      h('span.brand-mark', h('img', { src: '/img/logo.png', alt: '', width: 28, height: 28 })), 'Compass'),
    tellButton(),
    button('New task', () => quickAdd(quickAddDefaults()), {
      variant: 'secondary', icon: 'plus', className: 'btn-block', title: 'New task (n)',
    }),
    focusChip(),
    h('nav.nav', { 'aria-label': 'Pages' }, navContent()),
    h('div.sidebar-foot',
      navLink(ROUTE_MAP.settings),
      themeBtn,
      button('Keyboard shortcuts', showShortcuts, { variant: 'ghost', size: 'sm', icon: 'keyboard', title: 'Shortcuts (?)' }),
      button('Quit Compass', quitCompass, { variant: 'ghost', size: 'sm', icon: 'x', title: 'Close Compass completely' })));

  menuBtn = iconButton('menu', 'Open navigation', () => setNavOpen(appEl.dataset.navOpen !== 'true'), {
    attrs: { 'aria-expanded': 'false', 'aria-controls': 'sidebar' },
  });
  topbarTitle = h('span.topbar-title.truncate', '');
  mount(topbarEl,
    menuBtn,
    h('a.brand', { href: '#/today', 'aria-label': 'Compass' }, h('span.brand-mark', h('img', { src: '/img/logo.png', alt: '', width: 28, height: 28 }))),
    topbarTitle,
    focusChip(),
    iconButton('edit', 'Tell Compass', () => openTell(), { variant: 'secondary' }),
    iconButton('plus', 'New task', () => quickAdd(quickAddDefaults()), { variant: 'secondary' }));
}

function setNavOpen(open) {
  appEl.dataset.navOpen = String(open);
  if (menuBtn) {
    menuBtn.setAttribute('aria-expanded', String(open));
    menuBtn.setAttribute('aria-label', open ? 'Close navigation' : 'Open navigation');
    menuBtn.replaceChildren(icon(open ? 'x' : 'menu'));
  }
}

function updateNav(name) {
  for (const [n, a] of navLinks) {
    if (n === name) a.setAttribute('aria-current', 'page');
    else a.removeAttribute('aria-current');
  }
  const r = ROUTE_MAP[name];
  if (topbarTitle) topbarTitle.textContent = r ? routeLabel(r) : '';
  document.title = r ? `${routeLabel(r)} · Compass` : 'Compass';
}

function quickAddDefaults() {
  const route = parseHash().name;
  const defaults = {};
  if (route === 'today') {
    // Today can be showing another day (?date=): a new task belongs to the day on screen.
    const viewed = parseHash().query.get('date');
    defaults.planned_date = viewed && isDateStr(viewed) ? viewed : currentDay();
  }
  if (route === 'club') defaults.category = 'club';
  if (route === 'career') defaults.category = 'career';
  return defaults;
}

// ----------------------------------------------------------------- router
export function parseHash(hash = location.hash) {
  const raw = hash.replace(/^#\/?/, '');
  const qi = raw.indexOf('?');
  const path = qi >= 0 ? raw.slice(0, qi) : raw;
  const query = new URLSearchParams(qi >= 0 ? raw.slice(qi + 1) : '');
  const segments = path.split('/').filter(Boolean).map(decodeURIComponent);
  return { name: segments[0] || 'today', segments: segments.slice(1), query, path };
}

/** navigate('#/tasks') or navigate('tasks', { replace: true }) */
export function navigate(to, { replace = false } = {}) {
  const hash = to.startsWith('#') ? to : `#/${to.replace(/^\/+/, '')}`;
  if (replace) {
    history.replaceState(null, '', hash);
    route();
  } else if (location.hash === hash) {
    route();
  } else {
    location.hash = hash;
  }
}

async function route() {
  const r = parseHash();
  const def = ROUTE_MAP[r.name];
  if (!def) {
    navigate('#/today', { replace: true });
    return;
  }
  if (!routeVisible(def.name, store.get('settings'))) {
    showPageOff(def);
    return;
  }
  if (current.controller) current.controller.abort();
  if (typeof current.cleanup === 'function') {
    try { current.cleanup(); } catch (err) { console.error(err); }
  }
  const controller = new AbortController();
  current = { controller, cleanup: null };
  const root = h('div.view-root');
  mount(viewEl, root);
  mount(root, loading('Loading page'));
  updateNav(def.name);
  updateFocusChips();
  setNavOpen(false);
  if (!firstRoute) {
    window.scrollTo(0, 0);
    viewEl.focus({ preventScroll: true });
  }
  firstRoute = false;

  const ctx = {
    params: { id: r.segments[0] ?? null, segments: r.segments },
    query: r.query,
    path: r.path,
    route: def.name,
    signal: controller.signal,
  };
  try {
    const mod = await import(`./views/${def.name}.js`);
    if (controller.signal.aborted) return;
    mount(root);
    const cleanup = await mod.render(root, ctx);
    const fn = typeof cleanup === 'function' ? cleanup : (typeof mod.cleanup === 'function' ? mod.cleanup : null);
    if (controller.signal.aborted) {
      if (fn) fn();
    } else {
      current.cleanup = fn;
    }
  } catch (err) {
    console.error(err);
    if (!controller.signal.aborted) {
      mount(root, h('div.stack', h('h1.page-title', routeLabel(def)), errorState(err, () => route(), { title: 'This page did not load.' })));
    }
  }
}

/** A page that is hidden, or whose optional module is switched off (an old link, a shortcut): say how to get it back. */
function showPageOff(def) {
  if (current.controller) current.controller.abort();
  if (typeof current.cleanup === 'function') { try { current.cleanup(); } catch (err) { console.error(err); } }
  current = { controller: new AbortController(), cleanup: null };
  updateNav(def.name);
  setNavOpen(false);
  const settings = store.get('settings');
  const hidden = pageHidden(def.name, settings);
  const label = MODULE_LABELS[ROUTE_MODULE[def.name]] || routeLabel(def);
  mount(viewEl, h('div.view-root', h('div.stack',
    h('h1.page-title', routeLabel(def)),
    h('p.muted', hidden
      ? `The ${label} page is hidden. Your data is kept. Show it here, or later under Settings, General.`
      : `The ${label} section is switched off. Your data is kept. Turn it on in Settings whenever you want it.`),
    h('div.row',
      hidden ? button('Show this page', async () => {
        await saveSettings({ hidden_pages: (store.get('settings').hidden_pages || []).filter((name) => name !== def.name) });
        route();
      }, { variant: 'primary' }) : null,
      button('Open Settings', () => navigate('#/settings?section=general'), { variant: hidden ? 'ghost' : 'primary' }),
      button('Back to Today', () => navigate('#/today'), { variant: 'ghost' })))));
}

// -------------------------------------------------------------- shortcuts
const SHORTCUTS = [
  { keys: ['g', 't'], label: 'Go to Today' },
  { keys: ['g', 'c'], label: 'Go to Calendar' },
  { keys: ['g', 'k'], label: 'Go to Tasks' },
  { keys: ['g', 'a'], label: 'Go to Triage' },
  { keys: ['g', 'o'], label: 'Go to Courses' },
  { keys: ['g', 's'], label: 'Go to Study' },
  { keys: ['g', 'i'], label: 'Go to Club' },
  { keys: ['g', 'e'], label: 'Go to Career' },
  { keys: ['g', 'w'], label: 'Go to Work hours' },
  { keys: ['g', 'r'], label: 'Go to Weekly review' },
  { keys: ['g', ','], label: 'Go to Settings' },
  { keys: ['t'], label: 'Tell Compass (type or dictate a change)' },
  { keys: ['n'], label: 'New task (quick add)' },
  { keys: ['f'], label: 'Focus timer' },
  { keys: ['?'], label: 'Show this list' },
  { keys: ['Esc'], label: 'Close a dialog or menu' },
];

/** Close Compass completely (the server stops). Asks first, because reminders and alerts stop until it is started again. */
async function quitCompass() {
  const ok = await confirmDialog({
    title: 'Close Compass?',
    message: `Your data is saved. Reminders and ${roleOf(store.get('settings')) === 'student' ? 'exam alerts' : 'alerts'} stop until you open Compass again from its shortcut.`,
    confirmLabel: 'Close Compass',
    danger: true,
  });
  if (!ok) return;
  try {
    await api.post('quit', {}, { quiet: true });
  } catch {
    /* the server may close the connection while it answers */
  }
  document.title = 'Compass is closed';
  document.body.replaceChildren(h('main.closed',
    h('img', { src: '/img/logo-512.png', alt: '', width: 96, height: 96 }),
    h('h1', 'Compass is closed'),
    h('p', 'You can close this tab. To open Compass again, open it from the Start menu (on a Mac, from Applications).')));
}

function showShortcuts() {
  modal({
    title: 'Keyboard shortcuts',
    size: 'sm',
    body: h('div.shortcut-list',
      SHORTCUTS.filter((s) => s.keys[0] !== 'g' || ROUTES.some((r) => r.g === s.keys[1] && routeVisible(r.name, store.get('settings')))).flatMap((s) => [
        h('span.shortcut-keys', s.keys.map((k, i) => [i ? h('span.subtle.xs', 'then') : null, kbd(k)])),
        h('span', s.keys[1] === 'o' ? `Go to ${words(store.get('settings')).page}` : s.label),
      ])),
  });
}

let gPending = false;
let gTimer = null;

function onKeydown(e) {
  if (e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey) return;
  if (e.key === 'Escape' && appEl.dataset.navOpen === 'true') {
    setNavOpen(false);
    menuBtn?.focus();
    return;
  }
  if (isTypingTarget(e.target) || document.querySelector('dialog[open]')) return;
  const key = e.key;
  if (gPending) {
    gPending = false;
    clearTimeout(gTimer);
    const target = ROUTES.find((r) => r.g === key.toLowerCase() && routeVisible(r.name, store.get('settings')));
    if (target) {
      e.preventDefault();
      navigate(`#/${target.name}`);
    }
    return;
  }
  if (key === 'g') {
    gPending = true;
    gTimer = setTimeout(() => { gPending = false; }, 1200);
    return;
  }
  if (shouldOpenOnKey(e)) {
    e.preventDefault();
    openTell();
  } else if (key === 'n') {
    e.preventDefault();
    quickAdd(quickAddDefaults());
  } else if (key === 'f') {
    e.preventDefault();
    navigate('#/focus');
  } else if (key === '?') {
    e.preventDefault();
    showShortcuts();
  }
}

// ------------------------------------------------------------------- boot
async function bootstrap() {
  try {
    const data = await api.get('bootstrap');
    store.update({
      settings: data.settings || {},
      courses: data.courses || [],
      people: data.people || [],
      today: (data.today && data.today.date) || currentDay(),
      todayPayload: data.today && typeof data.today === 'object' ? { ...data.today, fetchedAt: Date.now() } : null,
      now: data.now || nowStr(),
      onboarding: data.onboarding ?? null,
      backupsDir: data.backups_dir || '',
      dataDamaged: data.data_damaged === true,
      goodBackup: data.good_backup === true,
      bootError: null,
    });
    const serverTheme = data.settings && data.settings.theme;
    if (serverTheme && THEMES.includes(serverTheme) && local.get('theme', null) === null) {
      setTheme(serverTheme, { persistServer: false });
    }
    return true;
  } catch (err) {
    store.update({ settings: store.get('settings') || {}, courses: store.get('courses') || [], people: [], bootError: err });
    return false;
  }
}

// The bootstrap copy of Today is only for the first paint. Any later edit makes it stale, so a visit to
// Today after changes elsewhere fetches fresh data instead of reusing it.
const TODAY_WRITE_TOPICS = new Set(['tasks', 'events', 'assessments', 'courses', 'settings', 'dayplan', 'attendance', 'focus']);
store.on('settings', () => redrawNav());
store.on('*', (_detail, topic) => {
  if (!TODAY_WRITE_TOPICS.has(topic)) return;
  const tp = store.get('todayPayload');
  if (tp) tp.stale = true;
});

async function boot() {
  renderShell();
  // Paint the saved theme, but do not store it: with nothing stored, the server's theme wins after bootstrap.
  applyTheme(getTheme());
  document.addEventListener('keydown', onKeydown);
  window.addEventListener('hashchange', route);
  if (!location.hash || location.hash === '#' || location.hash === '#/') {
    history.replaceState(null, '', '#/today');
  }
  const ok = await bootstrap();
  redrawNav();
  // A new install has not been through the setup wizard yet: start there (it can be skipped).
  const stored = store.get('settings') || {};
  if (ok && stored.setup_done === false && parseHash().name !== 'setup') {
    history.replaceState(null, '', '#/setup');
  }
  route();
  // A focus timer from an earlier page load must keep running (and finish)
  // even when the Focus page is not open.
  import('./views/focus.js').then((m) => { m.resumeFocus(); initFocusChip(m); }).catch((err) => console.error('Focus resume failed', err));
  initUpdateBanner(sidebarEl).catch(() => {});
  if (store.get('dataDamaged')) {
    toast(store.get('goodBackup')
      ? 'Compass found damage in its data file. Your older backups are kept: restore the newest one whose name does not start with damaged- or empty-. If Compass refuses it, try the one before. Anything added after it will not be in it.'
      : 'Compass found damage in its data file, and there is no good copy in the backups folder. If you downloaded a backup earlier, restore that file.', {
      tone: 'error', title: 'Your data file is damaged', timeout: 0,
      action: { label: 'Restore', onClick: () => navigate('#/settings?section=data') },
    });
  }
  if (ok) startReminders();
  else {
    toast('Some data did not load. Pages will retry on their own.', {
      tone: 'warn',
      action: { label: 'Retry', onClick: async () => { if (await bootstrap()) { route(); startReminders(); } } },
    });
  }
}

boot();
