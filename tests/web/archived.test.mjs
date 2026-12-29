import { test } from 'node:test';
import assert from 'node:assert/strict';
import { archivedOnly, createStore, withoutArchived } from '../../web/js/store.js';

const courses = [{ id: 1, code: 'SW 612', archived: 1 }, { id: 2, code: 'SW 614', archived: 0 }];

test('withoutArchived drops the rows of archived courses and nothing else', () => {
  const rows = [{ id: 10, course_id: 1 }, { id: 11, course_id: 2 }, { id: 12, course_id: null }, { id: 13 }];
  const before = structuredClone(rows);
  assert.deepEqual(withoutArchived(rows, courses).map((r) => r.id), [11, 12, 13]);
  assert.deepEqual(rows, before);
  assert.deepEqual(withoutArchived(rows, []).map((r) => r.id), [10, 11, 12, 13]);
});

test('a task form keeps the archived course its task already has', () => {
  const store = createStore({ courses });
  assert.deepEqual(store.courses().map((c) => c.id), [2]);
  assert.deepEqual(store.courses({ keep: 1 }).map((c) => c.id), [1, 2]);
  assert.deepEqual(store.courses({ keep: null }).map((c) => c.id), [2]);
});

test('archivedOnly lists what the Courses page offers to open again, by code', () => {
  const all = [{ id: 1, code: 'ZOO 1', archived: 1 }, { id: 2, code: 'ART 2', archived: 0 }, { id: 3, code: 'BIO 3', archived: 1 }];
  assert.deepEqual(archivedOnly(all).map((c) => c.code), ['BIO 3', 'ZOO 1']);
  assert.deepEqual(archivedOnly(undefined), []);
});
