// Pure logic for "Start a new term" (web/js/newterm.js). No DOM, so node can test it.

import { addDays, formatDate } from './dates.js';

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const clean = (v) => String(v ?? '').trim().replace(/\s+/g, ' ');
const many = (n, one) => `${n} ${n === 1 ? one : `${one}s`}`;

function isDate(v) {
  if (!DATE.test(v)) return false;
  const d = new Date(`${v}T00:00:00Z`);
  return !Number.isNaN(d.getTime()) && d.toISOString().slice(0, 10) === v;
}

/** The dialog's values as the body of POST /api/terms/rollover. */
export function rolloverBody(form) {
  return {
    old_name: clean(form.oldName),
    old_end: clean(form.oldEnd),
    name: clean(form.name),
    start: clean(form.start),
    end: clean(form.end),
    archive_ids: [...(form.archiveIds || [])].map(Number),
    end_event_ids: [...(form.endEventIds || [])].map(Number),
  };
}

/** The same rules as the server, as {field: message}. Empty when the body can be sent. */
export function validateRollover(body) {
  const out = {};
  if (body.old_name.length > 60) out.old_name = 'Use at most 60 characters.';
  if (!isDate(body.old_end)) out.old_end = 'Enter the last day of the old term.';
  if (!body.name) out.name = 'Give the new term a name.';
  else if (body.name.length > 60) out.name = 'Use at most 60 characters.';
  if (!isDate(body.start)) out.start = 'Enter the first day of the new term.';
  else if (isDate(body.old_end) && body.start <= body.old_end) out.start = 'Must be after the old term’s last day.';
  if (!isDate(body.end)) out.end = 'Enter the last day of the new term.';
  else if (isDate(body.start) && body.end <= body.start) out.end = 'Must be after the first day.';
  return out;
}

/** Split a server message like "start: must be ..." into {field, text}; field is null when it names none. */
export function errorField(message) {
  const m = /^(old_name|old_end|name|start|end|archive_ids|end_event_ids): (.+)$/s.exec(String(message || ''));
  return m ? { field: m[1], text: m[2] } : { field: null, text: String(message || 'Something went wrong.') };
}

/** What is still ahead in one course, for the archive list. */
export function workAhead(container) {
  const parts = [];
  if (container.open_tasks) parts.push(many(container.open_tasks, 'open task'));
  for (const a of container.upcoming || []) parts.push(`${a.title} (due ${formatDate(a.due, 'dm')})`);
  return parts.length ? parts.join(', ') : 'Nothing left to do';
}

/** What pressing the last button will do. `choices` is {archive_ids, end_event_ids}. */
export function summaryLines(preview, choices) {
  const archive = new Set(choices.archive_ids);
  const stop = new Set(choices.end_event_ids);
  const name = (c) => c.code || c.title;
  const gone = preview.containers.filter((c) => archive.has(c.id));
  const kept = preview.containers.filter((c) => !archive.has(c.id));
  const lines = [gone.length ? `Archived: ${gone.map(name).join(', ')}` : 'No course is archived.'];
  if (kept.length) lines.push(`Kept: ${kept.map(name).join(', ')}`);
  const tasks = gone.reduce((n, c) => n + c.open_tasks, 0);
  const due = gone.reduce((n, c) => n + c.upcoming.length, 0);
  if (tasks || due) {
    lines.push(`Still ahead in archived courses: ${many(tasks, 'open task')}, ${many(due, 'upcoming deadline')}.`);
  }
  const events = preview.loose_events.filter((e) => stop.has(e.id));
  if (events.length) lines.push(`Ends with the old term: ${events.map((e) => e.title).join(', ')}`);
  lines.push('Nothing is deleted, and a backup is saved first.');
  return lines;
}

// ------------------------------------------------------------- the banner on Today and the past terms in Settings

/** "Not now" hides the new-term banner for this many days. */
export const SNOOZE_DAYS = 14;

/** What to remember when the banner is dismissed on `today` for the term that ended on `termEnd`. */
export function snoozeRecord(today, termEnd) {
  return { on: today, end: termEnd };
}

export function isSnoozed(record, today, termEnd) {
  const on = record && record.end === termEnd ? String(record.on) : '';
  return isDate(on) && today >= on && today < addDays(on, SNOOZE_DAYS);
}

/** The courses that were archived when the term called `name` was closed. */
export function archivedOfTerm(courses, name) {
  return courses.filter((c) => c.archived && c.term === name);
}
