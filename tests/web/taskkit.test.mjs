import { test } from 'node:test';
import assert from 'node:assert/strict';
import { completionToast } from '../../web/js/taskkit.js';

test('completionToast: Done offers Undo, which reopens the completed task', async () => {
  const done = { id: 4, title: 'Read chapter 8', status: 'done' };
  const reopened = [];
  const [line, opts] = completionToast(done, async (t) => reopened.push(t));
  assert.match(line, /^Done\./);
  assert.equal(opts.action.label, 'Undo');
  await opts.action.onClick();
  assert.deepEqual(reopened, [done]);
});

test('completionToast: a weekly task says its next copy is ready', () => {
  const [line] = completionToast({ id: 1, recur: 'weekly' }, async () => {});
  assert.match(line, /Next week's copy is ready\.$/);
});
