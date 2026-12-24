import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as K from '../../web/js/inboundkit.js';

const exam = (over = {}) => ({
  assessment_id: 7, title: 'SW 612 Quiz 3', course_code: 'SW 612', type: 'quiz', due: '2026-10-19T13:00',
  quote: 'Quiz 3 is now on Monday 19 October at 1 pm.', source: 'announcement', log_id: 12, ...over,
});
const proposal = (over = {}) => ({
  log_id: 13, kind: 'email', title: 'SW 614 midterm', from: 'A Classmate', date: '2026-10-17T10:00',
  excerpt: 'The midterm moved', count: 2, ...over,
});

test('isVisible: only when something was found or is waiting', () => {
  assert.equal(K.isVisible(null), false);
  assert.equal(K.isVisible({ unconfirmed: [], proposals: [] }), false);
  assert.equal(K.isVisible({ unconfirmed: [exam()], proposals: [] }), true);
  assert.equal(K.isVisible({ unconfirmed: [], proposals: [proposal()] }), true);
});

test('sourceLine names where it came from', () => {
  assert.equal(K.sourceLine('announcement'), 'From an announcement');
  assert.equal(K.sourceLine('email'), 'From an email');
  assert.equal(K.sourceLine('tell'), 'From pasted text');
  assert.equal(K.sourceLine(null), 'Found by Compass');
});

test('shortQuote keeps a short sentence and cuts a long one', () => {
  assert.equal(K.shortQuote('  A   short one. '), 'A short one.');
  const long = K.shortQuote('word '.repeat(100), 40);
  assert.ok(long.length <= 40 && long.endsWith('…'));
  assert.equal(K.shortQuote(null), '');
});

test('unconfirmedView: title, course, quote and whether it can be taken out', () => {
  const v = K.unconfirmedView(exam());
  assert.equal(v.id, 7);
  assert.equal(v.course, 'SW 612');
  assert.equal(v.from, 'From an announcement');
  assert.equal(v.quote, 'Quiz 3 is now on Monday 19 October at 1 pm.');
  assert.equal(v.canUndo, true);
  assert.ok(v.when.includes('19') || v.when.length > 0);
  assert.equal(K.unconfirmedView(exam({ log_id: null })).canUndo, false);
});

test('proposalView: a headline, where it is from and how many changes', () => {
  const v = K.proposalView(proposal());
  assert.equal(v.headline, 'SW 614 midterm');
  assert.equal(v.from, 'From an email · A Classmate');
  assert.equal(v.count, '2 possible changes');
  assert.equal(K.proposalView(proposal({ count: 1, title: '' })).headline, 'An email');
  assert.equal(K.proposalView(proposal({ count: 1 })).count, '1 possible change');
});

test('headline counts both kinds', () => {
  assert.equal(K.headline({ unconfirmed: [exam()], proposals: [] }), '1 exam to confirm');
  assert.equal(K.headline({ unconfirmed: [exam(), exam()], proposals: [proposal()] }), '2 exams to confirm · 1 message to review');
  assert.equal(K.headline(null), '');
});

test('confirmPatch is the one field the confirm tap sends', () => {
  assert.deepEqual(K.confirmPatch(), { confirmed: 1 });
});

test('statusView: ready, trouble and not tried yet', () => {
  assert.equal(K.statusView(null).tone, 'neutral');
  assert.equal(K.statusView({ outlook: 'ready' }).tone, 'success');
  assert.equal(K.statusView({ outlook: 'unknown' }).text, 'Not checked yet.');
  const blocked = K.statusView({ outlook: 'blocked', message: 'Outlook asked for permission; nothing was read.' });
  assert.deepEqual(blocked, { tone: 'warn', text: 'Outlook asked for permission; nothing was read.' });
  assert.equal(K.statusView({ outlook: 'not_installed' }).tone, 'warn');
});

