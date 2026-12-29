import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createStore, currentDay } from '../../web/js/store.js';
import { scoreTask, urgency, whenPhrase } from '../../web/js/scoring.js';
import { layoutOverlaps } from '../../web/js/overlap.js';
import { prayerPatch, prayerShown } from '../../web/js/modulekit.js';

test('store: set emits, on/off, signal cleanup, wildcard', () => {
  const s = createStore();
  const seen = [];
  const off = s.on('tasks', (d) => seen.push(['tasks', d]));
  s.on('*', (d, topic) => seen.push(['*', topic]));
  s.emit('tasks', 1);
  off();
  s.emit('tasks', 2);
  assert.deepEqual(seen, [['tasks', 1], ['*', 'tasks'], ['*', 'tasks']]);

  const ac = new AbortController();
  let n = 0;
  s.on('events', () => { n += 1; }, { signal: ac.signal });
  s.emit('events');
  ac.abort();
  s.emit('events');
  assert.equal(n, 1);
});

test('store: a throwing listener does not stop the others', () => {
  const s = createStore();
  let ok = false;
  const err = console.error;
  console.error = () => {};
  s.on('x', () => { throw new Error('boom'); });
  s.on('x', () => { ok = true; });
  s.emit('x');
  console.error = err;
  assert.ok(ok);
});

test('store: settings, courses and lookups', () => {
  const s = createStore();
  s.update({
    settings: { block_min: 25, theme: null },
    courses: [{ id: 1, code: 'SW 614' }, { id: 2, code: 'OLD', archived: 1 }],
    people: [{ id: 7, name: 'Priya' }],
  });
  assert.equal(s.setting('block_min', 10), 25);
  assert.equal(s.setting('theme', 'auto'), 'auto');
  assert.equal(s.setting('missing', 3), 3);
  assert.equal(s.courses().length, 1);
  assert.equal(s.courses({ includeArchived: true }).length, 2);
  assert.equal(s.courseById('1').code, 'SW 614');
  assert.equal(s.courseById(null), null);
  assert.equal(s.personById(7).name, 'Priya');
});

test('currentDay is the logical day, rolling over at sleep time like the server', () => {
  const late = { sleep_time: '00:30', wake_time: '08:00' };
  assert.equal(currentDay('2026-10-17T00:10', late), '2026-10-16');
  assert.equal(currentDay('2026-10-17T00:30', late), '2026-10-17');
  assert.equal(currentDay('2026-10-17T09:00', late), '2026-10-17');
  const early = { sleep_time: '23:00', wake_time: '07:00' };
  assert.equal(currentDay('2026-10-17T00:10', early), '2026-10-17');
  // Defaults (23:30 / 07:30) when settings are missing.
  assert.equal(currentDay('2026-10-17T00:10', {}), '2026-10-17');
  assert.equal(currentDay('2026-10-17T23:45', {}), '2026-10-17');
});

test('currentDay reads sleep and wake from the app store by default', async () => {
  const { store } = await import('../../web/js/store.js');
  const before = store.get('settings');
  try {
    store.set('settings', { sleep_time: '02:00', wake_time: '09:00' });
    assert.equal(currentDay('2026-10-17T01:30'), '2026-10-16');
    store.set('settings', { sleep_time: '23:30', wake_time: '07:00' });
    assert.equal(currentDay('2026-10-17T01:30'), '2026-10-17');
  } finally {
    store.set('settings', before);
  }
});

test('views and helpers get "today" only from currentDay()', async () => {
  const { readdirSync, readFileSync } = await import('node:fs');
  const { join, dirname } = await import('node:path');
  const { fileURLToPath } = await import('node:url');
  const js = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'web', 'js');
  const files = ['app.js', 'taskkit.js', ...readdirSync(join(js, 'views')).map((f) => join('views', f))];
  for (const f of files) {
    const src = readFileSync(join(js, f), 'utf8');
    assert.ok(!/todayStr\(/.test(src), `${f} uses todayStr(); use currentDay() from store.js`);
  }
});

