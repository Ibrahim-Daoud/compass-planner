import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as M from '../../web/js/moodlekit.js';

const LINK = 'moodlemobile://token=YWJjZGVmOjo6MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=';

test('extractLink finds the link in whatever was pasted', () => {
  assert.equal(M.extractLink(LINK), LINK);
  assert.equal(M.extractLink(`  ${LINK}\n`), LINK);
  assert.equal(M.extractLink(`Location: ${LINK}`), LINK);
  assert.equal(M.extractLink(`"${LINK}"`), LINK);
  assert.equal(M.extractLink('MOODLEMOBILE://token=QUJD'), 'MOODLEMOBILE://token=QUJD');
  assert.equal(M.extractLink('moodlemobile://token=a%3D'), 'moodlemobile://token=a%3D');
  assert.equal(M.extractLink('https://moodle.example.edu/'), '');
  assert.equal(M.extractLink('moodlemobile://token='), '');
  assert.equal(M.extractLink(''), '');
  assert.equal(M.extractLink(null), '');
  assert.equal(M.extractLink(undefined), '');
});

test('pasteProblem says what is wrong or returns empty', () => {
  assert.match(M.pasteProblem(''), /Paste the link/);
  assert.match(M.pasteProblem('   '), /Paste the link/);
  assert.match(M.pasteProblem('hello'), /moodlemobile:\/\/token=/);
  assert.equal(M.pasteProblem(LINK), '');
  assert.equal(M.pasteProblem(`Location: ${LINK}`), '');
});

test('looksLikeCalendarUrl', () => {
  const good = 'https://moodle.example.edu/calendar/export_execute.php?userid=1&authtoken=abc&preset_what=all';
  assert.ok(M.looksLikeCalendarUrl(good));
  assert.ok(M.looksLikeCalendarUrl(`  "${good}"  `));
  assert.ok(!M.looksLikeCalendarUrl('http://moodle.example.edu/calendar/export_execute.php?authtoken=a'));
  assert.ok(!M.looksLikeCalendarUrl('https://moodle.example.edu/calendar/export_execute.php?userid=1'));
  assert.ok(!M.looksLikeCalendarUrl('https://moodle.example.edu/other?authtoken=a'));
  assert.ok(!M.looksLikeCalendarUrl(''));
  assert.ok(!M.looksLikeCalendarUrl(null));
});

test('statusView: the three states', () => {
  const off = M.statusView({ available: false, message: 'Switched off.', connected: false });
  assert.equal(off.state, 'unavailable');
  assert.equal(off.detail, 'Switched off.');
  assert.equal(off.tone, 'warn');
  assert.match(M.statusView({ available: false }).detail, /no secure place/);

  const on = M.statusView({ available: true, connected: true, user: 'Test Student', userid: 4242, connected_at: '2026-10-18T09:00' });
  assert.equal(on.state, 'connected');
  assert.equal(on.headline, 'Connected as Test Student (user 4242).');
  assert.equal(on.detail, "Connected Sun 18 Oct, 09:00. The key is kept on this computer, not in Compass's database.");
  assert.equal(on.tone, 'success');

  const none = M.statusView({ available: true, connected: false });
  assert.equal(none.state, 'disconnected');
  assert.equal(none.chip, 'Not connected');
  assert.equal(M.statusView(null).state, 'disconnected');
  assert.match(M.statusView({ available: true, connected: true }).detail, /^The key is kept/);
});

test('connectedLine copes with missing details', () => {
  assert.equal(M.connectedLine({ user: 'A B', userid: 3 }), 'Connected as A B (user 3).');
  assert.equal(M.connectedLine({ user: 'A B' }), 'Connected as A B.');
  assert.equal(M.connectedLine({}), 'Connected to Moodle.');
  assert.equal(M.connectedLine(null), 'Connected to Moodle.');
});

test('fallbackLine', () => {
  assert.match(M.fallbackLine({ fallback_ics: true }), /saved/);
  assert.match(M.fallbackLine({ fallback_ics: false }), /No calendar link/);
  assert.match(M.fallbackLine(null), /No calendar link/);
});

test('the steps mention the things the user has to do', () => {
  const text = M.CONNECT_STEPS.join(' ');
  for (const word of ['Open Moodle', 'F12', 'Network', 'Preserve log', 'launch.php', 'Location', 'Connect']) {
    assert.ok(text.includes(word), word);
  }
  assert.equal(M.CONNECT_STEPS.length, 4);
});

