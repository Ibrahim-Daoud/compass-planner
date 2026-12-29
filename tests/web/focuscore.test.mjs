import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as F from '../../web/js/focuscore.js';

const T0 = Date.UTC(2026, 9, 18, 9, 0, 0);
const min = (n) => n * 60 * 1000;

test('focus: remaining time comes from timestamps, not ticks', () => {
  const s = F.newSession({ nowMs: T0, plannedMin: 25 });
  assert.equal(F.remainingMs(s, T0), min(25));
  assert.equal(F.remainingMs(s, T0 + min(10)), min(15));
  assert.equal(F.isDone(s, T0 + min(24)), false);
  assert.equal(F.isDone(s, T0 + min(25)), true);
  assert.equal(F.remainingMs(s, T0 + min(90)), 0);
});

test('focus: pausing stops the clock and resuming shifts the end', () => {
  let s = F.newSession({ nowMs: T0, plannedMin: 25 });
  s = F.pause(s, T0 + min(10));
  assert.equal(F.isPaused(s), true);
  assert.equal(F.remainingMs(s, T0 + min(60)), min(15));
  assert.equal(F.isDone(s, T0 + min(60)), false);
  assert.equal(F.endsAtMs(s), null);
  s = F.resume(s, T0 + min(30)); // paused for 20 minutes
  assert.equal(F.isPaused(s), false);
  assert.equal(F.remainingMs(s, T0 + min(30)), min(15));
  assert.equal(F.endsAtMs(s), T0 + min(45));
  assert.equal(F.isDone(s, T0 + min(45)), true);
});

test('focus: logged minutes for a full run and for ending early', () => {
  const s = F.newSession({ nowMs: T0, plannedMin: 50 });
  assert.equal(F.loggedMinutes(s, T0 + min(70), true), 50);
  assert.equal(F.loggedMinutes(s, T0 + min(12) + 20 * 1000, false), 12);
  assert.equal(F.loggedMinutes(s, T0 + min(12) + 40 * 1000, false), 13);
  assert.equal(F.loggedMinutes(s, T0 + 20 * 1000, false), 0);
  assert.equal(F.loggedMinutes(s, T0 + min(500), false), 50); // never more than planned
  const p = F.pause(s, T0 + min(5));
  assert.equal(F.loggedMinutes(p, T0 + min(500), false), 5);
});

test('focus: a session that ended long ago is stale, a fresh end is not', () => {
  const s = F.newSession({ nowMs: T0, plannedMin: 25 });
  assert.equal(F.isStale(s, T0 + min(25) + 30 * 1000), false);
  assert.equal(F.isStale(s, T0 + min(30)), true);
  assert.equal(F.isStale(F.pause(s, T0 + min(3)), T0 + min(300)), false);
});

test('focus: sanitize rejects junk and keeps good sessions', () => {
  assert.equal(F.sanitize(null), null);
  assert.equal(F.sanitize({ startMs: 'x', plannedMin: 25 }), null);
  assert.equal(F.sanitize({ startMs: T0, plannedMin: 0 }), null);
  const s = F.newSession({ nowMs: T0, plannedMin: 25, taskId: 7, courseId: '', category: 'research', label: 'Report' });
  const back = F.sanitize(JSON.parse(JSON.stringify(s)));
  assert.equal(back.taskId, 7);
  assert.equal(back.courseId, null);
  assert.equal(back.category, 'research');
  assert.equal(back.label, 'Report');
});

test('focus: clock text and clamping', () => {
  assert.equal(F.formatClock(min(25)), '25:00');
  assert.equal(F.formatClock(1), '00:01');
  assert.equal(F.formatClock(min(75)), '1:15:00');
  assert.equal(F.formatClock(0), '00:00');
  assert.equal(F.clampMinutes(0), 1);
  assert.equal(F.clampMinutes(9999), 240);
  assert.equal(F.clampMinutes('abc', 25), 25);
  assert.equal(F.spokenRemaining(min(12) - 5), '12 minutes left');
  assert.equal(F.spokenRemaining(0), 'Time is up');
});

test('focus: totals by category and the 20-minute minimum', () => {
  const rows = [
    { category: 'academic', minutes: 25 },
    { category: 'club', minutes: 40 },
    { category: 'academic', minutes: 10 },
  ];
  const totals = F.totalsByCategory(rows);
  assert.deepEqual(totals.map((t) => [t.category, t.minutes, t.sessions]), [['academic', 35, 2], ['club', 40, 1]].sort((a, b) => b[1] - a[1]));
  assert.equal(F.coversMinimum(rows), true);
  assert.equal(F.coversMinimum([{ category: 'academic', minutes: 19 }, { category: 'club', minutes: 60 }]), false);
});

test('focus: a long gap between heartbeats means the session was interrupted', () => {
  let s = F.newSession({ nowMs: T0, plannedMin: 25 });
  assert.equal(s.lastSeen, T0);
  s = F.touch(s, T0 + min(10)); // last tick before the computer slept
  assert.equal(F.isInterrupted(s, T0 + min(10) + 5000), false);
  assert.equal(F.isInterrupted(s, T0 + min(10) + 89 * 1000), false);
  // wakes at minute 26: past the end, but the clock was not watched, so it is not "completed"
  assert.equal(F.isDone(s, T0 + min(26)), true);
  assert.equal(F.isInterrupted(s, T0 + min(26)), true);
  assert.equal(F.seenMinutes(s), 10);
  const marked = F.markInterrupted(s);
  assert.equal(marked.stale, true);
  assert.equal(marked.interrupted, true);
  assert.equal(F.isInterrupted(marked, T0 + min(30)), false); // already flagged
});

