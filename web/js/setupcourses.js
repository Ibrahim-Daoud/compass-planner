// Pure helpers for the setup wizard's "Your courses" step: blank rows, cleaning what was typed, and the API payloads.
// No DOM here so it can be tested with node.

import * as D from './dates.js';
import { isStudyKind, isWorkKind } from './rolekit.js';

export const BLANK_ROWS = 3;

export function blankRow() {
  return { code: '', title: '', instructor: '', credits: '', absence_limit: '' };
}

export function blankRows(n = BLANK_ROWS) {
  return Array.from({ length: n }, blankRow);
}

/** A row nobody has typed in. */
export function isEmptyRow(row) {
  return !['code', 'title', 'instructor', 'credits', 'absence_limit'].some((k) => String(row[k] ?? '').trim() !== '');
}

function wholeNumber(text, label) {
  const t = String(text ?? '').trim();
  if (t === '') return { value: null };
  if (!/^\d+$/.test(t)) return { error: `${label} must be a whole number` };
  return { value: Number(t) };
}

/** Credits differ between systems (3, 7.5, 30), and many countries type a fraction with a comma. */
function creditCount(text) {
  const t = String(text ?? '').trim().replace(',', '.');
  if (t === '') return { value: null };
  if (!/^\d+(\.\d+)?$/.test(t)) return { error: 'Credits must be a number' };
  const n = Number(t);
  return n > 120 ? { error: 'Credits must be 120 or less' } : { value: n };
}

/**
 * Turn the typed rows into payloads for POST /api/courses. Empty rows are skipped.
 * A row needs a code; the title falls back to the code. Returns { courses, errors } where errors is a list of
 * "Row 2: ..." strings (nothing should be posted while there are errors).
 * `kind` is the container kind for rows that carry none; without either the server's default (lecture) applies.
 */
export function courseRowsToPayloads(rows, existingCodes = [], { kind, missing = 'add a course code' } = {}) {
  const courses = [];
  const errors = [];
  const seen = new Set(existingCodes.map((c) => String(c).trim().toLowerCase()));
  rows.forEach((row, i) => {
    if (isEmptyRow(row)) return;
    const label = `Row ${i + 1}`;
    const code = String(row.code ?? '').trim();
    if (!code) { errors.push(`${label}: ${missing}`); return; }
    const key = code.toLowerCase();
    if (seen.has(key)) { errors.push(`${label}: ${code} is already added`); return; }
    const credits = creditCount(row.credits);
    const limit = wholeNumber(row.absence_limit, 'Absence limit');
    if (credits.error || limit.error) { errors.push(`${label}: ${credits.error || limit.error}`); return; }
    seen.add(key);
    const payload = { code, title: String(row.title ?? '').trim() || code };
    const instructor = String(row.instructor ?? '').trim();
    if (instructor) payload.instructor = instructor;
    if (credits.value !== null) payload.credits = credits.value;
    if (limit.value !== null) payload.absence_limit = limit.value;
    if (row.kind || kind) payload.kind = row.kind || kind;
    courses.push(payload);
  });
  return { courses, errors };
}

/** Why the course form should not save: another current course you take has this code and type (a lab may share its
 * lecture's code; an archived one may be taken again; a teacher may run two sections). `editing` is the course being
 * changed, if any. */
export function duplicateCodeProblem({ code, kind, archived }, courses, editing = null) {
  const key = (v) => String(v ?? '').trim().toLowerCase();
  const unchanged = editing && !editing.archived && key(editing.code) === key(code) && editing.kind === kind;
  if (!isStudyKind(kind) || archived || unchanged) return null;
  const same = (courses || []).find((c) => !c.archived && c.id !== editing?.id && c.kind === kind && key(c.code) === key(code));
  return same ? `You already have ${same.code} of this type. Open that one, or give this one a different code.` : null;
}

// ---------------------------------------------------------------- the last step

/** What the last setup screen says. Someone who already added courses or projects is sent to them, not told Compass is empty. */
export function doneScreen({ name, count, containers }) {
  const lead = `That is everything${name ? `, ${name}` : ''}.`;
  if (count > 0) return { added: true, lead };
  return { added: false, lead: `${lead} Compass is empty until you add your ${containers}, which takes a few minutes.` };
}

// ---------------------------------------------------------------- the "Your exams" step

const EXAM_KINDS = [['midterm', 'Midterm'], ['final', 'Final']];

/** One entry per exam still unknown: every course you take that is not archived, without that kind of exam yet. */
export function examsToAsk(courses, assessments) {
  const have = new Set(assessments.map((a) => `${a.course_id}:${a.type}`));
  return courses.filter((c) => !c.archived && isStudyKind(c.kind)).flatMap((c) => EXAM_KINDS
    .filter(([type]) => !have.has(`${c.id}:${type}`))
    .map(([type, label]) => ({ courseId: c.id, code: c.code, type, label })));
}

/**
 * Turn the typed dates into payloads for POST /api/assessments. A row with neither date nor time is skipped;
 * without a time the server files the exam at the end of that day. A date before `today` is questioned, since it is
 * far more often a wrong year than an exam to record. Returns { exams, errors }.
 */
export function examRowsToPayloads(rows, { today = '' } = {}) {
  const exams = [];
  const errors = [];
  for (const row of rows) {
    if (!row.date) {
      if (row.time) errors.push(`${row.code} ${row.label.toLowerCase()}: add the date`);
      continue;
    }
    if (today && row.date < today) {
      errors.push(`${row.code} ${row.label.toLowerCase()}: that date has passed. Check the year, or leave it empty if the exam is over`);
      continue;
    }
    exams.push({
      course_id: row.courseId,
      type: row.type,
      title: `${row.code} ${row.label}`,
      due: row.time ? `${row.date}T${row.time}` : row.date,
    });
  }
  return { exams, errors };
}

