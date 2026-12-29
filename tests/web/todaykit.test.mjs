import { test } from 'node:test';
import assert from 'node:assert/strict';
import { rescheduleSummary, isReviewDay, courseAbsences, attendanceClick, nextPrayer, onboardingDone, markedToast, statusesToRestore } from '../../web/js/todaykit.js';

test('today: reschedule-all summary counts moves, rethinks and failures', () => {
  let s = rescheduleSummary({ moved: 3, spread: 2 });
  assert.equal(s.tone, 'success');
  assert.match(s.message, /Rescheduled 3 tasks across 2 days/);
  s = rescheduleSummary({ moved: 1, spread: 1, rethink: 1, failed: 2 });
  assert.equal(s.tone, 'warn');
  assert.match(s.message, /Rescheduled 1 task across 1 day/);
  assert.match(s.message, /1 of them has moved 3 or more times/);
  assert.match(s.message, /2 could not be moved/);
  s = rescheduleSummary({ moved: 0, failed: 2 });
  assert.equal(s.tone, 'warn');
  assert.match(s.message, /Nothing could be moved/);
  assert.equal(rescheduleSummary({}).tone, 'info');
});

test('today: review day matches the weekday (0 = Sunday)', () => {
  assert.equal(isReviewDay('2026-10-18', 0), true); // a Sunday
  assert.equal(isReviewDay('2026-10-17', 6), true); // a Saturday
  assert.equal(isReviewDay('2026-10-17', 0), false);
  assert.equal(isReviewDay('2026-10-17', undefined), false);
  assert.equal(isReviewDay('nope', 6), false);
});

test('today: class absences come from the risk array and need a limit', () => {
  const risk = [
    { course_id: 3, absences: 4, absence_limit: 6, level: 'medium', reasons: [] },
    { course_id: 4, absences: 2, absence_limit: null },
  ];
  const a = courseAbsences(risk, '3');
  assert.equal(a.text, '4 of 6 absences');
  assert.equal(a.tone, 'warn');
  assert.equal(courseAbsences(risk, 4), null);
  assert.equal(courseAbsences(risk, 99), null);
  assert.equal(courseAbsences(risk, null), null);
  assert.equal(courseAbsences(undefined, 3), null);
});

test('today: a second click on the active attendance status clears it', () => {
  assert.deepEqual(attendanceClick(null, 'present'), { clearing: false, next: 'present' });
  assert.deepEqual(attendanceClick('present', 'late'), { clearing: false, next: 'late' });
  assert.deepEqual(attendanceClick('excused', 'excused'), { clearing: true, next: null });
});

test('today: nextPrayer is the first prayer block not yet over', () => {
  const day = [
    { name: 'Fajr', start: '2026-10-18T04:32', end: '2026-10-18T05:02' },
    { name: 'Dhuhr', start: '2026-10-18T11:38', end: '2026-10-18T12:08' },
    { name: 'Asr', start: '2026-10-18T14:57', end: '2026-10-18T15:27' },
  ];
  assert.equal(nextPrayer(day, '2026-10-18T09:00').name, 'Dhuhr');
  assert.equal(nextPrayer(day, '2026-10-18T11:50').name, 'Dhuhr');   // still praying
  assert.equal(nextPrayer(day, '2026-10-18T12:08').name, 'Asr');
  assert.equal(nextPrayer(day, '2026-10-18T16:00'), null);
  assert.equal(nextPrayer(undefined, '2026-10-18T09:00'), null);
});

test('today: a stored checklist of the wrong shape counts nothing as done', () => {
  assert.equal(onboardingDone({ items: [{ key: 'courses', done: true }] }).get('courses'), true);
  for (const stored of [{}, { items: 'courses' }, { items: { key: 'courses' } }, { items: 5 }]) {
    assert.equal(onboardingDone(stored).get('courses'), undefined, JSON.stringify(stored));
  }
  const holes = onboardingDone({ items: [null, 7, { key: 'courses', done: 1 }] });
  assert.equal(holes.get('courses'), true);
});

test('statusesToRestore: Undo gives the linked tasks the status they had', () => {
  const before = [{ id: 1, status: 'todo' }, { id: 2, status: 'doing' }, { id: 3, status: 'done' }, { id: 4, status: 'todo' }];
  const after = [{ id: 1, status: 'todo' }, { id: 2, status: 'dropped' }, { id: 3, status: 'todo' }];   // 4 was a study session, now gone
  assert.deepEqual(statusesToRestore(before, after), [{ id: 2, status: 'doing' }, { id: 3, status: 'done' }]);
});

test('markedToast: Submitted and Missed can both be taken back', () => {
  const undo = () => {};
  const [sent, sentOpts] = markedToast('submitted', 'Courses', undo);
  const [missed, missedOpts] = markedToast('missed', 'Courses', undo);
  assert.equal(sent, 'Marked as submitted.');
  assert.equal(missed, 'Marked as missed. Courses shows what can be recovered.');
  for (const opts of [sentOpts, missedOpts]) assert.deepEqual(opts.action, { label: 'Undo', onClick: undo });
});