test('focus: seen minutes ignore paused time and never exceed the plan', () => {
  let s = F.newSession({ nowMs: T0, plannedMin: 25 });
  s = F.pause(s, T0 + min(5));
  s = F.resume(s, T0 + min(15)); // 10 minutes paused
  assert.equal(s.lastSeen, T0 + min(15));
  s = F.touch(s, T0 + min(22)); // 12 focused minutes so far
  assert.equal(F.seenMinutes(s), 12);
  s = F.touch(s, T0 + min(200));
  assert.equal(F.seenMinutes(s), 25);
});

test('focus: paused and old-format sessions are never flagged; heartbeat writes are throttled', () => {
  let s = F.newSession({ nowMs: T0, plannedMin: 25 });
  assert.equal(F.isInterrupted(F.pause(s, T0 + min(2)), T0 + min(60)), false);
  const old = F.sanitize({ startMs: T0, plannedMin: 25 });
  assert.equal(old.lastSeen, null);
  assert.equal(F.isInterrupted(old, T0 + min(60)), false);
  assert.equal(F.sanitize(F.touch(s, T0 + 1234)).lastSeen, T0 + 1234);
  assert.equal(F.shouldPersistHeartbeat(T0, T0 + 4000), false);
  assert.equal(F.shouldPersistHeartbeat(T0, T0 + 5000), true);
  assert.equal(F.shouldPersistHeartbeat(0, T0), true);
});

test('focus: shell chip text', () => {
  let s = F.newSession({ nowMs: T0, plannedMin: 25 });
  assert.equal(F.chipText(null, T0), null);
  assert.equal(F.chipText(s, T0 + min(12) + 30000), 'Focus 12:30');
  assert.equal(F.chipText(F.pause(s, T0 + min(5)), T0 + min(60)), 'Focus 20:00 paused');
  assert.equal(F.chipText(F.markInterrupted(s), T0), 'Focus: log it');
});

test('focus: last days total per day and per course, newest day last', () => {
  const rows = [
    { started_at: '2026-12-16T09:00', minutes: 50, course_id: 3, category: 'academic' },
    { started_at: '2026-12-16T15:00', minutes: 25, course_id: 4, category: 'academic' },
    { started_at: '2026-12-14T20:00', minutes: 30, course_id: 3, category: 'academic' },
    { started_at: '2026-12-15T10:00', minutes: 20, course_id: null, category: 'club' },
    { started_at: '2026-12-09T10:00', minutes: 99, course_id: 3, category: 'academic' }, // before the window
    { started_at: '2026-12-17T10:00', minutes: 99, course_id: 3, category: 'academic' }, // after today
    { started_at: '2026-12-16T10:00', minutes: 'x', course_id: 3 },
  ];
  const w = F.lastDays(rows, '2026-12-16', 7);
  assert.equal(w.total, 125);
  assert.equal(w.sessions, 5);
  assert.deepEqual(w.days.map((d) => d.date), ['2026-12-10', '2026-12-11', '2026-12-12', '2026-12-13', '2026-12-14', '2026-12-15', '2026-12-16']);
  assert.deepEqual(w.days.map((d) => d.minutes), [0, 0, 0, 0, 30, 20, 75]);
  assert.deepEqual(w.byCourse, [{ course_id: 3, minutes: 80, sessions: 3 }, { course_id: 4, minutes: 25, sessions: 1 }, { course_id: null, minutes: 20, sessions: 1 }]);
});

test('focus: last days with nothing logged, or bad rows', () => {
  const w = F.lastDays(null, '2026-12-16', 3);
  assert.equal(w.total, 0);
  assert.equal(w.days.length, 3);
  assert.deepEqual(w.byCourse, []);
  assert.equal(F.lastDays([{ started_at: null, minutes: 5 }], '2026-12-16', 3).total, 0);
});

test('task picker: tasks with the same name are told apart by their due date', () => {
  const labels = F.taskLabels([
    { id: 1, title: 'Prepare: Weekly quiz', course_code: 'CS 101', due: '2027-01-15T23:59' },
    { id: 2, title: 'Prepare: Weekly quiz', course_code: 'CS 101', due: '2027-01-22T23:59' },
    { id: 3, title: 'Read chapter 2', course_code: 'CS 101', due: '2027-01-15T23:59' },
    { id: 4, title: 'Call home', due: null },
  ]);
  assert.deepEqual(labels, [
    'Prepare: Weekly quiz · CS 101 · due Fri 15 Jan',
    'Prepare: Weekly quiz · CS 101 · due Fri 22 Jan',
    'Read chapter 2 · CS 101',
    'Call home',
  ]);
});

test('focus picker: work waiting to be marked goes after the work still ahead', () => {
  const tasks = [{ id: 1, assessment_id: 7 }, { id: 2, assessment_id: null }, { id: 3, assessment_id: 8 }, { id: 4, assessment_id: 7 }];
  assert.deepEqual(F.awaitingLast(tasks, new Set([7])).map((t) => t.id), [2, 3, 1, 4]);
  assert.deepEqual(F.awaitingLast(tasks, new Set()).map((t) => t.id), [1, 2, 3, 4]);
});
