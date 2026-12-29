import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as D from '../../web/js/dates.js';

test('wallMs / normalize accept dates and datetimes, reject impossible values', () => {
  assert.equal(D.normalize('2026-10-16'), '2026-10-16');
  assert.equal(D.normalize('2026-10-16T09:05'), '2026-10-16T09:05');
  assert.equal(D.normalize('2026-10-16 09:05:30'), '2026-10-16T09:05');
  assert.equal(D.normalize('2026-02-31'), null);
  assert.equal(D.normalize('16/10/2026'), null);
  assert.ok(Number.isNaN(D.wallMs(null)));
});

test('addDays keeps the format and crosses month and year', () => {
  assert.equal(D.addDays('2026-10-31', 1), '2026-11-01');
  assert.equal(D.addDays('2026-12-31T23:30', 1), '2027-01-01T23:30');
  assert.equal(D.addDays('2026-03-01', -1), '2026-02-28');
  assert.equal(D.addMinutes('2026-10-16T23:50', 20), '2026-10-17T00:10');
});

test('day of week is 0 = Sunday and weeks start on Sunday', () => {
  assert.equal(D.dayOfWeek('2026-10-16'), 5); // Friday
  assert.equal(D.dayOfWeek('2026-10-18T10:00'), 0); // Sunday
  assert.equal(D.weekStart('2026-10-16'), '2026-10-11');
  assert.equal(D.weekStart('2026-10-11'), '2026-10-11');
  assert.equal(D.weekStart('2026-10-17'), '2026-10-11'); // Saturday belongs to the same week
  const days = D.weekDays('2026-10-14');
  assert.equal(days.length, 7);
  assert.equal(days[0], '2026-10-11');
  assert.equal(days[6], '2026-10-17');
});

test('weeks can start on Monday', () => {
  assert.equal(D.weekStart('2026-10-16', 1), '2026-10-12');
  assert.equal(D.weekStart('2026-10-12', 1), '2026-10-12');
  assert.equal(D.weekStart('2026-10-18', 1), '2026-10-12'); // Sunday ends a Monday week
  const days = D.weekDays('2026-10-14', 1);
  assert.deepEqual([days[0], days[6]], ['2026-10-12', '2026-10-18']);
  assert.equal(D.weekStart('2026-10-16'), '2026-10-11'); // default stays Sunday
});

test('diffMinutes and diffDays', () => {
  assert.equal(D.diffMinutes('2026-10-16T09:00', '2026-10-16T10:15'), 75);
  assert.equal(D.diffMinutes('2026-10-16T23:00', '2026-10-17T00:30'), 90);
  assert.equal(D.diffDays('2026-10-16T23:59', '2026-10-17T00:01'), 1);
  assert.equal(D.diffDays('2026-10-20', '2026-10-16'), -4);
});

test('time helpers', () => {
  assert.equal(D.timeToMin('08:30'), 510);
  assert.equal(D.minToTime(510), '08:30');
  assert.equal(D.minToTime(1470), '00:30');
  assert.equal(D.minToTime(1470, false), '24:30');
  assert.equal(D.timePart('2026-10-16T09:05'), '09:05');
  assert.equal(D.timePart('2026-10-16'), '');
  assert.equal(D.floorTo('2026-10-16T09:47', 30), '2026-10-16T09:30');
});

test('formatting', () => {
  assert.equal(D.formatDate('2026-10-16'), 'Fri 16 Oct');
  assert.equal(D.formatDate('2026-10-16T09:00', 'long'), 'Friday, 16 October');
  assert.equal(D.formatDate('2026-10-16', 'dmy'), '16 Oct 2026');
  assert.equal(D.formatDateTime('2026-10-16T09:00'), 'Fri 16 Oct, 09:00');
  assert.equal(D.formatRange('2026-10-16T09:00', '2026-10-16T10:15'), '09:00–10:15');
  assert.equal(D.formatRange('2026-10-16T23:00', '2026-10-17T00:30'), '23:00–00:30');
  assert.equal(D.durationLabel(25), '25 min');
  assert.equal(D.durationLabel(60), '1 h');
  assert.equal(D.durationLabel(95), '1 h 35 min');
});

