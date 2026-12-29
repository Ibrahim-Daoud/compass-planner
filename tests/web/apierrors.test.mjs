import { test } from 'node:test';
import assert from 'node:assert/strict';
import { friendlyError } from '../../web/js/api.js';

test('a server message that starts with a field name reads as a sentence', () => {
  assert.equal(friendlyError('weight: must be at most 100'), 'Weight must be at most 100.');
  assert.equal(friendlyError('title: is required and cannot be empty'), 'Title is required and cannot be empty.');
  assert.equal(friendlyError('repeat_until: must not be before the start date'), 'Repeat until must not be before the start date.');
  assert.equal(friendlyError('days_of_week: required for weekly events'), 'Days of week: required for weekly events.');
});

test('messages already written for people are left alone', () => {
  for (const text of ['Kept. Nothing was deleted.', 'This folder cannot be written to.', 'Unknown field: due_at', '']) {
    assert.equal(friendlyError(text), text);
  }
});
