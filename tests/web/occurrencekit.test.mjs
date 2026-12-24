import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as K from '../../web/js/occurrencekit.js';

const lecture = {
  key: 'event:12:2026-10-19', source: 'event', ref_id: 12, date: '2026-10-19', recurring: 1, skipped: 0, moved: 0,
  title: 'SW 610 Lecture', start: '2026-10-19T10:00', end: '2026-10-19T10:50', required: 1, kind: 'lecture', all_day: 0,
  original_start: null, original_end: null,
};

test('parseKey reads the event id and the original date', () => {
  assert.deepEqual(K.parseKey('event:12:2026-10-19'), { eventId: 12, date: '2026-10-19' });
  assert.equal(K.parseKey('task:3:due'), null);
  assert.equal(K.parseKey(undefined), null);
});

test('occurrenceOf works for calendar items and Today occurrences', () => {
  const occ = K.occurrenceOf(lecture);
  assert.equal(occ.eventId, 12);
  assert.equal(occ.date, '2026-10-19');
  assert.equal(occ.recurring, true);
  const today = K.occurrenceOf({ key: 'event:12:2026-10-19', event_id: 12, date: '2026-10-19', recurring: true, title: 'x', start: 'a', end: 'b' });
  assert.equal(today.eventId, 12);
  assert.equal(K.occurrenceOf({ source: 'task', key: 'task:1:due' }), null);
  assert.equal(K.occurrenceOf(null), null);
  assert.equal(K.occurrenceOf({ source: 'event', key: 'nonsense' }), null);
});

test('only a weekly, timed occurrence can change by itself', () => {
  assert.equal(K.canChangeDay(K.occurrenceOf(lecture)), true);
  assert.equal(K.canChangeDay(K.occurrenceOf({ ...lecture, recurring: 0 })), false);
  assert.equal(K.canChangeDay(K.occurrenceOf({ ...lecture, all_day: 1 })), false);
  assert.equal(K.canChangeDay(null), false);
});

test('the absence note is for required lectures and labs only', () => {
  assert.equal(K.countsAsAbsence(K.occurrenceOf(lecture)), true);
  assert.equal(K.countsAsAbsence(K.occurrenceOf({ ...lecture, kind: 'lab' })), true);
  assert.equal(K.countsAsAbsence(K.occurrenceOf({ ...lecture, required: 0 })), false);
  assert.equal(K.countsAsAbsence(K.occurrenceOf({ ...lecture, kind: 'work' })), false);
  assert.equal(K.ABSENCE_NOTE, 'This counts as an absence in Moodle; Compass only changes your plan.');
});

test('state and API path', () => {
  assert.equal(K.stateOf(K.occurrenceOf(lecture)), 'normal');
  assert.equal(K.stateOf(K.occurrenceOf({ ...lecture, skipped: 1 })), 'skipped');
  assert.equal(K.stateOf(K.occurrenceOf({ ...lecture, moved: 1 })), 'moved');
  assert.equal(K.path(K.occurrenceOf(lecture)), 'events/12/occurrences/2026-10-19');
});

test('a moved day keeps its original date for the path, and says where it came from', () => {
  const moved = K.occurrenceOf({ ...lecture, moved: 1, start: '2026-10-21T17:00', end: '2026-10-21T17:50',
    original_start: '2026-10-19T10:00', original_end: '2026-10-19T10:50' });
  assert.equal(K.path(moved), 'events/12/occurrences/2026-10-19');
  assert.equal(K.usualRange(moved), '10:00–10:50');
  assert.equal(K.movedTitle(moved), 'Moved from Mon 19 Oct 10:00–10:50');
  assert.equal(K.summaryLine(moved), 'Wed 21 Oct, 17:00–17:50. Moved from Mon 19 Oct, 10:00–10:50.');
  assert.equal(K.movedTitle(K.occurrenceOf(lecture)), '');
});

test('summary lines', () => {
  assert.equal(K.summaryLine(K.occurrenceOf(lecture)), 'Mon 19 Oct, 10:00–10:50. Repeats every week.');
  assert.equal(K.summaryLine(K.occurrenceOf({ ...lecture, skipped: 1 })), 'Mon 19 Oct, 10:00–10:50. Skipped.');
});

test('the change-time form starts from the current time and is checked before sending', () => {
  const occ = K.occurrenceOf(lecture);
  assert.deepEqual(K.moveDefaults(occ), { date: '2026-10-19', start_time: '10:00', end_time: '10:50' });
  assert.equal(K.moveProblem({ date: '2026-10-19', start_time: '17:00', end_time: '18:00' }), null);
  assert.equal(K.moveProblem({ date: '', start_time: '17:00', end_time: '18:00' }), 'Pick the day.');
  assert.equal(K.moveProblem({ date: '2026-10-19', start_time: '', end_time: '18:00' }), 'Add a start and an end time.');
  assert.equal(K.moveProblem({ date: '2026-10-19', start_time: '18:00', end_time: '17:00' }), 'The end has to be after the start.');
  assert.deepEqual(K.moveBody({ date: '2026-10-21', start_time: '17:00', end_time: '18:30' }),
    { action: 'move', start: '2026-10-21T17:00', end: '2026-10-21T18:30' });
});

test('calm labels and toast messages', () => {
  assert.equal(K.skippedLabel(true), 'Skipped today');
  assert.equal(K.skippedLabel(false), 'Skipped');
  const occ = K.occurrenceOf(lecture);
  assert.equal(K.doneMessage('skip', occ, {}), 'Skipped SW 610 Lecture on Mon 19 Oct. This counts as an absence in Moodle; Compass only changes your plan.');
  assert.equal(K.doneMessage('skip', K.occurrenceOf({ ...lecture, kind: 'work' }), {}), 'Skipped SW 610 Lecture on Mon 19 Oct.');
  assert.equal(K.doneMessage('restore', occ, {}), 'SW 610 Lecture is back on Mon 19 Oct.');
  assert.equal(K.doneMessage('move', occ, { warnings: ['Overlaps Team meeting (16:30-17:30).'] }),
    'Moved SW 610 Lecture, Mon 19 Oct. Overlaps Team meeting (16:30-17:30).');
  assert.equal(K.doneMessage('move', occ, null), 'Moved SW 610 Lecture, Mon 19 Oct.');
  assert.deepEqual(K.TOPICS, ['events', 'attendance']);
});
