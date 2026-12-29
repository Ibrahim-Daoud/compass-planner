import { test } from 'node:test';
import assert from 'node:assert/strict';
import { blankRows, blankRow, isEmptyRow, courseRowsToPayloads, examsToAsk, examRowsToPayloads, classesToAsk, classRowsToPayloads, officeRowsToPayloads, routineRowsToPayloads, classesStart, termEndProblem, doneScreen, withTitle, duplicateCodeProblem, datedClasses } from '../../web/js/setupcourses.js';

test('blank rows are empty and skipped', () => {
  assert.equal(blankRows().length, 3);
  assert.ok(isEmptyRow(blankRow()));
  assert.deepEqual(courseRowsToPayloads(blankRows()), { courses: [], errors: [] });
});

test('a filled row becomes a payload; title falls back to the code', () => {
  const rows = [
    { code: ' CS 101 ', title: 'Intro', instructor: 'Dr Lee', credits: '3', absence_limit: '4' },
    { code: 'MATH 2', title: '', instructor: '', credits: '', absence_limit: '' },
    blankRow(),
  ];
  const { courses, errors } = courseRowsToPayloads(rows);
  assert.deepEqual(errors, []);
  assert.deepEqual(courses, [
    { code: 'CS 101', title: 'Intro', instructor: 'Dr Lee', credits: 3, absence_limit: 4 },
    { code: 'MATH 2', title: 'MATH 2' },
  ]);
});

test('problems are reported by row number', () => {
  const { courses, errors } = courseRowsToPayloads([
    { ...blankRow(), title: 'No code' },
    { ...blankRow(), code: 'A', credits: 'x' },
    { ...blankRow(), code: 'B', credits: '130' },
    { ...blankRow(), code: 'ok' },
    { ...blankRow(), code: 'OK' },
  ]);
  assert.equal(courses.length, 1);
  assert.deepEqual(errors, ['Row 1: add a course code', 'Row 2: Credits must be a number', 'Row 3: Credits must be 120 or less', 'Row 5: OK is already added']);
});

test('codes already in the app count as duplicates', () => {
  const { errors } = courseRowsToPayloads([{ ...blankRow(), code: 'cs 101' }], ['CS 101']);
  assert.deepEqual(errors, ['Row 1: cs 101 is already added']);
});

test('only exams a course does not have yet are asked for; archived courses are left out', () => {
  const courses = [{ id: 1, code: 'CS 101' }, { id: 2, code: 'CS 202' }, { id: 3, code: 'OLD 1', archived: 1 }];
  const have = [{ course_id: 1, type: 'midterm' }, { course_id: 1, type: 'quiz' }, { course_id: 2, type: 'midterm' }, { course_id: 2, type: 'final' }];
  assert.deepEqual(examsToAsk(courses, have), [{ courseId: 1, code: 'CS 101', type: 'final', label: 'Final' }]);
  assert.equal(examsToAsk(courses, []).length, 4);
});

test('exam rows become payloads; a row with no date is skipped', () => {
  const row = { courseId: 1, code: 'CS 101', type: 'final', label: 'Final' };
  const { exams, errors } = examRowsToPayloads([
    { ...row, date: '2027-05-10', time: '09:00' },
    { ...row, type: 'midterm', label: 'Midterm', date: '2027-03-01', time: '' },
    { ...row, courseId: 2, date: '', time: '' },
  ]);
  assert.deepEqual(errors, []);
  assert.deepEqual(exams, [
    { course_id: 1, type: 'final', title: 'CS 101 Final', due: '2027-05-10T09:00' },
    { course_id: 1, type: 'midterm', title: 'CS 101 Midterm', due: '2027-03-01' },
  ]);
});

test('credits follow any credit system, typed with a point or a comma', () => {
  const rows = ['7.5', '2,5', '30'].map((credits, i) => ({ ...blankRow(), code: `CS ${i}`, credits }));
  const { courses, errors } = courseRowsToPayloads(rows);
  assert.deepEqual(errors, []);
  assert.deepEqual(courses.map((c) => c.credits), [7.5, 2.5, 30]);
  assert.deepEqual(courseRowsToPayloads([{ ...blankRow(), code: 'CS 9', credits: '500' }]).errors, ['Row 1: Credits must be 120 or less']);
  assert.deepEqual(courseRowsToPayloads([{ ...blankRow(), code: 'CS 9', credits: 'six' }]).errors, ['Row 1: Credits must be a number']);
});

