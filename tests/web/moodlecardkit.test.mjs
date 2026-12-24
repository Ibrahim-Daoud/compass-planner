import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as C from '../../web/js/moodlecardkit.js';
import * as K from '../../web/js/moodlediffkit.js';

const item = (title, due = '2026-10-25T23:59') => ({ assessment_id: 1, title, course_code: 'EC 605 L', type: 'lab_report', due });

const card = (over = {}) => ({
  visible: true, state: 'ok', via: 'key', last_check: '2026-10-17T15:00', message: '', run_id: 4,
  added: { log_id: 9, count: 2, items: [item('EC 605 L Lab 7'), item('SW 612 Quiz 5', '2026-10-26T13:00')], undo_available: true, run_id: 4 },
  review: { count: 3, run_id: 4, proposal_id: 10 },
  ...over,
});

test('isVisible: not connected, hidden and empty states draw no card', () => {
  assert.equal(C.isVisible(card()), true);
  assert.equal(C.isVisible(card({ visible: false })), false);
  assert.equal(C.isVisible(card({ state: 'off' })), false);
  assert.equal(C.isVisible(null), false);
  assert.equal(C.isVisible(undefined), false);
});

test('addedHeadline counts what Moodle added', () => {
  assert.equal(C.addedHeadline(card()), 'Added from Moodle: 2');
  assert.equal(C.addedHeadline(card({ added: null })), '');
  assert.equal(C.addedHeadline(null), '');
});

test('itemView gives the title and a calm due text', () => {
  assert.deepEqual(C.itemView(item('EC 605 L Lab 7')), { title: 'EC 605 L Lab 7', due: 'due Sun 25 Oct, 23:59' });
  assert.deepEqual(C.itemView({ title: 'No date', due: null }), { title: 'No date', due: '' });
  assert.deepEqual(C.itemView(null), { title: '', due: '' });
});

test('shownItems caps the list and counts the rest', () => {
  const many = card({ added: { log_id: 1, count: 9, items: Array.from({ length: 9 }, (_, i) => item(`Lab ${i}`)), undo_available: true } });
  const out = C.shownItems(many, 6);
  assert.equal(out.items.length, 6);
  assert.equal(out.more, 3);
  assert.deepEqual(C.shownItems(card({ added: null })), { items: [], more: 0 });
});

test('canUndo needs an available undo and a log id', () => {
  assert.equal(C.canUndo(card()), true);
  assert.equal(C.canUndo(card({ added: { log_id: 9, count: 1, items: [], undo_available: false } })), false);
  assert.equal(C.canUndo(card({ added: { log_id: null, count: 1, items: [], undo_available: true } })), false);
  assert.equal(C.canUndo(card({ added: null })), false);
});

test('reviewLine: singular, plural, none', () => {
  assert.equal(C.reviewLine(card()), '3 updates to review');
  assert.equal(C.reviewLine(card({ review: { count: 1, run_id: 4, proposal_id: 10 } })), '1 update to review');
  assert.equal(C.reviewLine(card({ review: null })), '');
});

test('lastCheckLine', () => {
  assert.equal(C.lastCheckLine(card()), 'Last checked Sat 17 Oct, 15:00');
  assert.equal(C.lastCheckLine(card({ last_check: null })), 'Not checked yet');
});

test('viaNote only speaks for the calendar link', () => {
  assert.equal(C.viaNote(card()), '');
  assert.match(C.viaNote(card({ via: 'ics' })), /only deadlines/);
});

test('problem: offline is calm, expired points to Settings, error shows the message', () => {
  assert.equal(C.problem(card()), null);
  const offline = C.problem(card({ state: 'offline' }));
  assert.match(offline.title, /Couldn't reach Moodle/);
  assert.equal(offline.action, null);
  const expired = C.problem(card({ state: 'expired' }));
  assert.equal(expired.action.label, 'Reconnect in Settings');
  assert.equal(expired.action.href, '#/settings?section=moodle');
  assert.equal(C.problem(card({ state: 'error', message: 'It stopped.' })).detail, 'It stopped.');
  assert.match(C.problem(card({ state: 'error', message: '' })).detail, /Nothing was changed/);
  assert.equal(C.problem(null), null);
});

test('no copy uses a special character or an em dash', () => {
  const all = [C.addedHeadline(card()), C.reviewLine(card()), C.lastCheckLine(card()), C.viaNote(card({ via: 'ics' })),
    ...['offline', 'expired', 'error'].map((s) => JSON.stringify(C.problem(card({ state: s }))))].join(' ');
  assert.doesNotMatch(all, /[—–×]/);
});

test('the dialog line for what a manual check added', () => {
  const run = { auto: { count: 2, items: [item('EC 605 L Lab 7'), item('SW 612 Quiz 5')], undone: false } };
  assert.equal(K.autoLine(run), 'Added 2 new deadlines from Moodle: EC 605 L Lab 7, SW 612 Quiz 5.');
  assert.equal(K.autoLine({ auto: { count: 1, items: [item('A')] } }), 'Added 1 new deadline from Moodle: A.');
  assert.match(K.autoLine({ auto: { count: 5, items: ['a', 'b', 'c', 'd', 'e'].map((t) => item(t)) } }), /: a, b, c and 2 more\.$/);
  assert.match(K.autoLine({ auto: { count: 2, items: [], undone: true } }), /then undone\.$/);
  assert.equal(K.autoLine({ auto: null }), '');
  assert.equal(K.autoLine(null), '');
  assert.equal(K.emptyLine(run), 'Nothing else to review.');
  assert.equal(K.emptyLine({}), 'Nothing new. Compass matches Moodle.');
});
