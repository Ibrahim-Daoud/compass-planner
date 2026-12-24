import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as K from '../../web/js/alertskit.js';

const win = (over = {}) => ({ enabled: true, available: true, shortcut: true, active: true, last: null, message: '', ...over });

test('startupView: the four states, and what the button does', () => {
  assert.deepEqual(K.startupView({ state: 'off' }).action, 'on');
  assert.equal(K.startupView({ state: 'off' }).actionLabel, 'Turn on');
  const on = K.startupView({ state: 'on' });
  assert.deepEqual([on.chip, on.action, on.actionLabel], ['On', 'off', 'Turn off']);
  assert.equal(on.tone, 'success');
  const dis = K.startupView({ state: 'disabled' });
  assert.equal(dis.chip, 'Disabled in Task Manager');
  assert.equal(dis.tone, 'warn');
  assert.match(dis.text, /Task Manager/);
  assert.equal(dis.action, 'off');
  const un = K.startupView({ state: 'unavailable', message: 'This needs Windows.' });
  assert.equal(un.action, null);
  assert.equal(un.text, 'This needs Windows.');
  assert.equal(K.startupView(undefined).state, 'unavailable');
});

test('windowsView: off, on, missing shortcut, a failed toast, unavailable', () => {
  assert.equal(K.windowsView(win({ enabled: false, shortcut: false })).state, 'off');
  assert.equal(K.windowsView(win({ enabled: false, shortcut: false })).action, 'on');
  const on = K.windowsView(win());
  assert.deepEqual([on.state, on.chip, on.action], ['on', 'On', 'off']);
  const gone = K.windowsView(win({ shortcut: false }));
  assert.equal(gone.state, 'attention');
  assert.match(gone.text, /Start Menu/);
  const bad = K.windowsView(win({ last: { ok: false, why: 'no toast' } }));
  assert.equal(bad.state, 'attention');
  assert.match(bad.text, /no toast/);
  assert.match(bad.text, /inside Compass/);
  assert.equal(K.windowsView(win({ last: { ok: true, why: '' } })).state, 'on');
  const un = K.windowsView({ available: false, message: 'This needs Windows.' });
  assert.deepEqual([un.state, un.action], ['unavailable', null]);
  assert.equal(K.windowsView(null).state, 'unavailable');
});

test('statusLine and statusTone say the same thing as the two rows', () => {
  const both = { windows: win(), startup: { state: 'on' } };
  assert.equal(K.statusLine(both), 'Windows notifications are on. Compass starts with Windows.');
  assert.equal(K.statusTone(both), 'success');
  const off = { windows: win({ enabled: false, shortcut: false }), startup: { state: 'off' } };
  assert.equal(K.statusLine(off), 'Windows notifications are off. Compass does not start with Windows.');
  assert.equal(K.statusTone(off), 'neutral');
  const dis = { windows: win(), startup: { state: 'disabled' } };
  assert.equal(K.statusLine(dis), 'Windows notifications are on. Disabled in Task Manager, so Compass does not start with Windows.');
  assert.equal(K.statusTone(dis), 'warn');
  const attn = { windows: win({ last: { ok: false, why: 'x' } }), startup: { state: 'on' } };
  assert.match(K.statusLine(attn), /need attention/);
  assert.equal(K.statusTone(attn), 'warn');
  assert.equal(K.statusLine({}), 'Windows alerts are not available here.');
});

test('recentLine: shown, waiting, failed', () => {
  assert.equal(K.recentLine({ title: 'SW 612 Quiz 3 is tomorrow at 13:00', shown_at: '2026-10-20T13:00', result: 'shown' }),
    'SW 612 Quiz 3 is tomorrow at 13:00: Shown Tue 20 Oct, 13:00');
  assert.equal(K.recentLine({ title: 'New quiz', shown_at: null, result: null }), 'New quiz: Waiting to be shown');
  assert.equal(K.recentLine({ title: 'New quiz', shown_at: '2026-10-20T13:00', result: 'failed: nope' }), 'New quiz: Windows did not show it');
  assert.match(K.recentLine({ title: '', shown_at: '2026-10-20T13:00', result: 'shown' }), /^Shown /);
});

test('runwayOffer: nothing to plan, one, several', () => {
  assert.equal(K.runwayOffer({ count: 0, items: [] }), null);
  assert.equal(K.runwayOffer(undefined), null);
  const one = K.runwayOffer({ count: 1, items: [{ sessions: 4 }] });
  assert.match(one.text, /^1 upcoming exam or quiz has no study sessions yet/);
  assert.match(one.text, /up to 4 sessions/);
  const many = K.runwayOffer({ count: 3, items: [{ sessions: 5 }, { sessions: 2 }, { sessions: 4 }] });
  assert.match(many.text, /^3 upcoming exams and quizzes have no study sessions yet/);
  assert.match(many.text, /up to 11 sessions/);
  assert.equal(many.label, 'Plan study sessions for upcoming exams');
});

test('runwayResult: planned, nothing, and not everything fitted', () => {
  assert.deepEqual(K.runwayResult({ count: 0 }), { tone: 'info', text: 'Nothing needed planning.' });
  assert.deepEqual(K.runwayResult({ count: 2, sessions: 6, items: [{ title: 'A', planned: 4, wanted: 4 }, { title: 'B', planned: 2, wanted: 2 }] }),
    { tone: 'success', text: 'Planned 6 study sessions for 2 exams.' });
  const short = K.runwayResult({ count: 1, sessions: 1, items: [{ title: 'SW 612 Midterm', planned: 1, wanted: 4 }] });
  assert.equal(short.tone, 'warn');
  assert.match(short.text, /Planned 1 study session for 1 exam\./);
  assert.match(short.text, /SW 612 Midterm \(1 of 4\)/);
});