test('moodlekit: handlerView covers off, on, stale, another app and non-Windows', () => {
  assert.equal(M.handlerView(null).state, 'unavailable');
  assert.equal(M.handlerView({ available: false }).action, null);
  const off = M.handlerView({ available: true, on: false, current: false, other_app: false });
  assert.deepEqual([off.state, off.action, off.actionLabel], ['off', 'setup', 'Set up']);
  const on = M.handlerView({ available: true, on: true, current: true, other_app: false });
  assert.deepEqual([on.state, on.action, on.actionLabel], ['on', 'remove', 'Turn off']);
  const stale = M.handlerView({ available: true, on: true, current: false, other_app: false });
  assert.deepEqual([stale.state, stale.action, stale.actionLabel], ['stale', 'setup', 'Repair']);
  const other = M.handlerView({ available: true, on: false, current: false, other_app: true });
  assert.deepEqual([other.state, other.action], ['other', null]);
  assert.match(other.text, /another app/i);
});

test('moodlekit: connectedSince only fires on a new connection', () => {
  assert.equal(M.connectedSince({ connected: true, connected_at: '2026-10-17T00:40' }, null), true);
  assert.equal(M.connectedSince({ connected: true, connected_at: '2026-10-17T00:40' }, '2026-10-17T00:40'), false);
  assert.equal(M.connectedSince({ connected: true, connected_at: '2026-10-17T00:41' }, '2026-10-17T00:40'), true);
  assert.equal(M.connectedSince({ connected: false, connected_at: null }, null), false);
  assert.equal(M.connectedSince(null, null), false);
  assert.equal(M.ONE_CLICK_STEPS.length, 3);
});

// ---- checking Moodle (step 5)
test('lastCheckLine and pendingLine', () => {
  assert.equal(M.lastCheckLine({ last_check: null }), 'Not checked yet.');
  assert.equal(M.lastCheckLine(null), 'Not checked yet.');
  assert.match(M.lastCheckLine({ last_check: '2026-10-17T15:00' }), /^Last checked .*15:00\.$/);
  assert.equal(M.pendingLine({ pending: {} }), '');
  assert.equal(M.pendingLine(null), '');
  assert.equal(M.pendingLine({ pending: { new: 1, all: 1 } }), '1 update is waiting for you.');
  assert.equal(M.pendingLine({ pending: { new: 3, all: 4 } }), '4 updates are waiting for you.');
});

test('attendance is not synced and the line says so', () => {
  assert.equal(M.ATTENDANCE_NOTE, "Attendance isn't available through Moodle's app service; Compass keeps your own marks.");
});

test('course mapping helpers: value, body, options, state', () => {
  const courses = [{ id: 1, code: 'SW 612' }, { id: 2, code: 'SW 612 L' }, { id: 3, code: 'OLD 101', archived: 1 }];
  assert.deepEqual(M.mappingOptions(courses).map((o) => o.value), ['', 'ignore', '1', '2']);
  const combined = { course_ids: [1, 2], codes: ['EC 605', 'EC 605 L'], ignored: false };
  assert.deepEqual(M.mappingOptions(courses, combined).map((o) => o.value), ['keep', '', 'ignore', '1', '2']);
  assert.equal(M.mappingOptions(courses, combined)[0].label, 'EC 605 + EC 605 L');
  assert.equal(M.mappingValue(combined), 'keep');
  assert.equal(M.mappingBody('keep'), null);                 // the combined mapping is shown, and choosing it again saves nothing
  assert.equal(M.mappingValue({ ignored: true, course_ids: [] }), 'ignore');
  assert.equal(M.mappingValue({ ignored: false, course_ids: [2] }), '2');
  assert.equal(M.mappingValue({ ignored: false, course_ids: [] }), '');
  assert.deepEqual(M.mappingBody('ignore'), { course_ids: [], ignored: true });
  assert.deepEqual(M.mappingBody(''), { course_ids: [], ignored: false });
  assert.deepEqual(M.mappingBody('2'), { course_ids: [2], ignored: false });
  const list = [{ state: 'mapped', codes: ['EC 605', 'EC 605 L'] }, { state: 'unmapped' }, { state: 'ignored' }];
  assert.deepEqual(M.unmapped(list), [{ state: 'unmapped' }]);
  assert.deepEqual(M.courseStateView(list[0]), { text: 'EC 605 + EC 605 L', tone: 'success' });
  assert.deepEqual(M.courseStateView(list[1]), { text: 'Not linked', tone: 'warn' });
  assert.deepEqual(M.courseStateView(list[2]), { text: 'Ignored', tone: 'neutral' });
});

test('statusView tells the user to reconnect after the address changed', () => {
  const v = M.statusView({ available: true, connected: false, needs_reconnect: true });
  assert.equal(v.state, 'disconnected');
  assert.match(v.detail, /Connect Moodle again/);
});
