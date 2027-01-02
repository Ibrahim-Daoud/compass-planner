import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  fmtMinutes, decimalHours, clockText, weekView, limitState, monthTable, shiftMonth, weeklySummary, dayOffWarning,
  timerNow, parseProjects, endsAtBreak, noteFor,
  importText, keptEndDate,
} from '../../web/js/workkit.js';
import { routeVisible, modulesOf, MODULE_LABELS } from '../../web/js/modulekit.js';

const s = (id, day, minutes, project = 'Pump rig', start = null) => ({ id, day, minutes, project, start, break_min: 0, note: '' });

test('work: durations', () => {
  assert.equal(fmtMinutes(45), '45m');
  assert.equal(fmtMinutes(125), '2h 05m');
  assert.equal(fmtMinutes(0), '0m');
  assert.equal(decimalHours(170), '2.83');
  assert.equal(clockText(3723), '1:02:03');
  assert.equal(clockText(-4), '0:00:00');
});

test('work: a week groups by day and by project, inside the chosen week start', () => {
  const list = [s(1, '2026-11-01', 60), s(2, '2026-11-02', 90, 'Paperwork', '2026-11-02T13:00'),
    s(3, '2026-11-02', 30, 'Pump rig', '2026-11-02T08:00'), s(4, '2026-11-08', 600)];
  const sunday = weekView(list, '2026-11-04', 0);
  assert.deepEqual([sunday.start, sunday.end, sunday.minutes], ['2026-11-01', '2026-11-07', 180]);
  assert.deepEqual(sunday.byProject, [{ project: 'Paperwork', minutes: 90 }, { project: 'Pump rig', minutes: 90 }]);
  assert.deepEqual(sunday.days.map((d) => [d.date, d.minutes, d.sessions.map((x) => x.id)]),
    [['2026-11-02', 120, [3, 2]], ['2026-11-01', 60, [1]]]);
  const monday = weekView(list, '2026-11-04', 1);
  assert.deepEqual([monday.start, monday.minutes], ['2026-11-02', 720]);   // 8 Nov is a Sunday: the Monday week has it
});

test('work: the limit says what is left or how far over', () => {
  assert.equal(limitState(90, null), null);
  assert.deepEqual(limitState(8 * 60, 10), { over: false, text: '2h 00m left', max: 600 });
  assert.deepEqual(limitState(10 * 60, 10), { over: false, text: '0m left', max: 600 });
  assert.deepEqual(limitState(11 * 60 + 5, 10), { over: true, text: 'over by 1h 05m', max: 600 });
});

test('work: the month table leaves neighbouring days blank and counts the limit over the whole week', () => {
  const list = [s(1, '2026-10-31', 9 * 60), s(2, '2026-11-01', 120), s(3, '2026-11-01', 30), s(4, '2026-11-04', 100),
    s(5, '2026-11-30', 45), s(6, '2026-12-01', 500)];
  const t = monthTable(list, '2026-11', 0, { limit: 10, rate: 12 });
  assert.equal(t.rows.length, 5);
  const [first, last] = [t.rows[0], t.rows[4]];
  assert.deepEqual(first.cells.map((c) => c.minutes), [150, 0, 0, 100, 0, 0, 0]);
  assert.equal(first.minutes, 250);
  assert.equal(first.amount, 50);
  assert.equal(first.copy, '2.5\t\t\t1.6667\t\t\t');
  assert.deepEqual(last.cells.map((c) => c.inMonth), [true, true, false, false, false, false, false]);
  assert.equal(last.copy, '\t0.75\t\t\t\t\t');
  assert.equal(t.minutes, 295);
  assert.equal(t.amount, 59);
  assert.equal(t.rows.some((r) => r.over), false);

  // Monday weeks: 26 Oct to 1 Nov holds 31 Oct (another month) and 1 Nov, 11h 30m together.
  const monday = monthTable(list, '2026-11', 1, { limit: 10 });
  assert.deepEqual([monday.rows[0].minutes, monday.rows[0].over, monday.rows[0].amount, monday.amount], [150, true, null, null]);
  assert.equal(monday.rows[0].copy, '\t\t\t\t\t\t2.5');
});

test('work: months move across a year end', () => {
  assert.equal(shiftMonth('2026-12', 1), '2027-01');
  assert.equal(shiftMonth('2026-01', -1), '2025-12');
});

test('work: the weekly summary', () => {
  const view = weekView([s(1, '2026-11-02', 90), s(2, '2026-11-03', 30, '')], '2026-11-02', 0);
  assert.equal(weeklySummary('Harbor Lab', view),
    'Harbor Lab hours, 1 Nov to 7 Nov 2026\nPump rig: 1h 30m (1.50 h)\nNo project: 30m (0.50 h)\nTotal: 2h 00m (2.00 h)');
  assert.equal(weeklySummary('Harbor Lab', weekView([], '2026-11-02', 0)),
    'Harbor Lab hours, 1 Nov to 7 Nov 2026\nNo hours logged.\nTotal: 0m (0.00 h)');
});

test('work: a day off warns and never refuses', () => {
  const place = { name: 'Harbor Lab', days_off: [5] };
  assert.equal(dayOffWarning(place, '2026-11-06'), 'Friday is a day you do not work at Harbor Lab. The hours are kept.');
  assert.equal(dayOffWarning(place, '2026-11-05'), '');
});

test('work: the timer counts on from what the server said, whatever the device clock shows', () => {
  const timer = { worked_sec: 100, break_sec: 10, paused: false };
  assert.deepEqual(timerNow(timer, 5000, 8500), { worked: 103, onBreak: 10 });
  assert.deepEqual(timerNow({ ...timer, paused: true }, 5000, 8500), { worked: 100, onBreak: 13 });
});

