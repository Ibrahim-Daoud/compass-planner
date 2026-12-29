import { test } from 'node:test';
import assert from 'node:assert/strict';
import { examsAhead, studyPlan, isStaleExam, examCountdowns, examEnd, isInProgress, runningExamIds, awaitingMarkIds, studyOnly, showsDueChip, takenCourses, weightNote, CURRENT_GRADE_FIELD, SCORE_FIELDS, beforeTermWarning } from '../../web/js/examkit.js';

const exam = (over = {}) => ({
  id: 1, course_id: 3, type: 'final', title: 'SW 612 Final', due: '2026-12-20T09:00', status: 'upcoming',
  postponed: 0, confirmed: 1, weight: 30, ...over,
});
const study = (over = {}) => ({ id: 10, assessment_id: 1, kind: 'study', status: 'todo', ...over });
const NOW = '2026-12-17T10:00';

test('examsAhead: only upcoming exams, midterms and finals inside the window, nearest first', () => {
  const rows = examsAhead([
    exam({ id: 1, due: '2026-12-22T09:00' }),
    exam({ id: 2, title: 'Midterm', type: 'midterm', due: '2026-12-18T09:00' }),
    exam({ id: 3, type: 'quiz', due: '2026-12-18T11:00' }),
    exam({ id: 4, status: 'graded', due: '2026-12-19T09:00' }),
    exam({ id: 5, due: '2027-02-01T09:00' }),
  ], [], NOW);
  assert.deepEqual(rows.map((r) => r.id), [2, 1]);
});

test('examsAhead: the label counts calendar days and flags the last three', () => {
  const [a, b, c, d] = examsAhead([
    exam({ id: 1, due: '2026-12-17T15:00' }),
    exam({ id: 2, due: '2026-12-18T09:00' }),
    exam({ id: 3, due: '2026-12-20T09:00' }),
    exam({ id: 4, due: '2026-12-24T09:00' }),
  ], [], NOW);
  assert.equal(a.when, 'Today');
  assert.equal(a.days, 0);
  assert.equal(b.when, 'Tomorrow');
  assert.equal(c.when, 'In 3 days');
  assert.equal(c.near, true);
  assert.equal(d.when, 'In 7 days');
  assert.equal(d.near, false);
});

test('examsAhead: an exam whose time has gone is left to the "Not marked yet" card', () => {
  assert.deepEqual(examsAhead([exam({ due: '2026-12-17T07:00' })], [], NOW), []);
  assert.equal(examsAhead([exam({ due: '2026-12-17T07:00' })], [], '2026-12-17T06:59').length, 1);
});

test('examsAhead: counts the exam\'s own study sessions, done and planned', () => {
  const [r] = examsAhead([exam()], [
    study({ id: 1, status: 'done' }), study({ id: 2, status: 'todo' }), study({ id: 3, status: 'todo' }),
    study({ id: 4, status: 'dropped' }),
    study({ id: 5, assessment_id: 99 }),
    study({ id: 6, kind: 'prep' }),
  ], NOW);
  assert.deepEqual(r.sessions, { done: 1, total: 3 });
  assert.equal(r.sessionsText, '1 of 3 study sessions done');
});

test('examsAhead: no sessions, no text', () => {
  const [r] = examsAhead([exam()], [study({ assessment_id: 7 })], NOW);
  assert.equal(r.sessions.total, 0);
  assert.equal(r.sessionsText, '');
});

test('examsAhead: all sessions done reads as ready; one session says session', () => {
  let [r] = examsAhead([exam()], [study({ status: 'done' })], NOW);
  assert.equal(r.sessionsText, 'Study session done');
  [r] = examsAhead([exam()], [study({ status: 'done' }), study({ id: 2, status: 'done' })], NOW);
  assert.equal(r.sessionsText, 'All 2 study sessions done');
});

test('examsAhead: a postponed exam is listed last with no countdown', () => {
  const rows = examsAhead([
    exam({ id: 1, postponed: 1, due: '2026-12-18T09:00' }),
    exam({ id: 2, due: '2026-12-21T09:00' }),
  ], [], NOW);
  assert.deepEqual(rows.map((r) => r.id), [2, 1]);
  assert.equal(rows[1].when, 'Date to come');
  assert.equal(rows[1].postponed, true);
  assert.equal(rows[1].near, false);
});

test('examsAhead: a not-yet-confirmed exam is marked, and bad input is harmless', () => {
  assert.equal(examsAhead([exam({ confirmed: 0 })], [], NOW)[0].confirmed, false);
  assert.deepEqual(examsAhead(null, null, NOW), []);
  assert.deepEqual(examsAhead([exam({ due: 'nope' })], [], NOW), []);
});

