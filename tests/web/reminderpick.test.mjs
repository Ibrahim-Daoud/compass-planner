import { test } from 'node:test';
import assert from 'node:assert/strict';
import { selectReminders } from '../../web/js/reminderpick.js';
import { wallMs } from '../../web/js/dates.js';

const NOW = wallMs('2026-10-18T09:00');
const mk = (ref, leadMin, fireAt, due, extra = {}) => ({
  key: `assessment:${ref}:${leadMin}`, fireAt, when: due, title: `Quiz ${ref}`, kind: 'quiz',
  raw: { source: 'assessment', ref_id: ref, due, fire_at: fireAt, lead_min: leadMin, ...extra },
});
const sel = (rems, opts = {}) => selectReminders(rems, NOW, { wallMs, ...opts });

test('reminders: after sleep, only the latest missed lead shows for an item still ahead', () => {
  const rems = [
    mk(1, 1440, '2026-10-17T09:30', '2026-10-18T09:30'),
    mk(1, 120, '2026-10-18T07:30', '2026-10-18T09:30'),
    mk(1, 30, '2026-10-18T09:00', '2026-10-18T09:30'),
  ];
  const r = sel(rems);
  assert.deepEqual(r.showNow.map((x) => x.key), ['assessment:1:30']);
  assert.deepEqual(r.silent.map((x) => x.key).sort(), ['assessment:1:120', 'assessment:1:1440']);
});

test('reminders: different items each keep their own latest lead', () => {
  const r = sel([
    mk(1, 120, '2026-10-18T07:30', '2026-10-18T09:30'),
    mk(2, 120, '2026-10-18T07:00', '2026-10-18T09:00'.replace('09:00', '11:00')),
    mk(2, 30, '2026-10-18T08:30', '2026-10-18T11:00'),
  ]);
  assert.deepEqual(r.showNow.map((x) => x.key).sort(), ['assessment:1:120', 'assessment:2:30']);
  assert.deepEqual(r.silent.map((x) => x.key), ['assessment:2:120']);
});

test('reminders: recurring occurrences with the same ref are separate groups', () => {
  const a = mk(5, 30, '2026-10-18T08:30', '2026-10-18T09:30', {});
  const b = mk(5, 30, '2026-10-19T08:30', '2026-10-19T09:30', {});
  b.key = 'assessment:5:30b';
  b.fireAt = '2026-10-18T08:45'; // pretend both are past
  const r = sel([a, b]);
  assert.equal(r.showNow.length, 2);
  assert.equal(r.silent.length, 0);
});

test('reminders: old reminders whose target has passed go silent; recent ones still show', () => {
  const r = sel([
    mk(1, 30, '2026-10-18T06:00', '2026-10-18T06:30'), // long gone
    mk(2, 5, '2026-10-18T08:50', '2026-10-18T08:55'), // 10 min late, target passed
  ]);
  assert.deepEqual(r.silent.map((x) => x.key), ['assessment:1:30']);
  assert.deepEqual(r.showNow.map((x) => x.key), ['assessment:2:5']);
});

test('reminders: future leads are scheduled only when close, and skipped keys are ignored', () => {
  const rems = [
    mk(1, 30, '2026-10-18T09:03', '2026-10-18T09:33'),
    mk(2, 30, '2026-10-18T12:00', '2026-10-18T12:30'),
    mk(3, 30, '2026-10-18T08:30', '2026-10-18T09:30'),
  ];
  const r = sel(rems, { skip: (k) => k === 'assessment:3:30', scheduleWithinMs: 6 * 60000 });
  assert.deepEqual(r.schedule.map((x) => [x.rem.key, x.delayMs]), [['assessment:1:30', 3 * 60000]]);
  assert.equal(r.showNow.length + r.silent.length, 0);
});
