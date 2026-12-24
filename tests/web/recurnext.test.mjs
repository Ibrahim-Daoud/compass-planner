import { test } from 'node:test';
import assert from 'node:assert/strict';
import { remember, verdict, entryFor } from '../../web/js/recurnext.js';

const next = { id: 9, title: 'Weekly review', due: '2026-10-25T20:00', status: 'todo' };

test('recurnext: remembers the spawned copy and ignores null', () => {
  assert.equal(entryFor(null), null);
  const m = remember({}, 3, next);
  assert.deepEqual(m[3], { id: 9, title: 'Weekly review', due: '2026-10-25T20:00' });
  assert.deepEqual(remember(m, 4, null), m);
});

test('recurnext: keeps only the newest entries', () => {
  let m = {};
  for (let i = 1; i <= 60; i++) m = remember(m, i, { id: 100 + i, title: 't', due: null });
  assert.equal(Object.keys(m).length, 40);
  assert.ok(m[60] && !m[1]);
});

test('recurnext: untouched todo copy is safe to delete', () => {
  const e = entryFor(next);
  assert.equal(verdict(e, { ...next }), 'delete');
});

test('recurnext: edited or started copy asks first', () => {
  const e = entryFor(next);
  assert.equal(verdict(e, { ...next, title: 'Weekly review v2' }), 'ask');
  assert.equal(verdict(e, { ...next, due: '2026-10-26T20:00' }), 'ask');
  assert.equal(verdict(e, { ...next, status: 'doing' }), 'ask');
});

test('recurnext: done, dropped, missing or unknown copies are left alone', () => {
  const e = entryFor(next);
  assert.equal(verdict(e, { ...next, status: 'done' }), 'leave');
  assert.equal(verdict(e, { ...next, status: 'dropped' }), 'leave');
  assert.equal(verdict(e, null), 'gone');
  assert.equal(verdict(null, next), 'none');
});
