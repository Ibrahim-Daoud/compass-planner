// examkit.js: pure helpers behind Today's "Exams ahead" card (no DOM, no fetch; node-tested in tests/web/examkit.test.mjs).
//
// Input: the assessments (GET /api/assessments?status=upcoming) and the study tasks (GET /api/tasks?kind=study),
// both as the API returns them. The study sessions are the ones the exam runway plans (assessment_id set, kind study).

import { addMinutes, diffDays, diffMinutes, formatDate, isDateStr } from './dates.js';
import { isStudyKind } from './rolekit.js';

export const EXAM_TYPES = ['exam', 'midterm', 'final'];

/** The courses the user takes: only these have a grade, attendance and an absence limit to audit. */
export function takenCourses(courses) {
  return (courses || []).filter((c) => isStudyKind(c.kind));
}

/**
 * The rows (assessments or exam rows) of courses the user takes, and those with no course. The dates of a taught
 * course or a project are not the user's to study for, submit or miss.
 */
export function studyOnly(rows, courses) {
  const taken = new Set(takenCourses(courses));
  const other = new Set((courses || []).filter((c) => !taken.has(c)).map((c) => c.id));
  return (rows || []).filter((r) => !other.has(r.course_id));
}

/** Whether a course page shows the due chip: a past date of a course the user does not take is not "overdue". */
export function showsDueChip(course, a, now) {
  return isStudyKind(course?.kind) || a.due >= now || isInProgress(a, now);
}
/** The line under a course's assessments: what the weights add up to, or null when none is entered. */
export function weightNote(rows) {
  const total = Math.round((rows || []).reduce((n, a) => n + (Number(a.weight) || 0), 0) * 10) / 10;
  if (!total) return null;
  if (total <= 100) return `Weights entered add up to ${total}%.`;
  return `Weights entered add up to ${total}%, more than the whole course. Check them, unless there are bonus marks.`;
}

/** The grade typed by hand, on the course form and in Triage. Grading scales differ, so no unit is assumed. */
export const CURRENT_GRADE_FIELD = {
  name: 'current_grade', label: 'Current grade', type: 'number', min: 0, max: 1000, step: 'any',
  hint: 'A number on your own scale: percent, points or GPA. Put a letter grade in the note.',
};

const graded = (v) => v.status === 'graded';

/** The mark of a graded assessment, on the course page and in the Calendar's dialog. */
export const SCORE_FIELDS = [
  { name: 'score', label: 'Score', type: 'number', min: 0, step: 'any', show: graded },
  { name: 'max_score', label: 'Out of', type: 'number', min: 0, step: 'any', show: graded, validate: (v) => (v === null || v > 0 ? null : 'Out of must be more than 0.') },
];

/** What to say after saving an upcoming date that falls before the term, usually a wrong year. It is still saved. */
export function beforeTermWarning({ due, status }, termStart) {
  if (status !== 'upcoming' || !termStart || !due || due.slice(0, 10) >= termStart) return null;
  return `Saved, but that date is before the term started (${formatDate(termStart, 'dmy')}). Check the year.`;
}

const DEFAULT_HORIZON = 21;
const NEAR_DAYS = 3;

const STALE_DAYS = 14;
const EXAM_DEFAULT_MIN = 120; // how long an exam lasts when its duration_min is empty (same as app/engine.py)

/**
 * When an assessment is over (mirrors engine.exam_end). An exam starts at `due` and lasts `duration_min` minutes, 2 hours
 * when none is set; anything else is over at `due`, and so is an exam stored with only a date (23:59) and no length.
 */
export function examEnd(a) {
  if (!a || typeof a.due !== 'string' || a.due.length <= 10 || !EXAM_TYPES.includes(a.type)) return a?.due;
  const minutes = a.duration_min || (a.due.slice(11, 16) === '23:59' ? 0 : EXAM_DEFAULT_MIN);
  return minutes ? addMinutes(a.due, minutes) : a.due;
}

/** An upcoming exam that has started and not ended. Never a postponed one: its date is to come. */
export function isInProgress(a, now) {
  if (!a || a.status !== 'upcoming' || a.postponed || typeof a.due !== 'string') return false;
  const end = examEnd(a);
  return end > a.due && diffMinutes(a.due, now) >= 0 && diffMinutes(now, end) >= 0;
}

/** The ids of the exams running now, for lists that hold tasks: their prep is not "past due" while the exam is on. */
export function runningExamIds(assessments, now) {
  return new Set((assessments || []).filter((a) => isInProgress(a, now)).map((a) => a.id));
}

/** Assessments over but still "upcoming" (mirrors engine.past_due_assessments): their prep is settled by marking them, not by a new date. */
export function awaitingMarkIds(assessments, now, courses = []) {
  return new Set(studyOnly(assessments, courses).filter((a) => a.status === 'upcoming' && !a.postponed && typeof a.due === 'string' && examEnd(a) < now).map((a) => a.id));
}

/** "In progress until 11:00". */
export function inProgressLabel(a) {
  return `In progress until ${examEnd(a).slice(11, 16)}`;
}

/** An exam still marked upcoming whose date passed more than two weeks ago: old clutter, not something to count down to. */
export function isStaleExam(a, now) {
  if (!a || typeof a.due !== 'string' || !isDateStr(a.due.slice(0, 10))) return false;
  return diffDays(now, a.due) < -STALE_DAYS;
}