test('an exam date that has already passed is questioned; today is fine', () => {
  const row = { courseId: 1, code: 'CS 101', type: 'final', label: 'Final', time: '' };
  const late = examRowsToPayloads([{ ...row, date: '2026-01-15' }], { today: '2026-10-20' });
  assert.deepEqual(late.exams, []);
  assert.deepEqual(late.errors, ['CS 101 final: that date has passed. Check the year, or leave it empty if the exam is over']);
  assert.deepEqual(examRowsToPayloads([{ ...row, date: '2026-10-20' }], { today: '2026-10-20' }).errors, []);
});

test('a time without a date is reported', () => {
  const { exams, errors } = examRowsToPayloads([{ courseId: 1, code: 'CS 101', type: 'final', label: 'Final', date: '', time: '09:00' }]);
  assert.deepEqual(exams, []);
  assert.deepEqual(errors, ['CS 101 final: add the date']);
});

test('class times are asked for courses that have none yet; archived ones are left out', () => {
  const courses = [{ id: 1, code: 'CS 101' }, { id: 2, code: 'CS 1L', kind: 'lab' }, { id: 3, code: 'OLD 1', archived: 1 }, { id: 4, code: 'CS 4' }];
  const events = [{ course_id: 1, kind: 'lecture', recurrence: 'weekly' }, { course_id: 4, kind: 'meeting', recurrence: 'weekly' }];
  assert.deepEqual(classesToAsk(courses, events), [{ courseId: 2, code: 'CS 1L', kind: 'lab' }, { courseId: 4, code: 'CS 4', kind: 'lecture' }]);
});

test('a class row becomes a weekly event; an untouched row is skipped', () => {
  const row = { courseId: 1, code: 'CS 101', kind: 'lecture', days: [1, 3], start: '10:00', end: '11:15', location: ' B-12 ' };
  const { events, errors } = classRowsToPayloads([row, { ...row, courseId: 2, days: [], start: '', end: '', location: '' }], { from: '2027-01-04', until: '2027-05-20' });
  assert.deepEqual(errors, []);
  assert.deepEqual(events, [{
    title: 'CS 101 Lecture', kind: 'lecture', category: 'academic', course_id: 1,
    start: '2027-01-04T10:00', end: '2027-01-04T11:15', recurrence: 'weekly', days_of_week: [1, 3],
    repeat_until: '2027-05-20', location: 'B-12', confirmed: 1, required: 1,
  }]);
  assert.equal(classRowsToPayloads([row], { from: '2027-01-04', until: '' }).events[0].repeat_until, null);
});

test('a class with days needs a start and a later end', () => {
  const row = { courseId: 1, code: 'CS 101', kind: 'lecture', days: [1], start: '', end: '', location: '' };
  assert.deepEqual(classRowsToPayloads([row], { from: '2027-01-04' }).errors, ['CS 101: add the start and end time']);
  assert.deepEqual(classRowsToPayloads([{ ...row, start: '11:00', end: '11:00' }], { from: '2027-01-04' }).errors,
    ['CS 101: the end time must be after the start time']);
});

test('a time or room typed with no day picked is reported, not dropped', () => {
  const row = { courseId: 1, code: 'CS 101', kind: 'lecture', days: [], start: '', end: '', location: '' };
  for (const typed of [{ start: '10:00' }, { end: '11:00' }, { location: 'B-12' }]) {
    const { events, errors } = classRowsToPayloads([{ ...row, ...typed }], { from: '2027-01-04' });
    assert.deepEqual(events, []);
    assert.deepEqual(errors, ['CS 101: pick the days']);
  }
});

