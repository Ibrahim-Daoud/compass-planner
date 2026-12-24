// reminders.js: global reminder scheduler.
// Polls GET /api/reminders?hours=48 every 5 minutes, schedules each fire time with
// setTimeout, and shows a desktop Notification (when allowed and the tab is hidden)
// or an in-app toast. Fired keys are remembered in localStorage so a reload does not
// repeat them. While the server shows exam, quiz and assignment alerts as Windows notifications (GET alerts: windows.active),
// the browser leaves those out, so the same alert never appears twice; classes, tasks and events stay here.

import { api, asList } from './api.js';
import { toast, local } from './ui.js';
import { wallMs, now as nowStr, relative } from './dates.js';
import { selectReminders } from './reminderpick.js';
import { serverCovers } from './alertskit.js';

const POLL_MS = 5 * 60 * 1000;
const timers = new Map();
let pollTimer = null;
let started = false;

const KIND_LABEL = {
  exam: 'Exam', midterm: 'Midterm', final: 'Final', quiz: 'Quiz', assignment: 'Assignment',
  lab_report: 'Lab report', project: 'Project', presentation: 'Presentation',
  lecture: 'Class', lab: 'Lab', attendance: 'Class', task: 'Task', event: 'Event', meeting: 'Meeting',
};

function firedSet() {
  return new Set(local.get('reminders.fired', []));
}

function markFired(key) {
  const list = local.get('reminders.fired', []);
  list.push(key);
  local.set('reminders.fired', list.slice(-300));
}

/** Normalise one reminder from the API into { key, fireAt, title, when, kind, href }. */
export function normalizeReminder(r) {
  const fireAt = r.fire_at || r.fire || r.at || r.time;
  const when = r.due || r.start || r.when || null;
  const kind = r.type || r.kind || r.source || 'reminder';
  const key = r.key || `${r.source || kind}:${r.ref_id ?? r.id ?? r.title}:${fireAt}`;
  let href = null;
  if (r.source === 'task') href = '#/tasks';
  else if (r.type === 'attendance') href = '#/today';
  else if (r.source === 'assessment' && r.course_id) href = `#/courses/${r.course_id}`;
  else if (r.source === 'event') href = '#/calendar';
  return { key, fireAt, title: r.title || 'Reminder', text: r.text || null, when, kind, href, raw: r };
}

export function reminderText(rem, now = nowStr()) {
  const label = KIND_LABEL[rem.kind] || '';
  const rel = rem.when ? relative(rem.when, now) : '';
  // The server sends a ready phrase ("Quiz: Quiz 3", "Class starts: SW 614 Lecture").
  const base = rem.text || `${label ? `${label}: ` : ''}${rem.title}`;
  return `${base}${rel ? ` · ${rel}` : ''}`;
}

function fire(rem, { preferNotification = false } = {}) {
  timers.delete(rem.key);
  const fired = firedSet();
  if (fired.has(rem.key)) return;
  markFired(rem.key);
  const body = reminderText(rem);
  const canNotify = 'Notification' in window && Notification.permission === 'granted';
  if (canNotify && (preferNotification || document.visibilityState !== 'visible')) {
    try {
      const n = new Notification('Compass reminder', { body, tag: rem.key, silent: false });
      n.onclick = () => {
        window.focus();
        if (rem.href) location.hash = rem.href;
        n.close();
      };
      return;
    } catch { /* fall through to toast */ }
  }
  toast(body, {
    title: 'Reminder',
    timeout: 15000,
    action: rem.href ? { label: 'Open', onClick: () => { location.hash = rem.href; } } : null,
  });
}

export async function pollReminders() {
  let list;
  try {
    list = asList(await api.get('reminders', { hours: 48 }, { quiet: true }));
  } catch {
    return; // server down: the api layer already told the user once
  }
  let windows = null;
  try {
    windows = (await api.get('alerts', undefined, { quiet: true })).windows;
  } catch { /* no alerts route: the browser keeps all of its reminders */ }
  const fired = firedSet();
  const nowMs = wallMs(nowStr());
  const rems = list.map(normalizeReminder).filter((rem) => !serverCovers(rem, windows));
  const { showNow, silent, schedule } = selectReminders(rems, nowMs, {
    wallMs, skip: (key) => fired.has(key) || timers.has(key), scheduleWithinMs: POLL_MS + 60000,
  });
  // Older leads (and anything too late to matter) are marked fired without a message.
  for (const rem of silent) markFired(rem.key);
  for (const rem of showNow) fire(rem);
  for (const { rem, delayMs } of schedule) timers.set(rem.key, setTimeout(() => fire(rem), delayMs));
}

export function startReminders() {
  if (started) return;
  started = true;
  pollReminders();
  pollTimer = setInterval(pollReminders, POLL_MS);
  document.addEventListener('visibilitychange', () => {
    if (document.visibilityState === 'visible') pollReminders();
  });
}

export function stopReminders() {
  clearInterval(pollTimer);
  for (const t of timers.values()) clearTimeout(t);
  timers.clear();
  started = false;
}

/** 'granted' | 'denied' | 'default' | 'unsupported' */
export function notificationState() {
  return 'Notification' in window ? Notification.permission : 'unsupported';
}

/** Ask for desktop notifications (call from a click). Resolves with the new state. */
export async function enableNotifications() {
  if (!('Notification' in window)) {
    toast('This browser does not support desktop notifications. Reminders will show inside Compass.', { tone: 'warn' });
    return 'unsupported';
  }
  const state = await Notification.requestPermission();
  if (state === 'granted') toast('Desktop reminders are on.', { tone: 'success' });
  else if (state === 'denied') toast('Notifications are blocked. Reminders will show inside Compass instead.', { tone: 'warn' });
  return state;
}

/** Fire a sample reminder now. */
export function testReminder() {
  const at = nowStr();
  fire({ key: `test:${Date.now()}`, fireAt: at, title: 'This is how reminders look', when: null, kind: 'reminder', href: null },
    { preferNotification: true });
}
