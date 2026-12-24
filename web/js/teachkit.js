// teachkit.js: pure helpers for taught courses and projects (no DOM, unit-tested in tests/web/teachkit.test.mjs).
// Tasks and assessments are passed as the API returns them.

import { addDays, datePart, formatDate } from './dates.js';

export const LEAD_DAYS = 7; // write this long before an exam, grade this long after it (same as app/teaching.py)

const JOBS = [
  { job: 'write', kind: 'exam_setting', verb: 'Write' },
  { job: 'grade', kind: 'grading', verb: 'Grade' },
];
const PAPER_KINDS = new Set(JOBS.map((j) => j.kind));
const OPEN = new Set(['todo', 'doing', 'delegated']);

/** The dates suggested for a new plan, never in the past; '' when there is nothing to suggest. */
export function suggestDates(assessment, today) {
  if (assessment.postponed) return { write_by: '', grade_by: '' };
  const day = datePart(assessment.due);
  const later = (a, b) => (a > b ? a : b);
  return {
    write_by: day >= today ? later(addDays(day, -LEAD_DAYS), today) : '',
    grade_by: later(addDays(day, LEAD_DAYS), today),
  };
}

/** The writing and grading tasks of one assessment: `{write: {open, done}, grade: {open, done}}`. */
export function paperTasks(tasks, assessment) {
  return Object.fromEntries(JOBS.map(({ job, kind, verb }) => {
    const mine = (tasks || []).filter((t) => t.kind === kind && t.title === `${verb}: ${assessment.title}`
      && t.assessment_id == null && String(t.course_id) === String(assessment.course_id));
    return [job, { open: mine.find((t) => OPEN.has(t.status)) || null, done: mine.find((t) => t.status === 'done') || null }];
  }));
}

/** What the planning form starts with: an open task's own values, nothing for a finished job, else the suggestion. */
export function planValues(assessment, tasks, today) {
  const found = paperTasks(tasks, assessment);
  const suggested = suggestDates(assessment, today);
  const values = {};
  for (const { job } of JOBS) {
    const { open, done } = found[job];
    values[`${job}_by`] = open ? (open.due ? datePart(open.due) : '') : done ? '' : suggested[`${job}_by`];
    values[`${job}_min`] = open ? open.estimate_min : null;
  }
  return values;
}

/** The line under a date of the planning form. It points out an open task whose date is not the suggested one. */
export function planHint(job, assessment, tasks, today) {
  const { open, done } = paperTasks(tasks, assessment)[job];
  if (!open) return done ? 'Done. A date here adds a new task.' : 'Leave empty to skip.';
  const planned = open.due ? datePart(open.due) : '';
  const suggested = suggestDates(assessment, today)[`${job}_by`];
  if (!planned || !suggested || planned === suggested) return 'Planned already: a new date moves it.';
  return `Planned for ${formatDate(planned, 'short')}. The suggested date is now ${formatDate(suggested, 'short')}.`;
}

/**
 * The POST body for the form. An empty date skips that job (`null`), except for a task that is already open, where
 * the date is left out so the task keeps it and still takes a new estimate.
 */
export function planBody(values, assessment, tasks) {
  const found = paperTasks(tasks, assessment);
  const body = {};
  for (const { job } of JOBS) {
    const by = values[`${job}_by`];
    const minutes = values[`${job}_min`];
    if (by) body[`${job}_by`] = by;
    else if (!found[job].open) body[`${job}_by`] = null;
    if (minutes != null && minutes !== '') body[`${job}_min`] = minutes;
  }
  return body;
}

/** The open writing and grading tasks to rename when the assessment's title changes: `[{id, title}]`. */
export function renames(tasks, assessment, title) {
  if (title === assessment.title) return [];
  const found = paperTasks(tasks, assessment);
  return JOBS.filter(({ job }) => found[job].open).map(({ job, verb }) => ({ id: found[job].open.id, title: `${verb}: ${title}` }));
}

/** Office hours tied to no course: they belong to every course the user teaches. */
export const isShared = (event) => event.kind === 'office_hours' && event.course_id == null;

/** The office hours of no course that still repeat on or after `today`. */
export const sharedOfficeHours = (events, today) => (events || []).filter((e) => isShared(e) && !(e.repeat_until && e.repeat_until < today));

const byDue = (a, b) => (a.due || '9999').localeCompare(b.due || '9999') || a.id - b.id;

/** Unfinished tasks, soonest first, those without a date last. */
export function openTasks(tasks) {
  return (tasks || []).filter((t) => OPEN.has(t.status)).sort(byDue);
}

/** The soonest unfinished task still ahead of `now`, or null. A date without a time counts to the end of its day. */
export function nextDeadline(tasks, now) {
  return openTasks(tasks).find((t) => t.due && (t.due.length === 10 ? `${t.due}T23:59` : t.due) >= now) || null;
}

/**
 * Today's card for someone who teaches: the day's office hours, and writing or grading that is late or due soon.
 * `fixed`, `upcoming` and `overdue` are the lists of GET /api/today (upcoming rows are flat, overdue rows are
 * `{task}`); rows of courses in `archivedIds` are left out.
 */
export function todayTeaching({ fixed = [], upcoming = [], overdue = [], archivedIds = [] } = {}) {
  const gone = new Set(archivedIds);
  const late = overdue.map((row) => row.task).filter((t) => PAPER_KINDS.has(t.kind))
    .map((t) => ({ id: t.id, title: t.title, kind: t.kind, due: t.due, course_id: t.course_id }));
  const ahead = upcoming.filter((i) => i.source === 'task' && PAPER_KINDS.has(i.kind))
    .map((i) => ({ id: i.ref_id, title: i.title, kind: i.kind, due: i.due, course_id: i.course_id }));
  const seen = new Set();
  return {
    officeHours: fixed.filter((f) => f.kind === 'office_hours' && !f.skipped),
    due: [...late, ...ahead]
      .filter((t) => !gone.has(t.course_id) && !seen.has(t.id) && seen.add(t.id))
      .sort(byDue),
  };
}