test('a kind is sent only when the step or the row names one', () => {
  const row = { ...blankRow(), code: 'R1' };
  assert.equal(courseRowsToPayloads([row]).courses[0].kind, undefined);
  assert.equal(courseRowsToPayloads([row], [], { kind: 'teaching' }).courses[0].kind, 'teaching');
  assert.equal(courseRowsToPayloads([{ ...row, kind: 'area' }], [], { kind: 'project' }).courses[0].kind, 'area');
  assert.deepEqual(courseRowsToPayloads([{ ...blankRow(), title: 'x' }], [], { missing: 'add a short name' }).errors, ['Row 1: add a short name']);
});

test('taught courses get teaching classes, projects get neither classes nor exams', () => {
  const courses = [{ id: 1, code: 'T 1', kind: 'teaching' }, { id: 2, code: 'T 2', kind: 'teaching' }, { id: 3, code: 'P', kind: 'project' }, { id: 4, code: 'A', kind: 'area' }];
  const events = [{ course_id: 2, kind: 'teaching', recurrence: 'weekly' }];
  assert.deepEqual(classesToAsk(courses, events), [{ courseId: 1, code: 'T 1', kind: 'teaching' }]);
  assert.deepEqual(examsToAsk(courses, []), []);
  const { events: made } = classRowsToPayloads([{ courseId: 1, code: 'T 1', kind: 'teaching', days: [2], start: '09:00', end: '10:00', location: '' }], { from: '2027-01-04', until: '' });
  assert.equal(made[0].title, 'T 1 Class');
  assert.equal(made[0].kind, 'teaching');
  assert.equal(made[0].required, 0);
});

test('office hours: untouched rows are skipped, the rest repeat weekly', () => {
  const blank = { days: [], start: '', end: '', location: '' };
  const { events, errors, sources } = officeRowsToPayloads([blank, { days: [1], start: '13:00', end: '14:00', location: 'B-2' }], { from: '2027-01-04', until: '2027-05-20' });
  assert.deepEqual(errors, []);
  assert.deepEqual(sources, [1]);
  assert.deepEqual([events[0].kind, events[0].title, events[0].repeat_until, events[0].course_id], ['office_hours', 'Office hours', '2027-05-20', undefined]);
  assert.equal(events[0].required, 0);
  assert.deepEqual(officeRowsToPayloads([{ ...blank, start: '13:00' }], { from: '2027-01-04' }).errors, ['Office hours 1: pick the days']);
});

test('routines become weekly work or personal events and are never added twice', () => {
  const row = { title: ' Team meeting ', kind: 'work', days: [1], start: '10:00', end: '11:00' };
  const gym = { title: 'Gym', kind: 'personal', days: [2, 4], start: '18:00', end: '19:00' };
  const empty = { title: '', kind: 'work', days: [], start: '', end: '' };
  const { events, errors } = routineRowsToPayloads([row, empty, gym], [], { from: '2027-01-04' });
  assert.deepEqual(errors, []);
  assert.deepEqual(events.map((e) => [e.title, e.kind, e.category, e.repeat_until, e.required]),
    [['Team meeting', 'work', 'academic', null, 0], ['Gym', 'personal', 'personal', null, 0]]);
  const have = [{ title: 'team meeting', start: '2026-12-01T10:00', recurrence: 'weekly' }];
  assert.deepEqual(routineRowsToPayloads([row], have, { from: '2027-01-04' }).errors, ['Team meeting: already in your calendar']);
  assert.deepEqual(routineRowsToPayloads([{ ...empty, start: '09:00' }], [], { from: '2027-01-04' }).errors, ['Row 1: give it a name']);
});

test('repeating classes start at the later of this week and the first day of term', () => {
  assert.equal(classesStart('2026-12-20', '2027-01-12'), '2027-01-12');
  assert.equal(classesStart('2026-12-20', '2026-09-01'), '2026-12-20');
  assert.equal(classesStart('2026-12-20', '2026-12-20'), '2026-12-20');
  assert.equal(classesStart('2026-12-20', ''), '2026-12-20');
});

test('a last day of term before the first class is said in plain words, naming the step to change', () => {
  const said = termEndProblem({ from: '2026-12-20', until: '2026-12-12', step: 'Your week' });
  assert.match(said, /last day of term .*Go Back to “Your week” and choose a later date/);
  assert.doesNotMatch(said, /repeat_until/);
  assert.equal(termEndProblem({ from: '2026-12-20', until: '2026-12-20', step: 'Your week' }), null);
  assert.equal(termEndProblem({ from: '2026-12-20', until: '2027-04-30', step: 'Your week' }), null);
  assert.equal(termEndProblem({ from: '2026-12-20', until: '', step: 'Your week' }), null);
});