test('examsAhead: the window can be changed', () => {
  const rows = [exam({ due: '2026-12-30T09:00' })];
  assert.equal(examsAhead(rows, [], NOW).length, 1);
  assert.equal(examsAhead(rows, [], NOW, { horizon: 7 }).length, 0);
});

test('examsAhead: nextTask is the earliest open study session, planned day first', () => {
  const [r] = examsAhead([exam()], [
    study({ id: 5, status: 'done', planned_date: '2026-12-16' }),
    study({ id: 7, planned_date: '2026-12-19' }),
    study({ id: 6, status: 'doing', planned_date: '2026-12-18' }),
    study({ id: 8, planned_date: null }),
  ], NOW);
  assert.equal(r.nextTask.id, 6);
});

test('examsAhead: nextTask is null with nothing left to study', () => {
  assert.equal(examsAhead([exam()], [study({ status: 'done' })], NOW)[0].nextTask, null);
  assert.equal(examsAhead([exam()], [], NOW)[0].nextTask, null);
});

const planExams = () => examsAhead([
  exam({ id: 1, title: 'SW 610 Final', due: '2026-12-21T09:00' }),
  exam({ id: 2, title: 'BHV 650 Final', course_id: 4, due: '2026-12-19T13:00' }),
  exam({ id: 3, title: 'Later', due: '2026-12-18T09:00', postponed: 1 }),
], [], '2026-12-17T08:00');
const session = (id, assessment_id, planned_date, over = {}) => study({ id, assessment_id, planned_date, ...over });

test('studyPlan: each day up to the last exam lists its sessions and exams', () => {
  const plan = studyPlan(planExams(), [
    session(11, 1, '2026-12-17'), session(12, 2, '2026-12-17'), session(13, 1, '2026-12-20'),
  ], '2026-12-17');
  assert.deepEqual(plan.map((d) => d.date), ['2026-12-17', '2026-12-19', '2026-12-20', '2026-12-21']);
  assert.deepEqual(plan[0].sessions.map((s) => s.taskId), [12, 11]);      // the nearer exam first
  assert.equal(plan[0].sessions[0].examTitle, 'BHV 650 Final');
  assert.equal(plan[0].sessions[0].course_id, 4);
  assert.deepEqual(plan[1].exams.map((e) => e.title), ['BHV 650 Final']);
  assert.equal(plan[1].exams[0].time, '13:00');
  assert.deepEqual(plan[3].exams.map((e) => e.title), ['SW 610 Final']);
});

test('studyPlan: a missed session moves to today and says so; done ones stay ticked on their day', () => {
  const plan = studyPlan(planExams(), [
    session(11, 1, '2026-12-15'), session(12, 1, '2026-12-17', { status: 'done' }),
    session(13, 1, '2026-12-16', { status: 'done' }), session(14, 1, '2026-12-18', { status: 'dropped' }),
  ], '2026-12-17');
  assert.equal(plan[0].date, '2026-12-17');
  assert.deepEqual(plan[0].sessions.map((s) => [s.taskId, s.missed, s.done]), [[11, true, false], [12, false, true]]);
  assert.ok(plan.every((d) => d.sessions.every((s) => s.taskId !== 13 && s.taskId !== 14)));
});

test('studyPlan: nothing to plan gives no days; other exams\' and other kinds of task are ignored', () => {
  assert.deepEqual(studyPlan([], [session(11, 1, '2026-12-17')], '2026-12-17'), []);
  const plan = studyPlan(planExams(), [session(11, 99, '2026-12-17'), session(12, 1, '2026-12-17', { kind: 'prep' })], '2026-12-17');
  assert.deepEqual(plan.map((d) => d.sessions.length), [0, 0]);          // just the two exam days
});

test('examsAhead: a postponed exam whose old date is long gone is not listed', () => {
  const rows = examsAhead([
    exam({ id: 1, postponed: 1, due: '2026-10-25T10:00' }),                 // two months old: stale
    exam({ id: 2, postponed: 1, due: '2026-12-10T10:00' }),                 // a week old: still waiting for its date
    exam({ id: 3, postponed: 1, due: '2026-12-28T10:00' }),
  ], [], NOW);
  assert.deepEqual(rows.map((r) => r.id), [2, 3]);
});

test('isStaleExam: upcoming rows whose date passed more than two weeks ago', () => {
  assert.equal(isStaleExam(exam({ due: '2026-10-25T10:00' }), NOW), true);
  assert.equal(isStaleExam(exam({ due: '2026-12-10T10:00' }), NOW), false);
  assert.equal(isStaleExam(exam({ due: '2026-12-30T10:00' }), NOW), false);
  assert.equal(isStaleExam(exam({ due: 'nope' }), NOW), false);
});