test('serverCovers: the browser skips assessment reminders only while the server is really showing them', () => {
  const quiz = { raw: { source: 'assessment', type: 'quiz', ref_id: 3 } };
  const other = { raw: { source: 'assessment', type: 'default', ref_id: 4 } };
  const lecture = { raw: { source: 'event', type: 'attendance' } };
  const task = { raw: { source: 'task' } };
  assert.equal(K.serverCovers(quiz, win()), true);
  assert.equal(K.serverCovers(lecture, win()), false);
  assert.equal(K.serverCovers(task, win()), false);
  assert.equal(K.serverCovers(quiz, win({ active: false })), false);
  assert.equal(K.serverCovers(quiz, null), false);
  assert.equal(K.serverCovers(other, win()), false);
  assert.equal(K.serverCovers({ source: 'assessment', type: 'exam' }, win()), true);
});

test('the explanation says where to disable it', () => {
  const text = K.WHERE_TO_DISABLE.join(' ');
  assert.match(text, /Task Manager/);
  assert.match(text, /Startup apps/);
  assert.match(text, /Notifications/);
  assert.match(K.NOTIFICATION_NOTE, /even when no browser tab is open/);
  assert.match(K.RUNWAY_NOTE, /5 for a final, 4 for a midterm or exam, 2 for a quiz/);
});

test('the switches take their names from the computer, or the Windows ones', () => {
  assert.deepEqual(K.hostLabels(null), { notifications: 'Windows notifications', startup: 'Start with Windows' });
  const host = { os: 'linux', labels: { notifications: 'Notifications', startup: 'Start at login' } };
  assert.deepEqual(K.hostLabels({ host }), host.labels);
  assert.equal(K.statusLine({ host, windows: { available: true, enabled: false } }), 'Notifications are off.');
  assert.equal(K.statusLine({ host }), 'Alerts are not available here.');
});

const MAC = { os: 'macos', labels: { notifications: 'Notifications', startup: 'Start at login' }, can: { notifications: true, startup: true } };
const NOT_ON_A_MAC = /Windows|Task Manager|Start Menu/;

test('on a Mac nothing speaks of Windows', () => {
  const views = [
    K.startupView({ state: 'on' }, MAC), K.startupView({ state: 'off' }, MAC), K.startupView({ state: 'unavailable' }, MAC),
    K.windowsView(win(), MAC), K.windowsView(win({ enabled: false }), MAC), K.windowsView({ available: false }, MAC),
    K.windowsView(win({ last: { ok: false, why: 'no toast' } }), MAC),
  ];
  const said = [
    ...views.map((v) => v.text),
    K.statusLine({ host: MAC, windows: win(), startup: { state: 'on' } }),
    K.statusLine({ host: MAC, windows: win(), startup: { state: 'off' } }),
    K.recentLine({ title: 'New quiz', result: 'failed: nope' }, MAC),
    K.testResult({ ok: true }, MAC).text, K.testResult({ ok: false, why: 'x' }, MAC).text,
    K.startupDone(true, MAC), K.startupDone(false, MAC),
    ...K.whereToDisable(MAC),
  ];
  for (const text of said) assert.doesNotMatch(text, NOT_ON_A_MAC);
  assert.match(K.windowsView(win(), MAC).text, /macOS notifications/);
  assert.doesNotMatch(K.windowsView(win(), MAC).text, /Clicking/); // a click does not open Compass there
  assert.equal(K.statusLine({ host: MAC, windows: win(), startup: { state: 'on' } }), 'Notifications are on. Compass starts at login.');
  assert.match(K.recentLine({ title: 'New quiz', result: 'failed: nope' }, MAC), /macOS did not show it/);
  assert.match(K.whereToDisable(MAC).join(' '), /Script Editor/);
});

test('the server message still explains why a switch is not available', () => {
  const message = 'Start at login needs the Compass app. This copy runs from its source files.';
  assert.equal(K.startupView({ state: 'unavailable', message }, MAC).text, message);
});

test('the test button, the startup toast and the switching-off advice on Windows and Linux', () => {
  assert.deepEqual(K.testResult({ ok: false, why: '' }), { tone: 'danger', text: 'Windows did not show it: no reason given.' });
  assert.match(K.testResult({ ok: true }).text, /Windows Focus or Do not disturb/);
  assert.equal(K.testResult({ ok: true }).tone, 'info');
  assert.equal(K.startupDone(true), 'Compass will start with Windows.');
  assert.equal(K.startupDone(false), 'Compass will not start with Windows.');
  assert.deepEqual(K.whereToDisable(null), K.WHERE_TO_DISABLE);
  const linux = { os: 'linux', labels: MAC.labels, can: { notifications: false, startup: false } };
  assert.deepEqual(K.whereToDisable(linux), []);
});

test('the study sessions row: always for a student, otherwise only once there is an exam to plan for', () => {
  assert.equal(K.showRunwayRow('student', null), true);
  for (const role of ['instructor', 'other']) {
    assert.equal(K.showRunwayRow(role, null), false);
    assert.equal(K.showRunwayRow(role, { count: 1 }), true);
  }
});