// ---------------------------------------------------------------- the "Your timetable" step

const CLASS_LABEL = { lecture: 'Lecture', lab: 'Lab', teaching: 'Class' };

/** Classes a calendar file listed one date at a time: they stand for a course's class times like weekly ones. */
export const datedClasses = (events) => (events || []).filter((e) => e.recurrence !== 'weekly' && e.source_uid);

/** One entry per course (taken or taught) that is not archived and has no weekly class yet. */
export function classesToAsk(courses, events) {
  const have = new Set(events.filter((e) => (e.recurrence === 'weekly' || e.source_uid) && CLASS_LABEL[e.kind]).map((e) => e.course_id));
  return courses.filter((c) => !c.archived && !isWorkKind(c.kind) && !have.has(c.id))
    .map((c) => ({ courseId: c.id, code: c.code, kind: CLASS_LABEL[c.kind] ? c.kind : 'lecture' }));
}

const typedAnything = (row) => !!(row.start || row.end || String(row.location ?? '').trim());

/** What is wrong with the days and times of a row, or null. */
function weeklyProblem(row) {
  if (!row.days.length) return 'pick the days';
  if (!row.start || !row.end) return 'add the start and end time';
  if (row.end <= row.start) return 'the end time must be after the start time';
  return null;
}

/** A course or project body with its title filled from the code when none was typed: only the code is needed. */
export function withTitle(body) {
  return { ...body, title: String(body.title ?? '').trim() || body.code };
}

/** The first day repeating classes start on: this week, or the start of the term when that is later. */
export function classesStart(weekStart, termStart) {
  return termStart > weekStart ? termStart : weekStart;
}

/** Why weekly classes cannot run from `from` to `until`, in words for the wizard, or null. `step` is where to fix it. */
export function termEndProblem({ from, until, step }) {
  if (!until || until >= from) return null;
  return `The last day of term (${D.formatDate(until)}) is before your classes would start (${D.formatDate(from)}). Go Back to “${step}” and choose a later date.`;
}

/** The payload for POST /api/events of something that repeats weekly from `from` until `until`. */
function weekly(row, { from, until }, rest) {
  return {
    ...rest,
    start: `${from}T${row.start}`,
    end: `${from}T${row.end}`,
    recurrence: 'weekly',
    days_of_week: row.days,
    repeat_until: until || null,
    location: String(row.location ?? '').trim(),
    confirmed: 1,
  };
}

/**
 * Turn the typed class times into payloads for POST /api/events, repeating weekly from `from` until `until`
 * (the end of term, if set). A row with nothing typed is skipped. Returns { events, errors }.
 */
export function classRowsToPayloads(rows, { from, until }) {
  const events = [];
  const errors = [];
  for (const row of rows) {
    if (!row.days.length && !typedAnything(row)) continue;
    const problem = weeklyProblem(row);
    if (problem) { errors.push(`${row.code}: ${problem}`); continue; }
    events.push({
      ...weekly(row, { from, until }, { title: `${row.code} ${CLASS_LABEL[row.kind] || 'Lecture'}`, kind: row.kind, category: 'academic', course_id: row.courseId }),
      required: row.kind === 'teaching' ? 0 : 1,      // attendance is only asked about classes you take
    });
  }
  return { events, errors };
}

/** Office hours rows -> weekly `office_hours` events, the same way. `row` on an error or event is its index. */
export function officeRowsToPayloads(rows, { from, until }) {
  const events = [];
  const errors = [];
  const sources = [];
  rows.forEach((row, i) => {
    if (!row.days.length && !typedAnything(row)) return;
    const problem = weeklyProblem(row);
    if (problem) { errors.push(`Office hours ${i + 1}: ${problem}`); return; }
    events.push({ ...weekly(row, { from, until }, { title: 'Office hours', kind: 'office_hours', category: 'academic' }), required: 0 });
    sources.push(i);
  });
  return { events, errors, sources };
}

// ---------------------------------------------------------------- the "Your routines" step

const routineKey = (title, time) => `${String(title).trim().toLowerCase()}|${time}`;

/**
 * Rows of { title, kind: 'work'|'personal', days, start, end } -> weekly events with no end date. Something with the
 * same name and start time that is already weekly in the calendar is reported, not added again.
 * `sources` gives the row index of each event.
 */
export function routineRowsToPayloads(rows, existing, { from }) {
  const events = [];
  const errors = [];
  const sources = [];
  const have = new Set(existing.filter((e) => e.recurrence === 'weekly').map((e) => routineKey(e.title, String(e.start).slice(11, 16))));
  rows.forEach((row, i) => {
    const title = String(row.title ?? '').trim();
    if (!title && !row.days.length && !typedAnything(row)) return;
    const label = title || `Row ${i + 1}`;
    const problem = title ? weeklyProblem(row) : 'give it a name';
    if (problem) { errors.push(`${label}: ${problem}`); return; }
    const key = routineKey(title, row.start);
    if (have.has(key)) { errors.push(`${label}: already in your calendar`); return; }
    have.add(key);
    const kind = row.kind === 'personal' ? 'personal' : 'work';
    events.push({
      ...weekly(row, { from, until: null }, { title, kind, category: kind === 'work' ? 'academic' : 'personal' }),
      required: 0,
    });
    sources.push(i);
  });
  return { events, errors, sources };
}
