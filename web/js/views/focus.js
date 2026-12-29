// Focus: a calm timer for one task at a time.
// The running session lives in a module-level singleton (plus localStorage), so leaving this page,
// reloading, or putting the laptop to sleep never loses it. Time is always derived from timestamps
// (see focuscore.js), never from counting ticks. When the session ends it is logged with
// POST /api/focus { completed }, a notification (or toast) appears and a soft chime plays.
// Query params from other views: ?task=<id>&minutes=<n>.

import { api, asList } from '../api.js';
import { store, currentDay, withoutArchived } from '../store.js';
import {
  h, svg, mount, pageHeader, card, button, iconButton, segmented, selectEl, input, field, switchEl, chip,
  categoryChip, courseChip, categoryColor, emptyState, asyncSection, confirmDialog,
  formDialog, toast, icon, local, plural, details, progressBar, CATEGORIES, categoryLabel,
} from '../ui.js';
import { words, roleOf, capital, isStudyKind, phrases, courseName } from '../rolekit.js';
import { visibleCategories } from '../modulekit.js';
import * as D from '../dates.js';
import * as F from '../focuscore.js';
import { awaitingMarkIds } from '../examkit.js';
import { completeTask, isOpen } from '../taskkit.js';
import { notificationState, enableNotifications } from '../reminders.js';

// ---------------------------------------------------------------------------
// Singleton: the session survives navigation
// ---------------------------------------------------------------------------

const SESSION_KEY = 'focus.session';
const PENDING_KEY = 'focus.pending';
const SOUND_KEY = 'focus.sound';

let session = null; // a focuscore session, or null
let lastResult = null; // what the most recent session logged, shown until dismissed
let intervalId = null;
let endTimerId = null;
let finishing = false;
let audioCtx = null;
let booted = false;
let lastBeatWrite = 0;
const listeners = new Set();

function emitChange() {
  for (const fn of [...listeners]) {
    try { fn(); } catch (err) { console.error(err); }
  }
}

function persist() {
  if (session) local.set(SESSION_KEY, session); else local.remove(SESSION_KEY);
}

function soundOn() {
  return local.get(SOUND_KEY, true) !== false;
}

function clearTimers() {
  if (intervalId) clearInterval(intervalId);
  if (endTimerId) clearTimeout(endTimerId);
  intervalId = null;
  endTimerId = null;
}

/** (Re)arm the timers for a running session. Safe to call any time. */
function arm() {
  clearTimers();
  if (!session || F.isPaused(session) || session.stale) return;
  intervalId = setInterval(tick, 1000);
  const left = F.remainingMs(session, Date.now());
  endTimerId = setTimeout(tick, left + 60);
}

function tick() {
  if (!session || F.isPaused(session) || session.stale) return;
  const nowMs = Date.now();
  if (F.isInterrupted(session, nowMs)) {
    // The clock was not seen for a while (sleep, closed lid, closed page). Ask how much to log.
    session = F.markInterrupted(session);
    persist();
    clearTimers();
    emitChange();
    return;
  }
  session = F.touch(session, nowMs);
  if (F.shouldPersistHeartbeat(lastBeatWrite, nowMs)) { lastBeatWrite = nowMs; persist(); }
  if (!F.isDone(session, nowMs)) return;
  if (F.isStale(session, nowMs)) {
    // Compass was closed or the computer slept past the end: ask rather than log blindly.
    session = { ...session, stale: true };
    persist();
    clearTimers();
    emitChange();
    return;
  }
  finishSession({ completed: true });
}

/** Restore a session saved by an earlier page load. Called once, and again by the app if it wants. */
export function resumeFocus() {
  if (booted) return;
  booted = true;
  session = F.sanitize(local.get(SESSION_KEY));
  if (session && F.isInterrupted(session, Date.now())) {
    session = F.markInterrupted(session);
    persist();
  } else if (session && !session.stale && !F.isPaused(session) && F.isDone(session, Date.now()) && F.isStale(session, Date.now())) {
    session = { ...session, stale: true };
    persist();
  }
  arm();
  if (session && !session.stale && F.isDone(session, Date.now())) tick();
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') { tick(); emitChange(); }
  });
  window.addEventListener('storage', (e) => {
    if (e.key !== `compass.${SESSION_KEY}`) return;
    const next = F.sanitize(local.get(SESSION_KEY));
    // Another tab's heartbeat only moves lastSeen: nothing to redraw.
    const same = next && session && next.id === session.id && next.pausedAt === session.pausedAt
      && next.pausedMs === session.pausedMs && next.stale === session.stale;
    if (same) { session = { ...session, lastSeen: next.lastSeen ?? session.lastSeen }; return; }
    session = next;
    arm();
    emitChange();
  });
  flushPending();
}