test('examsAhead: after midnight it counts from the day still being lived in', () => {
  const [r] = examsAhead([exam({ due: '2026-12-18T12:30' })], [], '2026-12-18T00:10', { today: '2026-12-17' });
  assert.equal(r.when, 'Tomorrow');
  assert.equal(r.days, 1);
});

test('examCountdowns: an exam whose time has gone is off the list; a postponed one has no countdown and comes last', () => {
  const rows = examCountdowns([
    exam({ id: 1, due: '2026-12-14T16:00' }),                               // days ago
    exam({ id: 2, due: '2026-12-17T07:00' }),                               // ended an hour ago
    exam({ id: 3, postponed: 1, due: '2026-12-10T10:00' }),                 // waiting for its date
    exam({ id: 4, postponed: 1, due: '2026-10-25T10:00' }),                 // long stale
    exam({ id: 5, due: '2027-03-01T09:00' }),                               // no horizon here
    exam({ id: 6, due: '2026-12-17T12:30' }),
  ], NOW, '2026-12-17');
  assert.deepEqual(rows.map((r) => [r.id, r.days]), [[6, 0], [5, 74], [3, null]]);
});

test('an exam is in progress from its start for its length, 2 hours when none is set', () => {
  const one = exam({ due: '2026-12-17T10:00' });
  for (const [now, expected] of [['2026-12-17T09:59', false], ['2026-12-17T10:00', true], ['2026-12-17T12:00', true], ['2026-12-17T12:01', false]]) {
    assert.equal(isInProgress(one, now), expected, now);
  }
  assert.equal(examEnd(one), '2026-12-17T12:00');
  assert.equal(examEnd(exam({ due: '2026-12-17T23:00', duration_min: 90 })), '2026-12-18T00:30');
  assert.equal(isInProgress({ ...one, status: 'graded' }, '2026-12-17T10:30'), false);
  assert.equal(isInProgress({ ...one, postponed: 1 }, '2026-12-17T10:30'), false);
});

test('only exams last: a deadline, or a date with no time, ends when it is due', () => {
  assert.equal(examEnd(exam({ type: 'quiz', due: '2026-12-17T10:00', duration_min: 60 })), '2026-12-17T10:00');
  assert.equal(isInProgress(exam({ type: 'assignment', due: '2026-12-17T10:00' }), '2026-12-17T10:00'), false);
  assert.equal(examEnd(exam({ due: '2026-12-17T23:59' })), '2026-12-17T23:59');
  assert.equal(isInProgress(exam({ due: '2026-12-17T23:59' }), '2026-12-17T23:59'), false);
});

test('examsAhead: a running exam stays, reads in progress and has no session to start', () => {
  const [row] = examsAhead([exam({ due: '2026-12-17T09:00' })], [study()], NOW);
  assert.equal(row.inProgress, true);
  assert.equal(row.when, 'In progress');
  assert.equal(row.until, '11:00');
  assert.equal(row.near, true);
  assert.equal(row.nextTask, null);
  assert.deepEqual(examsAhead([exam({ due: '2026-12-17T07:00' })], [], NOW), []);
});

test('studyPlan: a running exam has no sessions left to do', () => {
  const tasks = [study({ planned_date: '2026-12-16' })];
  const days = studyPlan(examsAhead([exam({ due: '2026-12-17T09:00' })], tasks, NOW), tasks, '2026-12-17');
  assert.deepEqual(days.map((d) => [d.date, d.exams.length, d.sessions.length]), [['2026-12-17', 1, 0]]);
});

test('examCountdowns: a running exam stays until it ends', () => {
  const list = [exam({ id: 1, due: '2026-12-17T09:00' }), exam({ id: 2, due: '2026-12-17T09:00', duration_min: 30 })];
  assert.deepEqual(examCountdowns(list, NOW, '2026-12-17').map((r) => [r.id, r.inProgress]), [[1, true]]);
});

test('runningExamIds: only the exams on right now', () => {
  const list = [exam({ id: 1, due: '2026-12-17T09:00' }), exam({ id: 2, due: '2026-12-17T07:00' }), exam({ id: 3 }),
    exam({ id: 4, type: 'quiz', due: '2026-12-17T09:30' })];
  assert.deepEqual([...runningExamIds(list, NOW)], [1]);
});

const COURSES = [{ id: 1, kind: 'lecture' }, { id: 2, kind: 'lab' }, { id: 3, kind: 'teaching' }, { id: 4, kind: 'project' },
  { id: 5, kind: 'area' }, { id: 6 }];

