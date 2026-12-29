// todaykit.js: small pure helpers for the Today page (no DOM, unit-tested).

import { dayOfWeek, isDateStr } from './dates.js';
import { absenceTone } from './absences.js';

const plural = (n, one, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/**
 * Final toast for "Reschedule all": how many moved, over how many days, how many now need a rethink
 * (moved 3+ times) and how many failed. Mirrors the Tasks page bulk reschedule.
 */
export function rescheduleSummary({ moved = 0, spread = 0, rethink = 0, failed = 0 } = {}) {
  if (!moved && !failed) return { message: 'Nothing to move.', tone: 'info', timeout: 4000 };
  if (!moved) {
    return { message: 'Nothing could be moved just now. Try again in a moment, or move them one at a time.', tone: 'warn', timeout: 9000 };
  }
  let message = `Rescheduled ${plural(moved, 'task')} across ${plural(spread || 1, 'day')}. That's the system working.`;
  if (rethink) {
    message += ` ${rethink} of them ${rethink === 1 ? 'has' : 'have'} moved 3 or more times; open ${rethink === 1 ? 'it' : 'them'} to split, drop or ask for help.`;
  }
  if (failed) {
    message += ` ${failed} could not be moved. Try ${failed === 1 ? 'it' : 'them'} one at a time.`;
  }
  return { message, tone: failed ? 'warn' : 'success', timeout: rethink || failed ? 9000 : 5000 };
}

/** True when `dateStr` falls on settings.review_day (0 = Sunday ... 6 = Saturday). */
export function isReviewDay(dateStr, reviewDay) {
  const d = Number(reviewDay);
  if (!isDateStr(dateStr) || !Number.isInteger(d) || d < 0 || d > 6) return false;
  return dayOfWeek(dateStr) === d;
}

/**
 * Absences for a course from the Today payload's `risk` array, only when a limit is set.
 * Returns { absences, limit, tone, text: '4 of 6 absences' } or null.
 */
export function courseAbsences(risk, courseId) {
  if (courseId === null || courseId === undefined) return null;
  const r = (risk || []).find((x) => String(x.course_id) === String(courseId));
  if (!r || r.absence_limit === null || r.absence_limit === undefined) return null;
  const absences = Number(r.absences) || 0;
  const limit = Number(r.absence_limit);
  if (!Number.isFinite(limit)) return null;
  return { absences, limit, tone: absenceTone(absences, limit, r), text: `${absences} of ${limit} absences` };
}

/** A click on an attendance button: pressing the active status again clears it. */
export function attendanceClick(current, clicked) {
  const clearing = current === clicked;
  return { clearing, next: clearing ? null : clicked };
}

/** The prayer block still ahead of (or happening at) `now`, from a day's sorted `prayers`; null when none. */
export function nextPrayer(prayers, now) {
  return (prayers || []).find((p) => p && p.end > now) || null;
}

/** Which "Start here" items the stored setting marks as done, by key. The setting may hold anything. */
export function onboardingDone(stored) {
  return new Map((Array.isArray(stored.items) ? stored.items : []).map((i) => [i?.key, !!i?.done]));
}

/** Marking an assessment closes its open tasks and Undo reopens only Compass's own one: what is left to put back,
 * from its tasks before it was marked and after it is upcoming again. */
export function statusesToRestore(before, after) {
  const now = new Map(after.map((t) => [t.id, t.status]));
  return before.filter((t) => now.has(t.id) && now.get(t.id) !== t.status).map(({ id, status }) => ({ id, status }));
}

/** What `toast` is given after "Not marked yet" is answered. One tap answers it, so one tap takes it back. */
export function markedToast(status, page, undo) {
  const sent = status === 'submitted';
  return [sent ? 'Marked as submitted.' : `Marked as missed. ${page} shows what can be recovered.`,
    { tone: sent ? 'success' : 'info', action: { label: 'Undo', onClick: undo } }];
}
