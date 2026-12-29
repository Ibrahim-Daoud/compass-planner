// focuscore.js: pure maths for the Focus timer (no DOM, no fetch, unit-tested).
// A session never counts ticks. It stores the start timestamp, the milliseconds spent paused,
// and the moment a pause began, so the remaining time is always derived from Date.now().

import { addDays, formatDate } from './dates.js';

export const MIN = 60 * 1000;
export const MIN_MINUTES = 1;
export const MAX_MINUTES = 240;
/** If a session ended more than this long ago when we noticed, ask instead of logging blindly. */
export const STALE_AFTER_MS = 2 * MIN;
/** The tick records a heartbeat (`lastSeen`); it is written to storage at most this often. */
export const HEARTBEAT_MS = 5 * 1000;
/** If we have not seen the clock tick for this long, the computer slept or the page was closed. */
export const GAP_MS = 90 * 1000;

/** Clamp a custom length to something sensible (whole minutes, 1..240). */
export function clampMinutes(value, fallback = 25) {
  const n = Math.round(Number(value));
  if (!Number.isFinite(n)) return fallback;
  return Math.min(MAX_MINUTES, Math.max(MIN_MINUTES, n));
}

/** A fresh running session. `startedAt` is the wall-time string the server stores. */
export function newSession({
  nowMs, plannedMin, taskId = null, courseId = null, category = 'academic', label = '', startedAt = '',
}) {
  return {
    v: 1,
    id: `${nowMs}-${Math.random().toString(36).slice(2, 7)}`,
    startMs: nowMs,
    plannedMin: clampMinutes(plannedMin),
    pausedMs: 0,
    pausedAt: null,
    stale: false,
    interrupted: false,
    lastSeen: nowMs,
    taskId: taskId === null || taskId === undefined || taskId === '' ? null : Number(taskId),
    courseId: courseId === null || courseId === undefined || courseId === '' ? null : Number(courseId),
    category: category || 'academic',
    label: String(label || ''),
    startedAt: String(startedAt || ''),
  };
}

/** Validate something read back from localStorage. Returns a clean session or null. */
export function sanitize(raw) {
  if (!raw || typeof raw !== 'object') return null;
  const startMs = Number(raw.startMs);
  const plannedMin = Number(raw.plannedMin);
  if (!Number.isFinite(startMs) || !Number.isFinite(plannedMin) || plannedMin < 1) return null;
  const pausedMs = Number(raw.pausedMs);
  const pausedAt = raw.pausedAt === null || raw.pausedAt === undefined ? null : Number(raw.pausedAt);
  const lastSeen = raw.lastSeen === null || raw.lastSeen === undefined ? null : Number(raw.lastSeen);
  return {
    v: 1,
    id: String(raw.id || startMs),
    startMs,
    plannedMin: clampMinutes(plannedMin),
    pausedMs: Number.isFinite(pausedMs) && pausedMs > 0 ? pausedMs : 0,
    pausedAt: Number.isFinite(pausedAt) ? pausedAt : null,
    stale: !!raw.stale,
    interrupted: !!raw.interrupted,
    lastSeen: Number.isFinite(lastSeen) ? lastSeen : null,
    taskId: raw.taskId === null || raw.taskId === undefined ? null : Number(raw.taskId),
    courseId: raw.courseId === null || raw.courseId === undefined ? null : Number(raw.courseId),
    category: String(raw.category || 'academic'),
    label: String(raw.label || ''),
    startedAt: String(raw.startedAt || ''),
  };
}

export const isPaused = (s) => s.pausedAt !== null && s.pausedAt !== undefined;

/** Milliseconds of actual focus so far (time spent paused is excluded). */
export function elapsedMs(s, nowMs) {
  const end = isPaused(s) ? s.pausedAt : nowMs;
  return Math.max(0, end - s.startMs - s.pausedMs);
}

export function remainingMs(s, nowMs) {
  return Math.max(0, s.plannedMin * MIN - elapsedMs(s, nowMs));
}

export function isDone(s, nowMs) {
  return !isPaused(s) && elapsedMs(s, nowMs) >= s.plannedMin * MIN;
}

/** The moment a running session reaches its planned length. null while paused. */
export function endsAtMs(s) {
  if (isPaused(s)) return null;
  return s.startMs + s.pausedMs + s.plannedMin * MIN;
}

/** True when a running session ended long enough ago that we were clearly not watching. */
export function isStale(s, nowMs) {
  const end = endsAtMs(s);
  return end !== null && nowMs - end > STALE_AFTER_MS;
}

/** Record that the clock was seen alive at `nowMs`. */
export function touch(s, nowMs) {
  return { ...s, lastSeen: nowMs };
}

/** True when the heartbeat should be written to storage again (throttled to HEARTBEAT_MS). */
export function shouldPersistHeartbeat(lastWriteMs, nowMs) {
  return !Number.isFinite(lastWriteMs) || nowMs - lastWriteMs >= HEARTBEAT_MS;
}

/**
 * A running session whose heartbeat is older than GAP_MS: the computer slept, or the page was closed.
 * Sessions saved before heartbeats existed (lastSeen null) are never flagged here.
 */
export function isInterrupted(s, nowMs) {
  if (isPaused(s) || s.stale || s.lastSeen === null || s.lastSeen === undefined) return false;
  return nowMs - s.lastSeen > GAP_MS;
}

