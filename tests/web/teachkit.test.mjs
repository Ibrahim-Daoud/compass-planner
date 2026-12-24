import { test } from 'node:test';
import assert from 'node:assert/strict';
import { suggestDates, paperTasks, planValues, planBody, planHint, renames, isShared, openTasks, nextDeadline, todayTeaching, sharedOfficeHours } from '../../web/js/teachkit.js';

const TODAY = '2026-10-18';
const exam = (over = {}) => ({ id: 1, course_id: 3, title: 'Midterm', type: 'midterm', due: '2026-11-10T10:00', postponed: 0, ...over });
const task = (over = {}) => ({
  id: 10, course_id: 3, assessment_id: null, kind: 'exam_setting', title: 'Write: Midterm', status: 'todo',
  due: '2026-11-01T23:59', estimate_min: 60, ...over,
});

test('suggestDates: a week each side, never in the past', () => {
  assert.deepEqual(suggestDates(exam(), TODAY), { write_by: '2026-11-03', grade_by: '2026-11-17' });
  assert.deepEqual(suggestDates(exam({ due: '2026-10-21T10:00' }), TODAY), { write_by: TODAY, grade_by: '2026-10-28' });
  assert.deepEqual(suggestDates(exam({ due: '2026-10-01' }), TODAY), { write_by: '', grade_by: TODAY });
  assert.deepEqual(suggestDates(exam({ postponed: 1 }), TODAY), { write_by: '', grade_by: '' });
});

test('paperTasks: matched by course, kind and title; delegated is open', () => {
  const found = paperTasks([
    task({ id: 1, status: 'done' }),
    task({ id: 2 }),
    task({ id: 3, kind: 'grading', title: 'Grade: Midterm', status: 'delegated' }),
    task({ id: 4, course_id: 9 }),
    task({ id: 5, title: 'Write: Final' }),
  ], exam());
  assert.equal(found.write.open.id, 2);
  assert.equal(found.write.done.id, 1);
  assert.equal(found.grade.open.id, 3);
  assert.equal(found.grade.done, null);
});

test('planValues: an open task keeps its values, a finished job is left empty, the rest is suggested', () => {
  assert.deepEqual(planValues(exam(), [], TODAY), {
    write_by: '2026-11-03', write_min: null, grade_by: '2026-11-17', grade_min: null,
  });
  assert.deepEqual(planValues(exam(), [task(), task({ id: 11, kind: 'grading', title: 'Grade: Midterm', status: 'done' })], TODAY), {
    write_by: '2026-11-01', write_min: 60, grade_by: '', grade_min: null,
  });
});

test('planBody: an empty date skips the job unless its task is already open', () => {
  const values = { write_by: '', write_min: 90, grade_by: '', grade_min: null };
  assert.deepEqual(planBody(values, exam(), []), { write_by: null, write_min: 90, grade_by: null });
  assert.deepEqual(planBody(values, exam(), [task()]), { write_min: 90, grade_by: null });
  assert.deepEqual(planBody({ write_by: '2026-11-02', grade_by: '2026-11-20', grade_min: 120 }, exam(), []),
    { write_by: '2026-11-02', grade_by: '2026-11-20', grade_min: 120 });
});

test('planHint: says when an open task no longer matches the suggested date', () => {
  assert.equal(planHint('write', exam(), [], TODAY), 'Leave empty to skip.');
  assert.match(planHint('write', exam(), [task({ status: 'done' })], TODAY), /^Done/);
  assert.match(planHint('write', exam(), [task({ due: '2026-11-03T23:59' })], TODAY), /^Planned already/);
  assert.equal(planHint('write', exam({ due: '2026-11-17T10:00' }), [task({ due: '2026-11-03T23:59' })], TODAY),
    'Planned for Tue 3 Nov. The suggested date is now Tue 10 Nov.');
});

test('isShared: only office hours with no course', () => {
  assert.equal(isShared({ kind: 'office_hours', course_id: null }), true);
  assert.equal(isShared({ kind: 'office_hours', course_id: 3 }), false);
  assert.equal(isShared({ kind: 'teaching', course_id: null }), false);
});

test('renames: only open tasks, only when the title changed', () => {
  const tasks = [task(), task({ id: 11, kind: 'grading', title: 'Grade: Midterm', status: 'done' })];
  assert.deepEqual(renames(tasks, exam(), 'Midterm'), []);
  assert.deepEqual(renames(tasks, exam(), 'Midterm 1'), [{ id: 10, title: 'Write: Midterm 1' }]);
});

test('openTasks and nextDeadline: soonest first, undated last, past dates are not "next"', () => {
  const rows = [
    task({ id: 1, due: null }),
    task({ id: 2, due: '2026-12-01T23:59' }),
    task({ id: 3, due: '2026-10-01T23:59' }),
    task({ id: 4, due: TODAY }),
    task({ id: 5, due: '2026-10-18T08:00', status: 'done' }),
  ];
  assert.deepEqual(openTasks(rows).map((t) => t.id), [3, 4, 2, 1]);
  assert.equal(nextDeadline(rows, `${TODAY}T09:00`).id, 4);
  assert.equal(nextDeadline([rows[0], rows[2]], `${TODAY}T09:00`), null);
});

test('todayTeaching: office hours of the day, and late or coming writing and grading', () => {
  const out = todayTeaching({
    fixed: [
      { kind: 'office_hours', title: 'Office hours' },
      { kind: 'office_hours', title: 'Skipped', skipped: true },
      { kind: 'teaching', title: 'Class' },
    ],
    upcoming: [
      { source: 'task', ref_id: 7, kind: 'grading', title: 'Grade: Quiz', due: '2026-10-22T23:59', course_id: 3 },
      { source: 'task', ref_id: 8, kind: 'other', title: 'Other', due: '2026-10-19T23:59', course_id: 3 },
      { source: 'assessment', ref_id: 7, kind: 'exam', title: 'Exam', due: '2026-10-19T10:00', course_id: 3 },
      { source: 'task', ref_id: 9, kind: 'exam_setting', title: 'Old course', due: '2026-10-20T23:59', course_id: 4 },
    ],
    overdue: [{ task: task({ id: 6, due: '2026-10-10T23:59' }) }, { task: task({ id: 5, kind: 'study' }) }],
    archivedIds: [4],
  });
  assert.deepEqual(out.officeHours.map((f) => f.title), ['Office hours']);
  assert.deepEqual(out.due.map((t) => t.id), [6, 7]);
});

test('todayTeaching: nothing to show for an empty day', () => {
  assert.deepEqual(todayTeaching(), { officeHours: [], due: [] });
});

test('sharedOfficeHours: office hours of no course that still repeat', () => {
  const row = (id, over) => ({ id, kind: 'office_hours', course_id: null, repeat_until: null, ...over });
  const rows = [row(1), row(2, { course_id: 4 }), row(3, { kind: 'teaching' }), row(4, { repeat_until: '2026-10-17' }), row(5, { repeat_until: '2026-10-18' })];
  assert.deepEqual(sharedOfficeHours(rows, '2026-10-18').map((e) => e.id), [1, 5]);
  assert.deepEqual(sharedOfficeHours(null, '2026-10-18'), []);
});
