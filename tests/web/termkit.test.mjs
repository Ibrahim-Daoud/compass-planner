import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ApiError, serverText } from '../../web/js/api.js';
import { rolloverBody, validateRollover, errorField, workAhead, summaryLines, snoozeRecord, isSnoozed, archivedOfTerm } from '../../web/js/termkit.js';

const form = {
  oldName: '  Fall   2026 ', oldEnd: '2026-12-17', name: 'Spring 2027', start: '2027-01-10', end: '2027-05-13',
  archiveIds: ['1'], endEventIds: [],
};

test('rolloverBody trims names and sends ids as numbers', () => {
  assert.deepEqual(rolloverBody(form), {
    old_name: 'Fall 2026', old_end: '2026-12-17', name: 'Spring 2027', start: '2027-01-10', end: '2027-05-13',
    archive_ids: [1], end_event_ids: [],
  });
});

test('validateRollover passes a good body and names each bad field', () => {
  assert.deepEqual(validateRollover(rolloverBody(form)), {});
  const bad = (over) => Object.keys(validateRollover(rolloverBody({ ...form, ...over })));
  assert.deepEqual(bad({ name: '  ' }), ['name']);
  assert.deepEqual(bad({ name: 'x'.repeat(61) }), ['name']);
  assert.deepEqual(bad({ oldName: '' }), []);
  assert.deepEqual(bad({ oldEnd: '' }), ['old_end']);
  assert.deepEqual(bad({ start: '2026-12-17' }), ['start']);
  assert.deepEqual(bad({ start: '2027-02-30' }), ['start']);
  assert.deepEqual(bad({ end: '2027-01-10' }), ['end']);
});

test('errorField reads the field from a server message', () => {
  assert.deepEqual(errorField('name: is required'), { field: 'name', text: 'is required' });
  const sent = new ApiError('Start must be after the end.', { status: 400, data: { error: 'start: must be after the end' } });
  assert.deepEqual(errorField(serverText(sent)), { field: 'start', text: 'must be after the end' });     // not the reworded one
  assert.equal(serverText(new ApiError('Compass server is not reachable.')), 'Compass server is not reachable.');
  assert.deepEqual(errorField('Compass server is not reachable.'),
    { field: null, text: 'Compass server is not reachable.' });
});

const preview = {
  containers: [
    { id: 1, code: 'CS 101', title: 'Programming', open_tasks: 2, upcoming: [{ title: 'Final', due: '2026-12-30T09:00' }] },
    { id: 2, code: 'LAB', title: 'Lab project', open_tasks: 0, upcoming: [] },
  ],
  loose_events: [{ id: 9, title: 'Gym' }],
};

test('workAhead and summaryLines show what is archived and what is still ahead', () => {
  assert.equal(workAhead(preview.containers[0]), '2 open tasks, Final (due 30 Dec)');
  assert.equal(workAhead(preview.containers[1]), 'Nothing left to do');
  assert.deepEqual(summaryLines(preview, { archive_ids: [1], end_event_ids: [9] }), [
    'Archived: CS 101', 'Kept: LAB', 'Still ahead in archived courses: 2 open tasks, 1 upcoming deadline.',
    'Ends with the old term: Gym', 'Nothing is deleted, and a backup is saved first.',
  ]);
  assert.deepEqual(summaryLines(preview, { archive_ids: [], end_event_ids: [] }),
    ['No course is archived.', 'Kept: CS 101, LAB', 'Nothing is deleted, and a backup is saved first.']);
});

test('a dismissed new-term banner stays away for 14 days and no longer', () => {
  const record = snoozeRecord('2026-12-24', '2026-12-17');
  assert.ok(isSnoozed(record, '2026-12-24', '2026-12-17'));
  assert.ok(isSnoozed(record, '2027-01-06', '2026-12-17'));      // day 13
  assert.ok(!isSnoozed(record, '2027-01-07', '2026-12-17'));     // day 14
});

test('a dismissal does not hide another term, a clock set back or a broken value', () => {
  const record = snoozeRecord('2026-12-24', '2026-12-17');
  assert.ok(!isSnoozed(record, '2026-12-25', '2027-05-13'));
  assert.ok(!isSnoozed(record, '2026-12-23', '2026-12-17'));
  for (const broken of [null, 'yes', {}, { on: 'soon', end: '2026-12-17' }]) {
    assert.ok(!isSnoozed(broken, '2026-12-24', '2026-12-17'));
  }
});

test('the courses archived with a term are found by its name', () => {
  const courses = [
    { id: 1, term: 'Fall 2026', archived: 1 }, { id: 2, term: 'Fall 2026', archived: 0 },
    { id: 3, term: 'Spring 2026', archived: 1 }, { id: 4, term: '', archived: 1 },
  ];
  assert.deepEqual(archivedOfTerm(courses, 'Fall 2026').map((c) => c.id), [1]);
});