/** The running session (read only), or null. */
export function currentSession() {
  return session;
}

/** Subscribe to start/pause/end changes. Returns an unsubscribe function. */
export function onFocusChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

function startSession(opts) {
  if (session) throw new Error('A session is already running.');
  const nowMs = Date.now();
  session = F.newSession({
    nowMs,
    plannedMin: opts.plannedMin,
    taskId: opts.taskId,
    courseId: opts.courseId,
    category: opts.category,
    label: opts.label,
    startedAt: D.toDateTimeStr(new Date(nowMs)),
  });
  lastResult = null;
  persist();
  arm();
  primeAudio();
  emitChange();
}

function pauseSession() {
  if (!session || F.isPaused(session)) return;
  session = F.pause(session, Date.now());
  persist();
  arm();
  emitChange();
}

function resumeSession() {
  if (!session || !F.isPaused(session)) return;
  session = F.resume(session, Date.now());
  persist();
  arm();
  emitChange();
}

function discardSession() {
  session = null;
  persist();
  clearTimers();
  emitChange();
}

// ----- logging, with a safety net so a session is never lost

function readPending() {
  const list = local.get(PENDING_KEY, []);
  return Array.isArray(list) ? list : [];
}

async function postFocus(body) {
  try {
    return await api.post('focus', body, { quiet: true });
  } catch (err) {
    // A task or course deleted in the meantime should not cost the minutes.
    if (err && (err.status === 400 || err.status === 404) && (body.task_id || body.course_id)) {
      const { task_id: _t, course_id: _c, ...rest } = body;
      return api.post('focus', rest, { quiet: true });
    }
    throw err;
  }
}

let flushing = false;
async function flushPending() {
  if (flushing) return;
  const queue = readPending();
  if (!queue.length) return;
  flushing = true;
  try {
    const left = [];
    for (const body of queue) {
      try {
        await postFocus(body);
      } catch (err) {
        if (!err || err.status === 0 || err.status === undefined) left.push(body);
        // any other server answer (a validation error) will never succeed: drop it
      }
    }
    if (left.length) local.set(PENDING_KEY, left); else local.remove(PENDING_KEY);
    if (left.length < queue.length) store.emit('focus');
  } finally {
    flushing = false;
  }
}

function bodyFor(s, minutes, completed) {
  return {
    task_id: s.taskId,
    course_id: s.courseId,
    category: s.category,
    started_at: s.startedAt || D.toDateTimeStr(new Date(s.startMs)),
    minutes,
    planned_minutes: s.plannedMin,
    completed: completed ? 1 : 0,
    note: '',
  };
}

/** End the running session and log it. completed = ran to the end. minutes overrides the maths. */
async function finishSession({ completed, minutes } = {}) {
  if (!session || finishing) return null;
  const stored = F.sanitize(local.get(SESSION_KEY));
  if (stored && stored.id !== session.id) return null; // another tab already ended it
  finishing = true;
  const s = session;
  const mins = minutes ?? F.loggedMinutes(s, Date.now(), completed);
  session = null;
  persist();
  clearTimers();
  try {
    let logged = false;
    if (mins >= 1) {
      try {
        await postFocus(bodyFor(s, mins, completed));
        logged = true;
        store.emit('focus');
        flushPending();
      } catch (err) {
        local.set(PENDING_KEY, [...readPending(), bodyFor(s, mins, completed)]);
        toast('Compass could not be reached. Your session is saved in this browser and will be logged when it is back.', { tone: 'warn' });
      }
    }
    lastResult = { minutes: mins, completed: !!completed, label: s.label, taskId: s.taskId, courseId: s.courseId, logged, at: Date.now() };
    if (completed) announceEnd(s, mins);
    return lastResult;
  } finally {
    finishing = false;
    emitChange();
  }
}