test('lastLine says what the last check did', () => {
  assert.equal(K.lastLine(null), 'Not checked yet.');
  assert.equal(K.lastLine({ last_check: null }), 'Not checked yet.');
  const line = K.lastLine({ last_check: '2026-10-17T15:00', last_outcome: 'ok', read: 4, added: 1, proposals: 2 });
  assert.ok(line.startsWith('Last checked'));
  assert.ok(line.endsWith('read 4, added 1, 2 to review.'));
  assert.ok(!K.lastLine({ last_check: '2026-10-17T15:00', last_outcome: 'blocked' }).includes('read'));
});

test('setup steps never tell the user to touch the new Outlook toggle', () => {
  assert.ok(K.SETUP_STEPS.length >= 3);
  assert.ok(K.SETUP_STEPS[0].includes('Do not press'));
  assert.equal(K.isOn({ enabled: true }), true);
  assert.equal(K.isOn(null), false);
});

// ---- Design step 10 review
test('statusView: a read that failed (timeout, error, catching up) is not shown as ready', () => {
  for (const outcome of ['timeout', 'error', 'catching_up']) {
    const v = K.statusView({ outlook: 'ready', last_outcome: outcome, message: 'Outlook took too long.' });
    assert.equal(v.tone, 'warn', outcome);
    assert.equal(v.text, 'Outlook took too long.');
  }
  assert.equal(K.statusView({ outlook: 'ready', last_outcome: 'ok', message: '' }).tone, 'success');
});

// ---- Moves and postponements (19 Oct)
test('unconfirmedView: a moved or postponed exam says so, and Undo puts the old date back', () => {
  const base = { assessment_id: 3, title: 'SW 612 Quiz 3', due: '2026-10-26T13:00', source: 'announcement', log_id: 9 };
  const added = K.unconfirmedView({ ...base, change: 'added' });
  assert.equal(added.badge, 'Not confirmed');
  assert.equal(added.undoLabel, 'Not an exam');
  const moved = K.unconfirmedView({ ...base, change: 'moved' });
  assert.equal(moved.badge, 'Moved');
  assert.equal(moved.undoLabel, 'Keep the old date');
  const postponed = K.unconfirmedView({ ...base, change: 'postponed' });
  assert.equal(postponed.badge, 'Postponed, date to come');
  assert.equal(postponed.confirmLabel, 'OK');
  assert.equal(added.confirmLabel, 'Confirm');
  assert.equal(added.canConfirm, true);
  assert.equal(postponed.undoLabel, 'Not postponed');
  assert.equal(K.unconfirmedView({ ...base, change: null }).undoLabel, 'Not an exam');
});

test('removedMessage: Undo of a move or a postponement says what came back', () => {
  assert.equal(K.removedMessage('Quiz 3'), 'Took Quiz 3 out.');
  assert.equal(K.removedMessage('Quiz 3', 'moved'), 'Quiz 3 is back on its old date.');
  assert.equal(K.removedMessage('Quiz 3', 'postponed'), 'Quiz 3 is no longer marked postponed.');
});

// ---- D18 (24 Oct): moves to an explicit date end confirmed; Undo stays in "recent"
test('recentView: an exam moved by itself has Undo and nothing to confirm', () => {
  const v = K.recentView(exam({ log_id: 21, change: 'moved' }));
  assert.equal(v.badge, 'Moved by Compass');
  assert.equal(v.canConfirm, false);
  assert.equal(v.canUndo, true);
  assert.equal(v.undoLabel, 'Keep the old date');
});

test('isVisible and headline count the recent moves', () => {
  const data = { unconfirmed: [], recent: [exam({ change: 'moved' })], proposals: [] };
  assert.equal(K.isVisible(data), true);
  assert.equal(K.headline(data), '1 exam moved for you');
  assert.equal(K.headline({ unconfirmed: [exam()], recent: [exam(), exam()], proposals: [proposal()] }),
    '1 exam to confirm · 2 exams moved for you · 1 message to review');
  assert.equal(K.isVisible({ unconfirmed: [], proposals: [] }), false);
});

test('the email switch says 30 minutes', () => {
  assert.ok(K.SETUP_STEPS.some((s) => s.includes('every 30 minutes')));
});