test('studyOnly: keeps courses you take and rows with no course, so a taught exam gets no study plan', () => {
  const rows = [1, 2, 3, 4, 5, 6, null].map((course_id) => ({ course_id }));
  assert.deepEqual(studyOnly(rows, COURSES).map((r) => r.course_id), [1, 2, 6, null]);
  const taught = examsAhead([exam({ course_id: 3 })], [], NOW);
  assert.equal(taught.length, 1);                                  // its date still shows in "Exams ahead"
  assert.deepEqual(studyPlan(studyOnly(taught, COURSES), [], '2026-12-17'), []);
});

test('takenCourses: triage audits only courses you take', () => {
  assert.deepEqual(takenCourses(COURSES).map((c) => c.id), [1, 2, 6]);
});

test('showsDueChip: a past date of a taught course is not "overdue"', () => {
  const past = exam({ type: 'quiz', due: '2026-12-08T09:00' });
  assert.equal(showsDueChip({ kind: 'teaching' }, past, NOW), false);
  assert.equal(showsDueChip({ kind: 'lecture' }, past, NOW), true);
  assert.equal(showsDueChip({}, past, NOW), true);
  assert.equal(showsDueChip({ kind: 'teaching' }, exam({ due: '2026-12-20T09:00' }), NOW), true);
  assert.equal(showsDueChip({ kind: 'teaching' }, exam({ due: '2026-12-17T09:30' }), NOW), true);   // still being sat
});

test('weightNote adds up the weights and says when they pass the whole course', () => {
  assert.equal(weightNote([]), null);
  assert.equal(weightNote([{ weight: null }]), null);
  assert.equal(weightNote([{ weight: 33.3 }, { weight: 33.3 }, { weight: 33.4 }]), 'Weights entered add up to 100%.');
  assert.match(weightNote([{ weight: 80 }, { weight: 80 }]), /160%, more than the whole course/);
});

test('current grade: not assumed to be a percentage, and as wide as the server allows', () => {
  assert.equal(CURRENT_GRADE_FIELD.label, 'Current grade');
  assert.equal(CURRENT_GRADE_FIELD.min, 0);
  assert.equal(CURRENT_GRADE_FIELD.max, 1000);
  assert.equal(CURRENT_GRADE_FIELD.step, 'any');   // 3.67 on a 4-point scale
  assert.match(CURRENT_GRADE_FIELD.hint, /letter grade/i);
});

test('score fields: shown once graded, and Out of must be more than 0', () => {
  const [score, outOf] = SCORE_FIELDS;
  assert.deepEqual([score.name, outOf.name], ['score', 'max_score']);
  for (const f of SCORE_FIELDS) assert.deepEqual([f.show({ status: 'graded' }), f.show({ status: 'upcoming' })], [true, false]);
  assert.equal(outOf.validate(0), 'Out of must be more than 0.');
  assert.equal(outOf.validate(null), null);
  assert.equal(outOf.validate(20), null);
});

test('beforeTermWarning: an upcoming date before the term is probably the wrong year', () => {
  const at = (due, status = 'upcoming') => ({ due, status });
  assert.match(beforeTermWarning(at('2026-01-07T10:00'), '2026-09-01'), /before the term started .*Check the year/);
  assert.equal(beforeTermWarning(at('2026-09-01T08:00'), '2026-09-01'), null);
  assert.equal(beforeTermWarning(at('2027-01-07T10:00'), '2026-09-01'), null);
  assert.equal(beforeTermWarning(at('2026-01-07T10:00', 'graded'), '2026-09-01'), null);
  assert.equal(beforeTermWarning(at('2026-01-07T10:00'), ''), null);
});

test('awaitingMarkIds: what is over and not marked yet, as on Today', () => {
  const rows = [
    exam({ id: 1, due: '2026-12-10T09:00' }), // over
    exam({ id: 2, due: '2026-12-17T09:00' }), // still on
    exam({ id: 3, type: 'assignment', due: '2026-12-16T23:59' }), // deadline gone
    exam({ id: 4, due: '2026-12-10T09:00', postponed: 1 }), // its date is to come
    exam({ id: 5, due: '2026-12-10T09:00', status: 'submitted' }),
    exam({ id: 6, due: '2026-12-20T09:00' }),
  ];
  assert.deepEqual([...awaitingMarkIds(rows, NOW)].sort(), [1, 3]);
  assert.equal(awaitingMarkIds(null, NOW).size, 0);
});

test('awaitingMarkIds: a course you do not take has nothing to mark', () => {
  const rows = [1, 3].map((course_id) => exam({ id: course_id, course_id, due: '2026-12-10T09:00' }));
  assert.deepEqual([...awaitingMarkIds(rows, NOW, COURSES)], [1]);
});
