// store.js: tiny cached app state + pub/sub. Pure (no DOM, no fetch), so it is unit-testable.
//
// State keys filled at boot from GET /api/bootstrap:
//   settings, courses, people, today, now, onboarding, backupsDir, dataDamaged, goodBackup
// Topics views can emit/listen to after writes:
//   'tasks' 'events' 'assessments' 'courses' 'settings' 'dayplan' 'attendance'
//   'focus' 'decisions' 'people' 'flashcards' 'reviews' 'opportunities' 'resources'
// A listener on '*' hears every topic.

import { logicalToday, now as nowStr } from './dates.js';

/** `rows` (tasks or assessments) without those of archived courses. The rows themselves are not changed. */
export function withoutArchived(rows, courses) {
  const gone = new Set((courses || []).filter((c) => c.archived).map((c) => c.id));
  return (rows || []).filter((r) => !gone.has(r.course_id));
}

/** The archived courses, by code: hidden from the lists, but a student must be able to open one and bring it back. */
export function archivedOnly(courses) {
  return (courses || []).filter((c) => c.archived).sort((a, b) => String(a.code).localeCompare(String(b.code)));
}

export function createStore(initial = {}) {
  const state = { ...initial };
  const listeners = new Map(); // topic -> Set<fn>

  function on(topic, fn, opts = {}) {
    if (!listeners.has(topic)) listeners.set(topic, new Set());
    const set = listeners.get(topic);
    set.add(fn);
    const off = () => set.delete(fn);
    if (opts.signal) {
      if (opts.signal.aborted) off();
      else opts.signal.addEventListener('abort', off, { once: true });
    }
    return off;
  }

  function emit(topic, detail) {
    const run = (fn) => {
      try { fn(detail, topic); } catch (err) { console.error('[store] listener failed', topic, err); }
    };
    for (const fn of [...(listeners.get(topic) || [])]) run(fn);
    if (topic !== '*') for (const fn of [...(listeners.get('*') || [])]) run(fn);
  }

  function get(key) {
    return state[key];
  }

  /** Set one key and emit it as a topic (so `on('courses')` fires after set('courses', ...)). */
  function set(key, value) {
    state[key] = value;
    emit(key, value);
    return value;
  }

  /** Merge several keys; emits each changed key. */
  function update(partial) {
    for (const [k, v] of Object.entries(partial || {})) set(k, v);
  }

  function setting(key, fallback) {
    const s = state.settings || {};
    return s[key] === undefined || s[key] === null ? fallback : s[key];
  }

  /** `keep` is a course id to list even if archived (a form editing something that already belongs to it). */
  function courses({ includeArchived = false, keep } = {}) {
    const list = Array.isArray(state.courses) ? state.courses : [];
    return includeArchived ? list : list.filter((c) => !c.archived || String(c.id) === String(keep));
  }

  function courseById(id) {
    if (id === null || id === undefined || id === '') return null;
    return (state.courses || []).find((c) => String(c.id) === String(id)) || null;
  }

  function personById(id) {
    if (id === null || id === undefined || id === '') return null;
    return (state.people || []).find((p) => String(p.id) === String(id)) || null;
  }

  return { get, set, update, on, emit, setting, courses, courseById, personById, _state: state };
}

/** The app-wide store instance. */
export const store = createStore();

/**
 * The date Compass plans for: the logical day, matching the server's idea of today
 * (GET /api/today without ?date=). Until sleep_time (when it is after midnight) it is
 * still yesterday. Every view that needs "today" calls this, never dates.todayStr().
 */
/** The first day of the week: 0 = Sunday, 1 = Monday, 6 = Saturday (setting week_start, Monday for a new install). */
export function weekStartDay(settings = store.get('settings') || {}) {
  return [0, 6].includes(settings.week_start) ? settings.week_start : 1;
}

export function currentDay(nowValue = nowStr(), settings = store.get('settings') || {}) {
  return logicalToday(nowValue, settings.sleep_time || '23:30', settings.wake_time || '07:30');
}