/** Minutes actually seen before the gap (focus time up to the last heartbeat, never above the plan). */
export function seenMinutes(s) {
  const seenAt = Number.isFinite(s.lastSeen) ? s.lastSeen : s.startMs;
  const ms = Math.min(s.plannedMin * MIN, Math.max(0, seenAt - s.startMs - s.pausedMs));
  return Math.round(ms / MIN);
}

/** Flag a session as interrupted so the "how much would you like to log?" flow opens. */
export function markInterrupted(s) {
  return { ...s, stale: true, interrupted: true };
}

export function pause(s, nowMs) {
  if (isPaused(s)) return s;
  return { ...s, pausedAt: nowMs };
}

export function resume(s, nowMs) {
  if (!isPaused(s)) return s;
  return { ...s, pausedMs: s.pausedMs + Math.max(0, nowMs - s.pausedAt), pausedAt: null, lastSeen: nowMs };
}

/**
 * Minutes to log. A session that ran to the end logs its planned length; ending early logs the
 * minutes actually spent (rounded, so 24 min 40 s reads as 25). Under half a minute logs 0.
 */
export function loggedMinutes(s, nowMs, completed) {
  if (completed) return s.plannedMin;
  return Math.min(s.plannedMin, Math.max(0, Math.round(elapsedMs(s, nowMs) / MIN)));
}

/** "24:59" (or "1:05:00" from an hour up). Rounds up so the clock never shows 0:00 early. */
export function formatClock(ms) {
  const total = Math.max(0, Math.ceil(ms / 1000));
  const hh = Math.floor(total / 3600);
  const mm = Math.floor((total % 3600) / 60);
  const ss = total % 60;
  const p = (n) => String(n).padStart(2, '0');
  return hh ? `${hh}:${p(mm)}:${p(ss)}` : `${p(mm)}:${p(ss)}`;
}

/** Text for the small "running focus" chip in the shell, or null when nothing is running. */
export function chipText(s, nowMs) {
  if (!s) return null;
  if (s.stale) return 'Focus: log it';
  const clock = formatClock(remainingMs(s, nowMs));
  return isPaused(s) ? `Focus ${clock} paused` : `Focus ${clock}`;
}

/** Plain-language remaining time for screen readers: "12 minutes left". */
export function spokenRemaining(ms) {
  const min = Math.ceil(ms / MIN);
  if (min <= 0) return 'Time is up';
  return min === 1 ? 'About a minute left' : `${min} minutes left`;
}

/** Fraction 0..1 of the planned length that has passed. */
export function progressOf(s, nowMs) {
  return Math.min(1, elapsedMs(s, nowMs) / (s.plannedMin * MIN));
}

/** Sum focus rows (as the API returns them) by category. Returns [{category, minutes, sessions}] largest first. */
export function totalsByCategory(rows) {
  const map = new Map();
  for (const r of rows || []) {
    const cat = r.category || 'academic';
    const cur = map.get(cat) || { category: cat, minutes: 0, sessions: 0 };
    cur.minutes += Number(r.minutes) || 0;
    cur.sessions += 1;
    map.set(cat, cur);
  }
  return [...map.values()].sort((a, b) => b.minutes - a.minutes);
}

/** Today's minimum: a logged academic session of 20+ minutes. */
export function coversMinimum(rows, min = 20) {
  return (rows || []).some((r) => (r.category || 'academic') === 'academic' && Number(r.minutes) >= min);
}

/**
 * Focus rows (as the API returns them) for the `n` days ending on `today`, oldest day first.
 * Returns { total, sessions, days: [{date, minutes}], byCourse: [{course_id, minutes, sessions}] }, courses largest
 * first (course_id null: sessions with no course). Rows outside the window are ignored.
 */
export function lastDays(rows, today, n = 7) {
  const days = [];
  for (let i = n - 1; i >= 0; i -= 1) days.push({ date: addDays(today, -i), minutes: 0 });
  const byDate = new Map(days.map((d) => [d.date, d]));
  const courses = new Map();
  let total = 0;
  let sessions = 0;
  for (const r of rows || []) {
    const day = byDate.get(String(r.started_at || '').slice(0, 10));
    if (!day) continue;
    const minutes = Number(r.minutes) || 0;
    day.minutes += minutes;
    total += minutes;
    sessions += 1;
    const key = r.course_id ?? null;
    const cur = courses.get(key) || { course_id: key, minutes: 0, sessions: 0 };
    cur.minutes += minutes;
    cur.sessions += 1;
    courses.set(key, cur);
  }
  return { total, sessions, days, byCourse: [...courses.values()].sort((a, b) => b.minutes - a.minutes) };
}

/** Labels for the task picker. A weekly quiz gives several tasks of one name, so those carry their due date. */
export function taskLabels(tasks) {
  const names = tasks.map((t) => `${t.title}${t.course_code ? ` · ${t.course_code}` : ''}`);
  const seen = new Map();
  for (const name of names) seen.set(name, (seen.get(name) || 0) + 1);
  return names.map((name, i) => (seen.get(name) > 1 && tasks[i].due ? `${name} · due ${formatDate(tasks[i].due)}` : name));
}

/** The task picker's order: prep for what is over and only needs marking comes after everything still ahead. */
export function awaitingLast(tasks, awaitingIds) {
  const over = (t) => (awaitingIds.has(t.assessment_id) ? 1 : 0);
  return [...tasks].sort((a, b) => over(a) - over(b));
}