test('the last setup screen says Compass is empty only when it is', () => {
  assert.deepEqual(doneScreen({ name: 'Sam', count: 0, containers: 'courses' }),
    { added: false, lead: 'That is everything, Sam. Compass is empty until you add your courses, which takes a few minutes.' });
  assert.deepEqual(doneScreen({ name: '', count: 0, containers: 'projects' }),
    { added: false, lead: 'That is everything. Compass is empty until you add your projects, which takes a few minutes.' });
  assert.deepEqual(doneScreen({ name: 'Sam', count: 2, containers: 'courses' }), { added: true, lead: 'That is everything, Sam.' });
  assert.deepEqual(doneScreen({ name: '', count: 1, containers: 'courses' }), { added: true, lead: 'That is everything.' });
});

test('course form: only the code is needed, the title falls back to it', () => {
  assert.deepEqual(withTitle({ code: 'CS 101', title: '' }), { code: 'CS 101', title: 'CS 101' });
  assert.equal(withTitle({ code: 'CS 101', title: null }).title, 'CS 101');
  assert.equal(withTitle({ code: 'CS 101', title: ' Computing ' }).title, 'Computing');
});

test('course form: the same code twice for the same type is refused, a lab beside its lecture is not', () => {
  const have = [{ id: 1, code: 'CS 101', kind: 'lecture' }, { id: 2, code: 'OLD 1', kind: 'lecture', archived: 1 }];
  assert.match(duplicateCodeProblem({ code: ' cs 101 ', kind: 'lecture' }, have), /already have CS 101/);
  assert.equal(duplicateCodeProblem({ code: 'CS 101', kind: 'lab' }, have), null);
  assert.equal(duplicateCodeProblem({ code: 'OLD 1', kind: 'lecture' }, have), null);   // archived: a retake
  assert.equal(duplicateCodeProblem({ code: 'CS 101', kind: 'lecture' }, have, have[0]), null);   // saving itself
  // someone who teaches may run two sections under one code
  assert.equal(duplicateCodeProblem({ code: 'CS 101', kind: 'teaching' }, [{ id: 4, code: 'CS 101', kind: 'teaching' }]), null);
  // two that are already there can still be edited, as long as the code and type stay
  const two = [...have, { id: 3, code: 'cs 101', kind: 'lecture' }];
  assert.equal(duplicateCodeProblem({ code: 'cs 101', kind: 'lecture' }, two, two[2]), null);
});

test('bringing a course back from the archive cannot double a current one', () => {
  const have = [{ id: 1, code: 'CS 101', kind: 'lecture' }, { id: 2, code: 'CS 101', kind: 'lecture', archived: 1 }];
  assert.match(duplicateCodeProblem({ code: 'CS 101', kind: 'lecture', archived: 0 }, have, have[1]), /already have CS 101/);
  assert.equal(duplicateCodeProblem({ code: 'CS 101', kind: 'lecture', archived: 1 }, have, have[1]), null);   // stays archived
});

test('a course whose classes came from a calendar file date by date is not asked for times', () => {
  const courses = [{ id: 1, code: 'LAW101', kind: 'lecture' }, { id: 2, code: 'LAW102', kind: 'lecture' }];
  const events = [{ course_id: 1, kind: 'lecture', recurrence: 'none', source_uid: 'a1' },
    { course_id: 2, kind: 'lecture', recurrence: 'none', source_uid: null }];      // a make-up class typed by hand
  assert.deepEqual(classesToAsk(courses, events), [{ courseId: 2, code: 'LAW102', kind: 'lecture' }]);
});

test('dated classes are the ones a calendar file listed one at a time', () => {
  const events = [{ id: 1, recurrence: 'none', source_uid: 'a' }, { id: 2, recurrence: 'weekly', source_uid: 'b' },
    { id: 3, recurrence: 'none', source_uid: null }];
  assert.deepEqual(datedClasses(events).map((e) => e.id), [1]);
});