// ----- the end-of-session alert

function announceEnd(s, minutes) {
  chime();
  const what = s.label ? `${minutes} min on ${s.label}` : `${minutes} min of focus`;
  const granted = notificationState() === 'granted';
  if (granted) {
    try {
      const n = new Notification('Focus session done', {
        body: `${what}. Take a proper break; the rest can wait.`, tag: 'compass-focus', silent: true,
      });
      n.onclick = () => { window.focus(); location.hash = '#/focus'; n.close(); };
    } catch { /* fall back to the toast below */ }
  }
  if (!granted || document.visibilityState === 'visible') {
    toast(`${what}. Take a proper break; the rest can wait.`, {
      tone: 'success', title: 'Session done', timeout: 12000,
      action: { label: 'Open Focus', onClick: () => { location.hash = '#/focus'; } },
    });
  }
}

// ----- sound (WebAudio, no files)

function audio() {
  if (audioCtx) return audioCtx;
  const Ctor = window.AudioContext || window.webkitAudioContext;
  if (!Ctor) return null;
  try { audioCtx = new Ctor(); } catch { audioCtx = null; }
  return audioCtx;
}

/** Create the audio context from a click, so browsers allow the chime later. */
function primeAudio() {
  const ctx = audio();
  if (ctx && ctx.state === 'suspended') ctx.resume().catch(() => {});
}

function chime({ force = false } = {}) {
  if (!force && !soundOn()) return;
  const ctx = audio();
  if (!ctx) return;
  const play = () => {
    const t0 = ctx.currentTime + 0.03;
    [[523.25, 0], [659.25, 0.3], [783.99, 0.6]].forEach(([freq, at]) => {
      const osc = ctx.createOscillator();
      const gain = ctx.createGain();
      osc.type = 'sine';
      osc.frequency.value = freq;
      gain.gain.setValueAtTime(0.0001, t0 + at);
      gain.gain.exponentialRampToValueAtTime(0.11, t0 + at + 0.05);
      gain.gain.exponentialRampToValueAtTime(0.0001, t0 + at + 1.3);
      osc.connect(gain);
      gain.connect(ctx.destination);
      osc.start(t0 + at);
      osc.stop(t0 + at + 1.4);
    });
  };
  if (ctx.state === 'suspended') ctx.resume().then(play).catch(() => {});
  else play();
}

resumeFocus();

// ---------------------------------------------------------------------------
// The view
// ---------------------------------------------------------------------------

const RING_R = 88;
const RING_LEN = 2 * Math.PI * RING_R;

