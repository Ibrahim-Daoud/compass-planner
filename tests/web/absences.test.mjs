import { test } from 'node:test';
import assert from 'node:assert/strict';
import { absenceTone, markFromRecord, toneClass } from '../../web/js/absences.js';

test('absences: ratio fallback is amber from half, red from 75%, at one left or at the limit', () => {
  assert.equal(absenceTone(0, 6), 'ok');
  assert.equal(absenceTone(2, 6), 'ok');
  assert.equal(absenceTone(3, 6), 'warn');
  assert.equal(absenceTone(4, 6), 'warn'); // 4 of 6 is past half, under 75%
  assert.equal(absenceTone(5, 6), 'danger');
  assert.equal(absenceTone(6, 6), 'danger');
  assert.equal(absenceTone(3, 4), 'danger');
  assert.equal(absenceTone(1, 2), 'danger'); // one left
  assert.equal(absenceTone(0, 1), 'ok');
  assert.equal(absenceTone(2, null), 'ok');
  assert.equal(absenceTone(1, 0), 'danger'); // a limit of no absences at all
  assert.equal(absenceTone(0, 0), 'ok');
  assert.equal(absenceTone(2, ''), 'ok');
});

test('absences: a risk level about absences can raise the tone but never lower it', () => {
  const med = { level: 'medium', reasons: ['Absences at half the limit (3/6)'] };
  const high = { level: 'high', reasons: ['Absences close to the limit (4/6)'] };
  assert.equal(absenceTone(2, 6, med), 'warn');
  assert.equal(absenceTone(4, 6, med), 'warn');
  assert.equal(absenceTone(5, 6, med), 'danger');
  assert.equal(absenceTone(2, 6, high), 'danger');
  // a risk level caused by something else does not colour the bar
  assert.equal(absenceTone(1, 6, { level: 'critical', reasons: ['Missed quiz'] }), 'ok');
});

test('absences: tone classes', () => {
  assert.equal(toneClass('ok'), '');
  assert.equal(toneClass('warn'), 'is-warn');
  assert.equal(toneClass('danger'), 'is-danger');
});

test('absences: a row of the full log can be marked again like a recent class', () => {
  const record = { id: 9, event_id: 3, date: '2026-02-04', status: 'absent', title: 'Class' };
  assert.deepEqual(markFromRecord(record), { ref_id: 3, date: '2026-02-04', attendance: 'absent' });
});
