// Pure helpers for "one day of a weekly block" (V3-IDEAS 9): no DOM, node-tested in tests/web/occurrencekit.test.mjs.
// An occurrence is a calendar or Today item of a weekly event. Its `date` and `key` are always the ORIGINAL day, even
// when that day was moved, so the API address (`events/<id>/occurrences/<date>`) never changes.

import * as D from './dates.js';

/** The server's note for skipping a class that counts (Moodle keeps its own record). */
export const ABSENCE_NOTE = 'This counts as an absence in Moodle; Compass only changes your plan.';

/** Store topics to emit after any change to one day. */
export const TOPICS = ['events', 'attendance'];

/** `event:12:2026-10-19` -> `{ eventId: 12, date: '2026-10-19' }`, or null. */
export function parseKey(key) {
  const m = /^event:(\d+):(\d{4}-\d{2}-\d{2})$/.exec(String(key || ''));
  return m ? { eventId: Number(m[1]), date: m[2] } : null;
}

/** The facts the dialogs need from a calendar or Today item. Null for anything that is not an event occurrence. */
export function occurrenceOf(item) {
  if (!item || (item.source && item.source !== 'event')) return null;
  const parsed = parseKey(item.key);
  const eventId = item.event_id ?? item.ref_id ?? (parsed && parsed.eventId);
  const date = item.date || (parsed && parsed.date);
  if (eventId == null || !date) return null;
  return {
    eventId: Number(eventId),
    date,
    title: item.title || 'This block',
    recurring: !!item.recurring,
    skipped: !!item.skipped,
    moved: !!item.moved,
    start: item.start,
    end: item.end,
    originalStart: item.original_start || null,
    originalEnd: item.original_end || null,
    required: !!item.required,
    kind: item.kind || null,
    allDay: !!item.all_day,
  };
}

/** Only an occurrence of a weekly event can be skipped or moved by itself. */
export function canChangeDay(occ) {
  return !!occ && occ.recurring && !occ.allDay;
}

/** Skipping a required lecture or lab still counts in Moodle (the note is shown, never hidden). */
export function countsAsAbsence(occ) {
  return !!occ && occ.required && (occ.kind === 'lecture' || occ.kind === 'lab');
}

/** `normal`, `skipped` or `moved`. */
export function stateOf(occ) {
  if (occ && occ.skipped) return 'skipped';
  if (occ && occ.moved) return 'moved';
  return 'normal';
}

/** `occurrences/<date>` path for the API (without the leading `/api/`). */
export function path(occ) {
  return `events/${occ.eventId}/occurrences/${occ.date}`;
}

/** The time a day normally has, for "Back to the usual time" and the ghost. */
export function usualRange(occ) {
  if (occ.moved && occ.originalStart) return D.formatRange(occ.originalStart, occ.originalEnd || occ.originalStart);
  return D.formatRange(occ.start, occ.end);
}

/** One line under the dialog title: the day and its time, and what is different about it. */
export function summaryLine(occ) {
  const day = D.formatDate(occ.date);
  if (occ.skipped) return `${day}, ${usualRange(occ)}. Skipped.`;
  if (occ.moved) return `${D.formatDate(D.datePart(occ.start))}, ${D.formatRange(occ.start, occ.end)}. Moved from ${day}, ${usualRange(occ)}.`;
  return `${day}, ${D.formatRange(occ.start, occ.end)}. Repeats every week.`;
}

/** Starting values of the "Change time" form. */
export function moveDefaults(occ) {
  return {
    date: D.datePart(occ.start),
    start_time: D.timePart(occ.start),
    end_time: D.timePart(occ.end),
  };
}

/** A problem with the form values, or null. The server checks the rest. */
export function moveProblem(v) {
  if (!v || !v.date) return 'Pick the day.';
  if (!v.start_time || !v.end_time) return 'Add a start and an end time.';
  if (v.end_time <= v.start_time) return 'The end has to be after the start.';
  return null;
}

/** The body for `POST events/<id>/occurrences/<date>` from the form values. */
export function moveBody(v) {
  return { action: 'move', start: `${v.date}T${v.start_time}`, end: `${v.date}T${v.end_time}` };
}

/** A label for the ghost and the Today row: "Skipped today" on today, else "Skipped". */
export function skippedLabel(isToday) {
  return isToday ? 'Skipped today' : 'Skipped';
}

/** Short text for the "moved" marker; the title attribute says where it came from. */
export function movedTitle(occ) {
  return occ.moved ? `Moved from ${D.formatDate(occ.date)} ${usualRange(occ)}` : '';
}

function withWarnings(base, res) {
  const warnings = (res && res.warnings) || [];
  return warnings.length ? `${base} ${warnings.join(' ')}` : base;
}

/** Toast text after a change. `res` is the API answer ({ summary, warnings, notes }). */
export function doneMessage(action, occ, res) {
  const day = D.formatDate(occ.date);
  if (action === 'skip') {
    const base = `Skipped ${occ.title} on ${day}.`;
    return countsAsAbsence(occ) ? `${base} ${ABSENCE_NOTE}` : base;
  }
  if (action === 'restore') return `${occ.title} is back on ${day}.`;
  return withWarnings(`Moved ${occ.title}, ${day}.`, res);
}