export async function render(root, ctx) {
  flushPending();
  const ui = {
    mode: 'task', // task | course | other
    taskId: '',
    courseId: '',
    category: 'academic',
    length: local.get('focus.length', 25),
    custom: local.get('focus.custom', 40),
    tasks: [],
    tasksFailed: false,
  };
  const wantTask = ctx.query.get('task');
  const wantMinutes = Number(ctx.query.get('minutes'));
  if (Number.isFinite(wantMinutes) && wantMinutes > 0) {
    if (wantMinutes === 25 || wantMinutes === 50) ui.length = wantMinutes;
    else { ui.length = 'custom'; ui.custom = F.clampMinutes(wantMinutes, 25); }
  }
  if (ui.length !== 25 && ui.length !== 50 && ui.length !== 'custom') ui.length = 25;

  const stageEl = h('section.focus-stage', { 'aria-label': 'Focus timer' });
  let clockEl = null;
  let ringEl = null;
  let statusEl = null;
  let liveEl = null;
  let lastSpoken = -1;
  let lastClock = '';
  const baseTitle = document.title;

  // -- side cards
  const totals = asyncSection(
    () => api.get('focus', { from: currentDay(), to: currentDay() }).then(asList),
    (rows, reload) => totalsBody(rows, reload),
    { loadingLabel: 'Loading today', lines: 3 },
  );
  const week = asyncSection(
    () => api.get('focus', { from: D.addDays(currentDay(), -6), to: currentDay() }).then(asList),
    (rows) => weekBody(rows),
    { loadingLabel: 'Loading the week', lines: 3 },
  );
  store.on('focus', () => { totals.reload({ quiet: true }); week.reload({ quiet: true }); }, { signal: ctx.signal });

  mount(root,
    pageHeader({ title: 'Focus', subtitle: 'A calm timer for one task at a time. Stopping early still counts.' }),
    h('div.layout-split',
      h('div.stack', stageEl),
      h('div.stack',
        card({ title: 'Today so far', body: totals }),
        card({ title: 'Last 7 days', subtitle: 'Where your focus time went.', body: week }),
        alertsCard())));

  // -- the planner needs tasks; the stage works without them
  await loadTasks();
  if (ctx.signal.aborted) return undefined;
  if (wantTask && !session) await applyWantedTask(wantTask);
  else if (wantTask && session) toast('Your current session is still running. Finish it first, then pick the next task.', { tone: 'info' });
  if (!wantTask && !ui.taskId && !ui.tasks.length) ui.mode = store.courses().length ? 'course' : 'other';
  drawStage();

  const unsub = onFocusChange(() => {
    drawStage();
    if (lastResult && !session) { totals.reload({ quiet: true }); week.reload({ quiet: true }); }
  });
  const clockTimer = setInterval(updateClock, 250);
  function onFs() { stageEl.classList.toggle('is-fullscreen', document.fullscreenElement === stageEl); drawStage(); }
  document.addEventListener('fullscreenchange', onFs);
  function onKey(e) {
    if (e.key === 'Escape' && stageEl.classList.contains('is-pseudo-full')) toggleFullscreen(false);
  }
  document.addEventListener('keydown', onKey);

  return () => {
    unsub();
    clearInterval(clockTimer);
    document.removeEventListener('fullscreenchange', onFs);
    document.removeEventListener('keydown', onKey);
    if (document.fullscreenElement === stageEl) document.exitFullscreen().catch(() => {});
    document.title = baseTitle;
  };

  // ------------------------------------------------------------ data
  async function loadTasks() {
    try {
      const [rows, upcoming] = await Promise.all([
        api.get('tasks', { scored: 1, status: 'todo,doing' }, { quiet: true, signal: ctx.signal }),
        api.list('assessments', { status: 'upcoming' }, { quiet: true, signal: ctx.signal }).catch(() => []), // the picker works without them
      ]);
      const ranked = withoutArchived(asList(rows), store.courses({ includeArchived: true })).sort((a, b) => (Number(b.score) || 0) - (Number(a.score) || 0));
      ui.tasks = F.awaitingLast(ranked, awaitingMarkIds(upcoming, D.now(), store.courses({ includeArchived: true }))).slice(0, 60);
    } catch (err) {
      if (err && err.name === 'AbortError') return;
      ui.tasksFailed = true;
    }
  }

  async function applyWantedTask(id) {
    let task = ui.tasks.find((t) => String(t.id) === String(id));
    if (!task) {
      try { task = await api.one('tasks', id, { quiet: true, signal: ctx.signal }); } catch { task = null; }
      if (task && isOpen(task)) ui.tasks = [task, ...ui.tasks];
      else if (task) task = null;
    }
    if (task) { ui.mode = 'task'; ui.taskId = String(task.id); }
  }

  // ------------------------------------------------------------ stage
  function drawStage() {
    clockEl = null;
    ringEl = null;
    statusEl = null;
    liveEl = null;
    lastSpoken = -1;
    lastClock = '';
    const full = document.fullscreenElement === stageEl || stageEl.classList.contains('is-pseudo-full');
    stageEl.classList.toggle('is-active', !!session && !session.stale);
    if (session && session.stale) mount(stageEl, staleView());
    else if (session) { mount(stageEl, runningView(full)); updateClock(); }
    else mount(stageEl, idleView());
  }

  function currentLength() {
    return ui.length === 'custom' ? F.clampMinutes(ui.custom, 25) : Number(ui.length);
  }

  function pickInfo() {
    if (ui.mode === 'task') {
      const t = ui.tasks.find((x) => String(x.id) === String(ui.taskId));
      if (!t) return null;
      return { taskId: t.id, courseId: t.course_id ?? null, category: t.category, label: t.title };
    }
    if (ui.mode === 'course') {
      const c = store.courseById(ui.courseId);
      if (!c) return null;
      const study = roleOf(store.get('settings')) === 'student' || isStudyKind(c.kind);
      return { taskId: null, courseId: c.id, category: 'academic', label: `${c.code} ${study ? 'study' : 'work'}` };
    }
    const area = categoryLabel(ui.category); // "Work" is already the main-work name of the other role
    return { taskId: null, courseId: null, category: ui.category, label: area === 'Work' ? area : `${area} work` };
  }

  function idleView() {
    const { container } = words(store.get('settings'));
    const parts = [];
    if (lastResult) parts.push(resultView());

    const labels = F.taskLabels(ui.tasks);
    const taskSel = selectEl(
      [{ value: '', label: ui.tasks.length ? 'Pick a task' : 'No open tasks' },
        ...ui.tasks.map((t, i) => ({ value: t.id, label: labels[i] }))],
      ui.taskId, { 'aria-label': 'Task', disabled: !ui.tasks.length });
    taskSel.addEventListener('change', () => { ui.taskId = taskSel.value; });
    const courseSel = selectEl(
      [{ value: '', label: `Pick a ${container}` }, ...store.courses().map((c) => ({ value: c.id, label: courseName(c) }))],
      ui.courseId, { 'aria-label': capital(container) });
    courseSel.addEventListener('change', () => { ui.courseId = courseSel.value; });
    const catSel = selectEl(visibleCategories(CATEGORIES, store.get('settings'), ui.category), ui.category, { 'aria-label': 'Area' });
    catSel.addEventListener('change', () => { ui.category = catSel.value; });

    const panels = h('div.focus-pick');
    const drawPanel = () => {
      mount(panels,
        ui.mode === 'task'
          ? field('Task', taskSel, { hint: ui.tasksFailed ? `Tasks did not load. You can still pick a ${container}.` : (ui.tasks.length ? 'Highest priority first.' : `Add a task from Tasks, or pick a ${container} instead.`) })
          : ui.mode === 'course'
            ? field(capital(container), courseSel, { hint: phrases(store.get('settings')).countsAs })
            : field('Area', catSel, { hint: 'For work that is not a task yet.' }));
    };
    drawPanel();

    const modeSeg = segmented({
      label: 'Working on', value: ui.mode,
      options: [{ value: 'task', label: 'A task' }, { value: 'course', label: `A ${container}` }, { value: 'other', label: 'Something else' }],
      onChange: (v) => { ui.mode = v; drawPanel(); },
    });

    const customIn = input({ type: 'number', min: 1, max: F.MAX_MINUTES, value: ui.custom, 'aria-label': 'Custom minutes', class: 'input-sm' });
    customIn.style.width = '92px';
    customIn.addEventListener('input', () => { ui.custom = customIn.value; });
    const customWrap = h('div.row', customIn, h('span.small.muted', 'minutes'));
    customWrap.hidden = ui.length !== 'custom';
    const lenSeg = segmented({
      label: 'Length', value: String(ui.length),
      options: [{ value: '25', label: '25 min' }, { value: '50', label: '50 min' }, { value: 'custom', label: 'Custom' }],
      onChange: (v) => {
        ui.length = v === 'custom' ? 'custom' : Number(v);
        customWrap.hidden = v !== 'custom';
        if (v === 'custom') customIn.focus();
      },
    });

    parts.push(h('div.stack',
      h('div.stack-xs',
        h('h2.h3', 'Ready when you are'),
        h('p.small.muted', 'One thing, for a set time. Nothing else is queued behind it.')),
      h('div.stack-sm', h('span.field-label', 'Working on'), modeSeg),
      panels,
      h('div.stack-sm', h('span.field-label', 'Length'), h('div.row', lenSeg, customWrap)),
      h('div.row', button('Start focus', () => {
        const pick = pickInfo();
        if (!pick) {
          toast(ui.mode === 'task' ? `Pick a task first, or switch to a ${container}.` : `Pick a ${container} first.`, { tone: 'info' });
          return;
        }
        const minutes = currentLength();
        local.set('focus.length', ui.length);
        local.set('focus.custom', F.clampMinutes(ui.custom, 25));
        startSession({ ...pick, plannedMin: minutes });
      }, { variant: 'primary', icon: 'play' }),
      h('span.small.muted', `${D.durationLabel(currentLength())}, then a break.`))));
    return h('div.focus-idle.stack-lg', parts);
  }

  function resultView() {
    const r = lastResult;
    const task = r.taskId != null ? ui.tasks.find((t) => t.id === r.taskId) : null;
    const msg = r.minutes >= 1
      ? `${r.completed ? 'Session done' : 'Stopped early'}: ${r.minutes} min${r.label ? ` on ${r.label}` : ''}. ${r.logged ? 'Logged.' : 'It will be logged when Compass is reachable.'}`
      : 'That was under a minute, so nothing was logged. No harm done.';
    return h('div.callout.callout-accent', { role: 'status' },
      icon('check'),
      h('div.stack-sm.grow',
        h('p', msg),
        h('div.row',
          task && isOpen(task) ? button('Mark task done', async () => {
            await completeTask(task);
            lastResult = { ...lastResult, taskId: null };
            drawStage();
          }, { size: 'sm', icon: 'check' }) : null,
          button('Dismiss', () => { lastResult = null; drawStage(); }, { size: 'sm', variant: 'ghost' }))));
  }

  function staleView() {
    const s = session;
    const interrupted = !!s.interrupted;
    const seen = interrupted ? F.seenMinutes(s) : s.plannedMin;
    const logOther = async () => {
      const res = await formDialog({
        title: 'How many minutes?',
        fields: [{ name: 'minutes', label: 'Minutes you actually focused', type: 'number', min: 0, max: s.plannedMin, required: true, autofocus: true }],
        values: { minutes: seen },
        submitLabel: 'Log it',
        size: 'sm',
      });
      if (res) await finishSession({ completed: false, minutes: Math.min(s.plannedMin, Math.max(0, Math.round(res.minutes))) });
    };
    const discard = button('Discard', async () => {
      if (await confirmDialog({ title: 'Discard this session?', message: 'Nothing will be logged.', confirmLabel: 'Discard', danger: true })) discardSession();
    }, { variant: 'ghost' });
    if (interrupted) {
      const lostAt = D.timePart(D.toDateTimeStr(new Date(s.lastSeen ?? s.startMs)));
      return h('div.stack',
        h('div.callout.callout-accent', { role: 'status' }, icon('clock'),
          h('div.stack-sm',
            h('p.strong', `Your ${s.plannedMin}-minute session was interrupted at ${lostAt}`),
            h('p.muted', seen >= 1
              ? `Compass was closed or the computer was asleep. You had focused about ${plural(seen, 'minute')} by then. How much would you like to log?`
              : 'Compass was closed or the computer was asleep almost right away. You can log a different amount or discard it.'))),
        sessionChips(s),
        h('div.row',
          seen >= 1 ? button(`Log ${seen} min`, () => finishSession({ completed: false, minutes: seen }), { variant: 'primary' }) : null,
          button('Log a different amount', logOther, seen >= 1 ? {} : { variant: 'primary' }),
          discard));
    }
    const endedAt = D.toDateTimeStr(new Date(F.endsAtMs(s)));
    return h('div.stack',
      h('div.callout.callout-accent', { role: 'status' }, icon('clock'),
        h('div.stack-sm',
          h('p.strong', `Your ${s.plannedMin}-minute session ended at ${D.timePart(endedAt)}`),
          h('p.muted', 'Compass was closed or the computer was asleep when it finished. How much of it would you like to log?'))),
      sessionChips(s),
      h('div.row',
        button(`Log ${s.plannedMin} min`, () => finishSession({ completed: true, minutes: s.plannedMin }), { variant: 'primary' }),
        button('Log a different amount', logOther),
        discard));
  }

  function sessionChips(s) {
    const course = s.courseId != null ? store.courseById(s.courseId) : null;
    return h('div.row.focus-chips',
      categoryChip(s.category),
      course ? courseChip(course) : null,
      s.label ? h('span.strong.focus-label', s.label) : null);
  }

  function runningView(full) {
    const s = session;
    const paused = F.isPaused(s);
    clockEl = h('div.focus-clock.num', { role: 'timer', 'aria-label': 'Time left' }, F.formatClock(F.remainingMs(s, Date.now())));
    ringEl = svg('circle', {
      class: 'focus-ring-fill', cx: 100, cy: 100, r: RING_R, 'stroke-dasharray': RING_LEN.toFixed(2), 'stroke-dashoffset': 0,
      transform: 'rotate(-90 100 100)', style: `--ring: ${categoryColor(s.category)}`,
    });
    statusEl = h('p.focus-status.small.muted', paused ? 'Paused. The clock is stopped.' : `Focusing for ${D.durationLabel(s.plannedMin)}`);
    liveEl = h('p.visually-hidden', { 'aria-live': 'polite', role: 'status' });
    return h('div.focus-running.stack-lg',
      sessionChips(s),
      h('div.focus-dial',
        svg('svg', { class: 'focus-ring', viewBox: '0 0 200 200', 'aria-hidden': 'true', focusable: 'false' },
          svg('circle', { class: 'focus-ring-track', cx: 100, cy: 100, r: RING_R }),
          ringEl),
        clockEl),
      statusEl,
      liveEl,
      h('div.row.focus-controls',
        paused
          ? button('Resume', () => resumeSession(), { variant: 'primary', icon: 'play' })
          : button('Pause', () => pauseSession(), { variant: 'primary', icon: 'clock' }),
        button('End early', () => endEarly(), { variant: 'secondary', icon: 'check', title: 'Stop now and log the minutes you did' }),
        button(full ? 'Exit full screen' : 'Full screen', () => toggleFullscreen(!full), { variant: 'ghost', icon: 'external' }),
        button('Discard', async () => {
          if (await confirmDialog({ title: 'Discard this session?', message: 'Nothing will be logged.', confirmLabel: 'Discard', danger: true })) discardSession();
        }, { variant: 'ghost' })));
  }

  async function endEarly() {
    const s = session;
    if (!s) return;
    const mins = F.loggedMinutes(s, Date.now(), false);
    await finishSession({ completed: false });
    if (mins >= 1) toast(`Logged ${mins} min. Stopping early still counts.`, { tone: 'success' });
    else toast('Under a minute, so nothing was logged. No harm done.', { tone: 'info' });
  }

  function updateClock() {
    if (!session || !clockEl) return;
    const nowMs = Date.now();
    const left = F.remainingMs(session, nowMs);
    const text = F.formatClock(left);
    if (text !== lastClock) {
      lastClock = text;
      clockEl.textContent = text;
      document.title = `${text} · Focus · Compass`;
      if (ringEl) ringEl.setAttribute('stroke-dashoffset', (RING_LEN * F.progressOf(session, nowMs)).toFixed(2));
    }
    const minLeft = Math.ceil(left / F.MIN);
    if (liveEl && minLeft !== lastSpoken && (minLeft % 5 === 0 || minLeft <= 1)) {
      lastSpoken = minLeft;
      liveEl.textContent = F.spokenRemaining(left);
    }
  }

  async function toggleFullscreen(on) {
    if (!on) {
      stageEl.classList.remove('is-pseudo-full');
      if (document.fullscreenElement) { try { await document.exitFullscreen(); } catch { /* ignore */ } }
      drawStage();
      return;
    }
    try {
      await stageEl.requestFullscreen();
    } catch {
      stageEl.classList.add('is-pseudo-full');
      drawStage();
    }
  }

  // ------------------------------------------------------------ side cards
  function totalsBody(rows, reload) {
    const sessions = rows.slice().sort((a, b) => String(b.started_at).localeCompare(String(a.started_at)));
    const total = rows.reduce((n, r) => n + (Number(r.minutes) || 0), 0);
    const by = F.totalsByCategory(rows);
    const maxMin = Math.max(1, ...by.map((x) => x.minutes));
    if (!rows.length) {
      return emptyState({
        icon: 'timer', compact: true, title: 'No sessions yet today',
        message: phrases(store.get('settings')).minimumDay,
      });
    }
    return h('div.stack',
      h('div.row-loose',
        h('div.stat', h('span.stat-value', D.durationLabel(total)), h('span.stat-label', 'focused today')),
        h('div.stat', h('span.stat-value', rows.length), h('span.stat-label', rows.length === 1 ? 'session' : 'sessions'))),
      F.coversMinimum(rows)
        ? h('p.small', chip('Minimum covered', { tone: 'success', icon: 'check' }), ` ${phrases(store.get('settings')).minimumLogged}`)
        : h('p.small.muted', phrases(store.get('settings')).minimumHint),
      h('ul.list.focus-cats', by.map((c) => h('li.focus-cat',
        h('div.row-between', categoryChip(c.category), h('span.small.num', D.durationLabel(c.minutes))),
        progressBar(c.minutes, maxMin, { label: `${categoryLabel(c.category)} minutes` })))),
      details({
        summary: 'Sessions', body: h('ul.list', sessions.map((r) => {
          const course = r.course_id != null ? store.courseById(r.course_id) : null;
          return h('li.list-item',
            h('div.list-item-main',
              h('span.list-item-title.num', `${D.timePart(r.started_at) || ''} · ${D.durationLabel(r.minutes)}`),
              h('div.list-item-meta', categoryChip(r.category), course ? courseChip(course) : null,
                r.completed ? chip('Ran to the end') : chip('Ended early'))),
            h('div.list-item-actions', iconButton('trash', 'Remove this session', async () => {
              const ok = await confirmDialog({ title: 'Remove this session?', message: 'It will no longer count toward today.', confirmLabel: 'Remove', danger: true });
              if (!ok) return;
              await api.remove('focus', r.id);
              store.emit('focus');
            }, { size: 'sm' })));
        })),
      }));
  }

  function weekBody(rows) {
    const { container } = words(store.get('settings'));
    const w = F.lastDays(rows, currentDay(), 7);
    if (!w.total) {
      return emptyState({ icon: 'timer', compact: true, title: 'Nothing logged this week yet', message: `Finished sessions add up here, by ${container} and by day.` });
    }
    const maxCourse = Math.max(1, ...w.byCourse.map((x) => x.minutes));
    const maxDay = Math.max(1, ...w.days.map((d) => d.minutes));
    return h('div.stack',
      h('div.row-loose',
        h('div.stat', h('span.stat-value', D.durationLabel(w.total)), h('span.stat-label', 'in 7 days')),
        h('div.stat', h('span.stat-value', w.sessions), h('span.stat-label', w.sessions === 1 ? 'session' : 'sessions'))),
      h('ul.list.focus-cats', w.byCourse.map((c) => {
        const course = c.course_id != null ? store.courseById(c.course_id) : null;
        return h('li.focus-cat',
          h('div.row-between', course ? courseChip(course) : h('span.small', `No ${container}`), h('span.small.num', D.durationLabel(c.minutes))),
          progressBar(c.minutes, maxCourse, { label: `${course ? course.code : `No ${container}`} minutes` }));
      })),
      details({
        summary: 'Day by day', body: h('ul.list.focus-cats', w.days.slice().reverse().map((d) => h('li.focus-cat',
          h('div.row-between', h('span.small', D.formatDate(d.date)), h('span.small.num', d.minutes ? D.durationLabel(d.minutes) : 'None')),
          progressBar(d.minutes, maxDay, { label: `${D.formatDate(d.date)} minutes` })))),
      }));
  }

  function alertsCard() {
    const stateEl = h('div.stack-sm');
    const drawState = () => {
      const st = notificationState();
      mount(stateEl,
        st === 'granted' ? h('p.small.muted', 'Desktop notifications are on. You will hear about the end even from another tab.')
          : st === 'denied' ? h('p.small.muted', 'Notifications are blocked in this browser, so the end shows inside Compass.')
            : st === 'unsupported' ? h('p.small.muted', 'This browser has no notifications, so the end shows inside Compass.')
              : h('div.stack-sm',
                h('p.small.muted', 'Allow desktop notifications to hear about the end from another tab. Otherwise a message appears in Compass.'),
                button('Allow notifications', async () => { await enableNotifications(); drawState(); }, { size: 'sm', icon: 'bell' })));
    };
    drawState();
    return card({
      title: 'At the end',
      body: h('div.stack',
        switchEl('Play a soft chime', soundOn(), (on) => { local.set(SOUND_KEY, on); if (on) { primeAudio(); chime({ force: true }); } }),
        stateEl,
        h('p.small.subtle', 'The timer keeps running if you switch pages. Come back here any time.')),
    });
  }
}