test('relative labels for datetimes', () => {
  const now = '2026-10-16T08:00';
  assert.equal(D.relative('2026-10-16T08:00', now), 'now');
  assert.equal(D.relative('2026-10-16T08:45', now), 'in 45 min');
  assert.equal(D.relative('2026-10-17T04:00', now), 'in 20 h');
  assert.equal(D.relative('2026-10-17T09:00', now), 'tomorrow 09:00');
  assert.equal(D.relative('2026-10-20T09:00', now), 'Tue 09:00');
  assert.equal(D.relative('2026-10-30T09:00', now), 'in 14 d');
  assert.equal(D.relative('2026-10-16T07:30', now), 'overdue 30 min');
  assert.equal(D.relative('2026-10-16T02:00', now), 'overdue 6 h');
  assert.equal(D.relative('2026-10-14T07:00', now), 'overdue 2 d');
});

test('relative labels for dates', () => {
  const now = '2026-10-16T08:00';
  assert.equal(D.relative('2026-10-16', now), 'today');
  assert.equal(D.relative('2026-10-17', now), 'tomorrow');
  assert.equal(D.relative('2026-10-20', now), 'Tue');
  assert.equal(D.relative('2026-10-14', now), 'overdue 2 d');
  assert.equal(D.relative('', now), '');
});

test('dueState buckets', () => {
  const now = '2026-10-16T08:00';
  assert.equal(D.dueState('2026-10-15T23:59', now), 'overdue');
  assert.equal(D.dueState('2026-10-16T20:00', now), 'soon');
  assert.equal(D.dueState('2026-10-18T20:00', now), 'near');
  assert.equal(D.dueState('2026-10-22', now), 'week');
  assert.equal(D.dueState('2026-11-22', now), 'later');
  assert.equal(D.dueState(null, now), 'none');
  assert.equal(D.dueState('2026-10-16', now), 'soon'); // date-only counts as 23:59
});

test('logicalToday keeps the previous day until sleep time after midnight', () => {
  assert.equal(D.logicalToday('2026-10-17T00:10', '00:30', '08:00'), '2026-10-16');
  assert.equal(D.logicalToday('2026-10-17T00:45', '00:30', '08:00'), '2026-10-17');
  assert.equal(D.logicalToday('2026-10-17T23:10', '23:00', '07:00'), '2026-10-17');
  // Sleep equal to wake: a 24-hour day that starts at that time (as engine.day_window).
  assert.equal(D.logicalToday('2026-10-17T07:00', '08:00', '08:00'), '2026-10-16');
});

test('greeting', () => {
  assert.equal(D.greeting('2026-10-16T09:00'), 'Good morning');
  assert.equal(D.greeting('2026-10-16T14:00'), 'Good afternoon');
  assert.equal(D.greeting('2026-10-16T20:00'), 'Good evening');
  assert.equal(D.greeting('2026-10-16T02:00'), 'Late night');
});

test('reminder lead lists round-trip', () => {
  assert.deepEqual(D.parseLeadList('3d 1d 2h'), [4320, 1440, 120]);
  assert.deepEqual(D.parseLeadList('15, 2h,15m'), [120, 15]);
  assert.deepEqual(D.parseLeadList(''), []);
  assert.equal(D.parseLeadList('soon'), null);
  assert.equal(D.parseLeadList('0m'), null);
  assert.equal(D.formatLeadList([4320, 1440, 120, 15, 90]), '3d 1d 2h 15m 90m');
});

test('overlaps and compareISO', () => {
  assert.ok(D.overlaps('2026-10-16T09:00', '2026-10-16T10:00', '2026-10-16T09:30', '2026-10-16T11:00'));
  assert.ok(!D.overlaps('2026-10-16T09:00', '2026-10-16T10:00', '2026-10-16T10:00', '2026-10-16T11:00'));
  assert.deepEqual(['b', null, 'a'].sort(D.compareISO), ['a', 'b', null]);
});

test('weekStartDay reads the setting: Monday unless it is 0', async () => {
  const { weekStartDay } = await import('../../web/js/store.js');
  assert.equal(weekStartDay({}), 1);
  assert.equal(weekStartDay({ week_start: 0 }), 0);
  assert.equal(weekStartDay({ week_start: 1 }), 1);
  assert.equal(weekStartDay({ week_start: 6 }), 6);
});