test('work: projects are typed one per line', () => {
  assert.deepEqual(parseProjects(' Pump rig \n\nPaperwork\r\n'), ['Pump rig', 'Paperwork']);
});

test('work: an optional section, off until switched on', () => {
  assert.equal(modulesOf({}).work, false);
  assert.equal(MODULE_LABELS.work, 'Work hours');
  assert.equal(routeVisible('work', {}), false);
  assert.equal(routeVisible('work', { modules: { work: true } }), true);
});

test('work: "where the break began" is said only when the end was moved there', () => {
  const end = '2026-11-03T11:00';
  assert.equal(endsAtBreak(true, undefined, end), true);
  assert.equal(endsAtBreak(true, '2026-11-03T15:00', end), true);
  assert.equal(endsAtBreak(true, end, end), false);
  assert.equal(endsAtBreak(true, '2026-11-03T10:30', '2026-11-03T10:30'), false);
  assert.equal(endsAtBreak(false, undefined, end), false);
});

test('work: the daily values copied for a timesheet add up to the totals on the page', () => {
  const sum = (row) => row.copy.split('\t').reduce((n, v) => n + Number(v), 0);
  for (let minutes = 1; minutes <= 180; minutes += 1) {
    const list = Array.from({ length: 31 }, (_, i) => s(i, `2026-12-${String(i + 1).padStart(2, '0')}`, minutes));
    const t = monthTable(list, '2026-12', 1);
    for (const row of t.rows) assert.equal(sum(row).toFixed(2), decimalHours(row.minutes), `${minutes} min, week ${row.n}`);
    assert.equal(t.rows.reduce((n, row) => n + sum(row), 0).toFixed(2), decimalHours(t.minutes), `${minutes} min, month`);
  }
  // Exactly 15 hours must not paste as 15.01, over a 15 hour limit.
  const three = monthTable([s(1, '2026-12-07', 310), s(2, '2026-12-08', 310), s(3, '2026-12-09', 280)], '2026-12', 1, { limit: 15 });
  assert.equal(three.rows[1].over, false);
  assert.equal(sum(three.rows[1]).toFixed(2), '15.00');
});

test('work: the week over the new year is one week, split between two months', () => {
  const list = [s(1, '2026-12-27', 60), s(2, '2026-12-28', 60), s(3, '2026-12-31', 120, 'Pump rig', '2026-12-31T23:00'),
    s(4, '2027-01-01', 180), s(5, '2027-01-02', 60), s(6, '2027-01-03', 30)];
  const sunday = weekView(list, '2027-01-01', 0);
  assert.deepEqual([sunday.start, sunday.end, sunday.minutes], ['2026-12-27', '2027-01-02', 480]);
  const monday = weekView(list, '2026-12-31', 1);
  assert.deepEqual([monday.start, monday.end, monday.minutes], ['2026-12-28', '2027-01-03', 450]);
  for (const [start, december, january] of [[0, 240, 240], [1, 180, 270]]) {
    const last = monthTable(list, '2026-12', start, { limit: 5 }).rows.at(-1);
    const first = monthTable(list, '2027-01', start, { limit: 5 }).rows[0];
    assert.deepEqual([last.minutes, first.minutes, last.over, first.over], [december, january, true, true]);
    assert.deepEqual(last.cells.map((c) => c.date), first.cells.map((c) => c.date));
  }
});

test('work: a half typed note belongs to its own timer', () => {
  const saved = { at: '2026-11-03T09:00:00', text: 'Bled the line' };
  assert.equal(noteFor(saved, '2026-11-03T09:00:00'), 'Bled the line');
  assert.equal(noteFor(saved, '2026-11-04T09:00:00'), '');       // that timer was stopped on another device
  assert.equal(noteFor(null, '2026-11-04T09:00:00'), '');
  assert.equal(noteFor('typed in 1.1.0', '2026-11-04T09:00:00'), 'typed in 1.1.0');
});

test('work: what an import says', () => {
  const out = { added: 2, minutes: 90, skipped: 0, empty: 0 };
  assert.equal(importText(out, 'Harbor Lab'), 'Imported 2 sessions (1h 30m) into Harbor Lab.');
  assert.equal(importText({ added: 1, minutes: 60, skipped: 3, empty: 2 }, 'Harbor Lab'),
    'Imported 1 session (1h 00m) into Harbor Lab. 3 already here. Left out 2 with no time.');
  assert.equal(importText({ added: 0, minutes: 0, skipped: 3, empty: 0 }, 'Harbor Lab'),
    'Nothing new to import into Harbor Lab. 3 already here.');
});

test('work: the edit form says when a session keeps an end date it has no field for', () => {
  const over = (start, end) => keptEndDate({ start, end });
  assert.equal(over(null, null), '');
  assert.equal(over('2026-11-02T22:00', '2026-11-03T02:00'), '');
  assert.equal(over('2026-11-02T09:00', '2026-11-03T09:00'), 'It ends the next day, and that is kept.');
  assert.equal(over('2026-11-02T09:00', '2026-11-04T08:00'), 'It ends 2 days after the date, and that is kept.');
});

test('work: an import says how many deleted sessions it left out', () => {
  assert.equal(importText({ added: 0, skipped: 2, deleted: 1, empty: 0, minutes: 0 }, 'Harbor Lab'),
    'Nothing new to import into Harbor Lab. 2 already here. Left out 1 you had deleted.');
});