test('scoring mirrors engine.score_task', () => {
  const now = '2026-10-16T08:00';
  const a = scoreTask({ category: 'academic', consequence: 5, due: '2026-10-17T04:00' }, now);
  assert.equal(a.score, Math.round(100 * (0.45 + 0.55 * 0.95) * 10) / 10); // 97.2 (float), as in Python
  assert.deepEqual(a.reasons, ['Due in 20 h', 'Threatens passing or eligibility']);

  const risky = scoreTask({ category: 'academic', consequence: 4, due: null, course_id: 3 }, now,
    { riskByCourse: { 3: 'critical' }, courseCode: { 3: 'SW 614' } });
  assert.equal(risky.score, Math.round(100 * (0.45 * 0.8 + 0.55 * 0.25) * 1.5 * 10) / 10);
  assert.deepEqual(risky.reasons, ['No due date', 'Graded work', 'Course at risk: SW 614']);

  const opt = scoreTask({ category: 'career', consequence: 2, optional: 1, due: '2026-12-30' }, now);
  assert.equal(opt.score, Math.round(100 * 0.35 * (0.45 * 0.4 + 0.55 * 0.2) * 0.6 * 10) / 10);
  assert.ok(opt.reasons.includes('Optional'));

  const club = scoreTask({ category: 'club', consequence: 3, due: '2026-10-15T10:00' }, now);
  assert.deepEqual(club.reasons, ['Overdue', 'Promised to someone', 'Club commitment']);
});

test('scoring mirrors the weekly-target nudge (x1.1, not for optional tasks)', () => {
  const now = '2026-10-21T10:00';
  const nudges = { club: 'Weekly target: 0 of 2-3 club blocks so far' };
  const task = { category: 'club', consequence: 3, due: null };
  const plain = scoreTask(task, now);
  const nudged = scoreTask(task, now, { nudges });
  assert.equal(nudged.score, Math.round(100 * 0.65 * (0.45 * 0.6 + 0.55 * 0.25) * 1.1 * 10) / 10);
  assert.ok(nudged.score > plain.score);
  assert.deepEqual(nudged.reasons, ['No due date', 'Promised to someone', 'Club commitment', nudges.club]);
  const opt = scoreTask({ ...task, optional: 1 }, now, { nudges });
  assert.ok(!opt.reasons.includes(nudges.club));
  const other = scoreTask({ category: 'research', consequence: 3 }, now, { nudges });
  assert.ok(!other.reasons.includes(nudges.club));
});

test('urgency bands and when phrase', () => {
  const now = '2026-10-16T08:00';
  assert.equal(urgency('2026-10-16T08:30', now).value, 0.95);
  assert.equal(urgency('2026-10-18T08:00', now).value, 0.8);
  assert.equal(urgency('2026-10-22T08:00', now).value, 0.55);
  assert.equal(urgency('2026-10-29T08:00', now).value, 0.35);
  assert.equal(urgency('2026-11-29T08:00', now).value, 0.2);
  assert.equal(urgency('2026-10-16', now).value, 0.95); // date-only = 23:59
  assert.equal(whenPhrase(0.5), 'within the hour');
  assert.equal(whenPhrase(72), 'in 3 days');
});

test('layoutOverlaps puts overlapping items side by side', () => {
  const out = layoutOverlaps([
    { id: 'a', top: 0, bottom: 60 },
    { id: 'b', top: 30, bottom: 90 },
    { id: 'c', top: 60, bottom: 120 },
    { id: 'd', top: 200, bottom: 230 },
  ]);
  const by = Object.fromEntries(out.map((x) => [x.id, x]));
  assert.equal(by.a.col, 0);
  assert.equal(by.b.col, 1);
  assert.equal(by.c.col, 0); // reuses column 0 once a has ended
  assert.equal(by.a.cols, 2);
  assert.equal(by.c.cols, 2);
  assert.equal(by.d.cols, 1);
  assert.deepEqual(out.map((x) => x.id), ['a', 'b', 'c', 'd']); // input order kept
});

test('prayer times: the module switch also turns the daily blocks on and off', () => {
  const settings = (prayer, blocks) => ({ modules: { club: false, career: false, research: false, prayer }, prayer_blocks: blocks });
  const next = (prayer) => ({ club: false, career: false, research: false, prayer });
  assert.deepEqual(prayerPatch(settings(false, false), next(true)), { modules: next(true), prayer_blocks: true });
  assert.deepEqual(prayerPatch(settings(true, true), next(false)), { modules: next(false), prayer_blocks: false });
  // Nothing flipped: the blocks setting is the user's own and is left alone.
  assert.deepEqual(prayerPatch(settings(true, false), next(true)), { modules: next(true) });
  assert.deepEqual(prayerPatch(settings(false, true), next(false)), { modules: next(false) });
  assert.equal(prayerShown(settings(false, false)), false);
  assert.equal(prayerShown(settings(true, false)), true);
  assert.equal(prayerShown(settings(false, true)), true);      // switched on before the module existed
});

test('days ahead in an urgency reason are calendar days, like the countdown', () => {
  assert.equal(urgency('2027-01-14T23:59', '2026-12-30T01:30').reason, 'Due in 15 days');
});