/** True once there is nothing left to count down to: a dated exam whose time has gone, or a long-stale postponed one. */
function isOver(a, now) {
  if (a.postponed) return isStaleExam(a, now);
  if (typeof a.due !== 'string' || !isDateStr(a.due.slice(0, 10))) return true;
  return a.due.length > 10 ? diffMinutes(now, examEnd(a)) < 0 : diffDays(now, a.due) < 0;
}

/**
 * Study's "Exam countdowns": every exam still to come or in progress, nearest first, with the days from `today` (the logical day).
 * Each row is the assessment plus `days`; a postponed exam has `days` null (its date is to come) and is listed last.
 */
export function examCountdowns(assessments, now, today) {
  return (assessments || []).filter((a) => a && !isOver(a, now))
    .map((a) => ({ ...a, days: a.postponed ? null : diffDays(today, a.due), inProgress: isInProgress(a, now) }))
    .sort((x, y) => (Boolean(x.postponed) - Boolean(y.postponed)) || String(x.due).localeCompare(String(y.due)) || x.id - y.id);
}

function whenLabel(days) {
  if (days <= 0) return 'Today';
  if (days === 1) return 'Tomorrow';
  return `In ${days} days`;
}

function sessionsOf(tasks, assessmentId) {
  const mine = (tasks || []).filter((t) => t && t.assessment_id === assessmentId && t.kind === 'study' && t.status !== 'dropped');
  const open = mine.filter((t) => t.status === 'todo' || t.status === 'doing')
    .sort((a, b) => String(a.planned_date || '9999').localeCompare(String(b.planned_date || '9999')) || a.id - b.id);
  return { done: mine.filter((t) => t.status === 'done').length, total: mine.length, next: open[0] || null };
}

function sessionsText({ done, total }) {
  if (!total) return '';
  if (done === total) return total === 1 ? 'Study session done' : `All ${total} study sessions done`;
  return `${done} of ${total} study ${total === 1 ? 'session' : 'sessions'} done`;
}

/**
 * The exams, midterms and finals still ahead or in progress, nearest first, each with a countdown label and how many of its study
 * sessions are done. A postponed exam (date to come) comes last. An exam that has ended is left out: Today's
 * "Not marked yet" card handles those. Exams more than `horizon` days away are left out too.
 * Row: { id, title, course_id, type, due, weight, days, when, near, inProgress, until, postponed, confirmed,
 * sessions: {done, total}, sessionsText, nextTask }; nextTask is the earliest open study session (the one to start now),
 * or null (also while the exam is in progress).
 * Days are counted from `today`, the logical day (after midnight it is still yesterday until sleep time).
 */
export function examsAhead(assessments, tasks, now, { horizon = DEFAULT_HORIZON, today = now } = {}) {
  const rows = [];
  for (const a of assessments || []) {
    if (!a || a.status !== 'upcoming' || !EXAM_TYPES.includes(a.type)) continue;
    const postponed = Boolean(a.postponed);
    let days = null;
    if (isOver(a, now)) continue;
    if (!postponed) {
      days = diffDays(today, a.due);
      if (days > horizon) continue;
    }
    const sessions = sessionsOf(tasks, a.id);
    const { next, ...counts } = sessions;
    const inProgress = isInProgress(a, now);
    rows.push({
      id: a.id, title: a.title, course_id: a.course_id, type: a.type, due: a.due, weight: a.weight ?? null,
      days, when: postponed ? 'Date to come' : inProgress ? 'In progress' : whenLabel(days), near: !postponed && days <= NEAR_DAYS,
      inProgress, until: inProgress ? examEnd(a).slice(11, 16) : null,
      postponed, confirmed: a.confirmed !== 0 && a.confirmed !== false, sessions: counts, nextTask: inProgress ? null : next,
      sessionsText: sessionsText(counts),
    });
  }
  return rows.sort((x, y) => (x.postponed - y.postponed) || String(x.due).localeCompare(String(y.due)) || x.id - y.id);
}

/**
 * The days from `today` to the last dated exam in `exams` (rows of examsAhead), each with that day's study sessions and
 * exams; days with neither are left out. An open session from an earlier day is listed under today as `missed`. Done
 * sessions stay on their own day. Sessions of nearer exams come first.
 * Day: { date, exams: [{id, title, course_id, time}], sessions: [{taskId, examId, examTitle, course_id, done, missed}] }.
 */
export function studyPlan(exams, tasks, today) {
  const dated = (exams || []).filter((x) => !x.postponed);       // examsAhead's order: nearest first
  if (!dated.length) return [];
  const days = new Map();
  const dayOf = (date) => {
    if (!days.has(date)) days.set(date, { date, exams: [], sessions: [] });
    return days.get(date);
  };
  for (const x of dated) {
    dayOf(x.due.slice(0, 10)).exams.push({ id: x.id, title: x.title, course_id: x.course_id, time: x.due.slice(11, 16) });
    if (x.inProgress) continue;                 // nothing left to study for it
    for (const t of tasks || []) {
      if (!t || t.assessment_id !== x.id || t.kind !== 'study' || !t.planned_date) continue;
      const done = t.status === 'done';
      if (!done && t.status !== 'todo' && t.status !== 'doing') continue;
      const missed = !done && t.planned_date < today;
      if (done && t.planned_date < today) continue;
      dayOf(missed ? today : t.planned_date).sessions.push({ taskId: t.id, examId: x.id, examTitle: x.title, course_id: x.course_id, done, missed });
    }
  }
  return [...days.values()].sort((a, b) => a.date.localeCompare(b.date));
}
