import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  fmtMinutes, decimalHours, clockText, weekView, limitState, monthTable, shiftMonth, weeklySummary, dayOffWarning,
  timerNow, parseProjects,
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
  assert.equal(first.copy, '2.5\t\t\t1.67\t\t\t');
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
