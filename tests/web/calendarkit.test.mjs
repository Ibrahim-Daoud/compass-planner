import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';
import * as K from '../../web/js/calendarkit.js';
import { layoutOverlaps } from '../../web/js/overlap.js';

// ------------------------------------------------------------------ contrast

test('contrast maths matches known WCAG values', () => {
  assert.equal(Math.round(K.contrast('#000000', '#ffffff')), 21);
  assert.equal(K.contrast('#777777', '#777777'), 1);
  assert.ok(K.contrast('#767676', '#ffffff') > 4.5); // the classic AA grey
  assert.ok(K.contrast('#777777', '#ffffff') < 4.5);
  assert.equal(K.mix('#000000', '#ffffff', 50), '#808080');
  assert.equal(K.mix('#ff0000', '#ffffff', 100), '#ff0000');
});

test('bestText picks the readable colour', () => {
  assert.equal(K.bestText('#ffffff'), '#1c1c1a');
  assert.equal(K.bestText('#102030'), '#ffffff');
  assert.equal(K.bestText('#f7e07a', ['#000000', '#ffffff']), '#000000');
});

const COURSE_COLORS = ['#6f8fb8', '#5f9c8f', '#7fb3a6', '#9a82b8', '#c28f6b', '#d6ad8a', '#b8798b', '#cf9aa8', '#a3a35f'];

test('the chosen tint keeps title and time text at 4.5:1 in both themes, for every course colour', () => {
  for (const hex of COURSE_COLORS.concat(['#ffff00', '#000000', '#ff00ff', '#00ffff', '#ffffff'])) {
    const pct = K.tintFor(hex);
    for (const theme of ['light', 'dark']) {
      const fill = K.mix(hex, K.THEMES[theme].surface, pct);
      assert.ok(K.contrast(K.THEMES[theme].text, fill) >= 4.5, `${hex} ${theme} title at ${pct}%`);
      assert.ok(K.contrast(K.THEMES[theme].text2, fill) >= 4.5, `${hex} ${theme} time at ${pct}%`);
    }
  }
});

test('every area colour passes at its tint, and the real course colours get a visible tint', () => {
  for (const area of K.AREAS) {
    const p = K.paletteFor({ source: 'event', category: area }, null);
    assert.equal(p.c, `var(--cat-${area})`);
    for (const theme of ['light', 'dark']) {
      const fill = K.mix(K.CATEGORY_HEX[theme][area], K.THEMES[theme].surface, p.tint);
      assert.ok(K.contrast(K.THEMES[theme].text2, fill) >= 4.5, `${area} ${theme} at ${p.tint}%`);
    }
    assert.ok(p.tint >= 8);
  }
  for (const hex of COURSE_COLORS) assert.ok(K.tintFor(hex) >= 14, `${hex} should still be visibly tinted`);
});

test('the contrast constants match the real tokens in app.css', () => {
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'web', 'css', 'app.css'), 'utf8');
  const root = css.slice(css.indexOf(':root {'), css.indexOf('@media (prefers-color-scheme: dark)'));
  const dark = css.slice(css.indexOf(':root[data-theme="dark"]'), css.indexOf('/* ---', css.indexOf(':root[data-theme="dark"]')));
  const token = (block, name) => new RegExp(`--${name}:\\s*(#[0-9a-fA-F]{6})`).exec(block)?.[1].toLowerCase();
  for (const [theme, block] of [['light', root], ['dark', dark]]) {
    assert.equal(token(block, 'surface'), K.THEMES[theme].surface, `${theme} surface`);
    assert.equal(token(block, 'text'), K.THEMES[theme].text, `${theme} text`);
    assert.equal(token(block, 'text-2'), K.THEMES[theme].text2, `${theme} text-2`);
    for (const area of K.AREAS) assert.equal(token(block, `cat-${area}`), K.CATEGORY_HEX[theme][area], `${theme} cat-${area}`);
  }
});

test('a course keeps its own colour; areas use their token; a job is not "personal"', () => {
  const course = { id: 4, code: 'SW 610', color: '#9a82b8' };
  const lecture = { source: 'event', course_id: 4, category: 'academic', kind: 'lecture', color: '#9a82b8' };
  const p = K.paletteFor(lecture, course);
  assert.equal(p.c, '#9a82b8');
  assert.equal(p.key, 'course:4');
  assert.equal(p.label, 'SW 610');
  assert.equal(K.paletteFor({ source: 'event', category: 'research', kind: 'work' }, null).key, 'area:research');
  assert.equal(K.paletteFor({ source: 'event', category: 'club', kind: 'meeting' }, null).key, 'area:club');
  assert.equal(K.paletteFor({ source: 'event', category: 'personal', kind: 'personal' }, null).key, 'area:personal');
  assert.equal(K.paletteFor({ source: 'event', category: 'personal', kind: 'work' }, null).key, 'area:career');
  assert.equal(K.paletteFor({ source: 'event', category: '', kind: 'event' }, null).key, 'area:personal');
  assert.equal(K.paletteFor({ source: 'block' }, null).c, 'var(--accent)');
  assert.deepEqual(K.paletteStyle({ c: '#123456', tint: 22 }), { '--c': '#123456', '--tint': '22%' });
});

test('legendFor lists only what is on screen', () => {
  const byId = (id) => ({ 4: { id: 4, code: 'SW 610', color: '#9a82b8' } }[id]);
  const items = [
    { source: 'event', course_id: 4, category: 'academic', color: '#9a82b8', confirmed: 1 },
    { source: 'event', category: 'research', confirmed: 0 },
    { source: 'event', category: 'research', confirmed: 1, skipped: 1, moved: 1 },
    { source: 'assessment', course_id: 4, color: '#9a82b8' },
  ];
  const lg = K.legendFor(items, byId);
  assert.deepEqual(lg.courses.map((c) => c.code), ['SW 610']);
  assert.deepEqual(lg.areas.map((a) => a.area), ['research']);
  assert.deepEqual(lg.flags, { tentative: true, skipped: true, deadline: true, task: false, block: false, moved: true });
});

// ------------------------------------------------------------------ overlap columns

test('layoutOverlaps numbers its clusters', () => {
  const out = layoutOverlaps([
    { id: 'a', top: 0, bottom: 60 }, { id: 'b', top: 30, bottom: 90 }, { id: 'c', top: 200, bottom: 230 },
  ]);
  const by = Object.fromEntries(out.map((x) => [x.id, x]));
  assert.equal(by.a.cluster, 0);
  assert.equal(by.b.cluster, 0);
  assert.equal(by.c.cluster, 1);
  assert.equal(by.c.cols, 1);
});

test('items that fit share the width and nothing is hidden', () => {
  const { placed, more } = K.layoutColumns([
    { id: 'lab', top: 0, bottom: 180 },
    { id: 'meet', top: 30, bottom: 150 },
    { id: 'later', top: 300, bottom: 360 },
  ], { width: 140, minColWidth: 64 });
  assert.deepEqual(more, []);
  const by = Object.fromEntries(placed.map((p) => [p.id, p]));
  assert.equal(by.lab.cols, 2);
  assert.equal(by.meet.col, 1);
  assert.equal(by.later.cols, 1);
  assert.equal(by.lab.reserve, 0);
  assert.deepEqual(placed.map((p) => p.id), ['lab', 'meet', 'later']); // input order kept
});

test('when there is no room for a readable second column, the extra items become "+N more"', () => {
  const { placed, more } = K.layoutColumns([
    { id: 'lab', top: 0, bottom: 180, rank: 0 },
    { id: 'meet', top: 30, bottom: 150, rank: 1 },
  ], { width: 93, minColWidth: 64, moreWidth: 28 });
  assert.deepEqual(placed.map((p) => p.id), ['lab']);
  assert.equal(placed[0].cols, 1);
  assert.equal(placed[0].reserve, 28);
  assert.deepEqual(more, [{ top: 30, bottom: 150, ids: ['meet'], count: 1 }]);
});

test('the most important items stay visible (rank, then start time)', () => {
  const { placed, more } = K.layoutColumns([
    { id: 'ghost', top: 0, bottom: 60, rank: 3 },
    { id: 'class', top: 0, bottom: 60, rank: 0 },
    { id: 'tent', top: 0, bottom: 60, rank: 1 },
    { id: 'block', top: 0, bottom: 60, rank: 2 },
  ], { width: 200, minColWidth: 64, moreWidth: 28 }); // 200 fits 3, so 3 are needed, 4 are not
  assert.equal(placed.length + more.reduce((n, m) => n + m.count, 0), 4);
  assert.equal(placed.length, 2); // room for floor((200 - 28) / 64) = 2 columns plus the chip
  assert.deepEqual(placed.map((p) => p.id).sort(), ['class', 'tent']);
  assert.deepEqual(more[0].ids.sort(), ['block', 'ghost']);
  assert.equal(more[0].count, 2);
});

test('hidden items in separate parts of a crowded stretch get separate chips', () => {
  const { more } = K.layoutColumns([
    { id: 'a', top: 0, bottom: 600, rank: 0 },
    { id: 'b', top: 10, bottom: 60, rank: 1 },
    { id: 'c', top: 400, bottom: 460, rank: 1 },
  ], { width: 70, minColWidth: 64, moreWidth: 28 });
  assert.equal(more.length, 2);
  assert.deepEqual(more.map((m) => m.ids), [['b'], ['c']]);
});

test('a wide column never hides anything', () => {
  const entries = Array.from({ length: 4 }, (_, i) => ({ id: `i${i}`, top: 0, bottom: 60 }));
  const { placed, more } = K.layoutColumns(entries, { width: 700, minColWidth: 64 });
  assert.equal(more.length, 0);
  assert.ok(placed.every((p) => p.cols === 4));
});

test('visual height keeps tiny blocks readable and honest in the layout', () => {
  assert.equal(K.blockHeightPx(0, 10, 72), 24);
  assert.equal(K.blockHeightPx(0, 50, 72), 58);
  assert.ok(K.visualBottom(0, 10, 72) > 10);
  assert.equal(K.visualBottom(0, 120, 72), 120);
});

// ------------------------------------------------------------------ block text

test('a 50-minute class at 72 px an hour gets a title and a time, with room to wrap', () => {
  const m = K.blockMode({ heightPx: K.blockHeightPx(0, 50, 72), widthPx: 93, title: 'SW 610 Lecture' });
  assert.equal(m.mode, 'full');
  assert.equal(m.titleLines, 2);
  assert.equal(m.showTime, true);
});

test('short blocks drop to one line: "title · time" when there is room, the title alone when not', () => {
  const wide = K.blockMode({ heightPx: 26, widthPx: 140, title: 'Lab' });
  assert.equal(wide.mode, 'one');
  assert.equal(wide.showTime, true);
  const narrow = K.blockMode({ heightPx: 26, widthPx: 60, title: 'Lab' });
  assert.equal(narrow.mode, 'one');
  assert.equal(narrow.showTime, false);
  assert.equal(K.compactLabel('SW 610', '09:00'), 'SW 610 · 09:00');
  assert.equal(K.compactLabel('SW 610', ''), 'SW 610');
});

test('a narrow block shows only the start time, a wider one the range', () => {
  assert.equal(K.blockMode({ heightPx: 58, widthPx: 66, title: 'Lab' }).showRange, false);
  assert.equal(K.blockMode({ heightPx: 58, widthPx: 140, title: 'Lab' }).showRange, true);
});

test('a short title in a medium block takes one line and the time', () => {
  const m = K.blockMode({ heightPx: 44, widthPx: 140, title: 'Lab' });
  assert.equal(m.mode, 'two');
  assert.equal(m.titleLines, 1);
});

test('a tall block shows the place on its own line, and the title lines are capped at 3', () => {
  const m = K.blockMode({ heightPx: 200, widthPx: 80, title: 'A very long title that will need many lines to fit', hasLocation: true });
  assert.equal(m.titleLines, 3);
  assert.equal(m.showLocation, true);
  assert.equal(K.blockMode({ heightPx: 58, widthPx: 140, title: 'Lab', hasLocation: true }).showLocation, true);
  assert.equal(K.blockMode({ heightPx: 44, widthPx: 140, title: 'Lab', hasLocation: true }).showLocation, false);
});

test('the accessible name carries everything the block shows or hides', () => {
  assert.equal(K.accessibleName({ title: 'SW 610 Lecture', range: '09:00-09:50', location: 'S-214', tentative: true, moved: true }),
    'SW 610 Lecture, 09:00-09:50, S-214, tentative, moved');
  assert.equal(K.accessibleName({ title: 'Lab', range: '10:00-12:00' }), 'Lab, 10:00-12:00');
});

// ------------------------------------------------------------------ hours, prayers

test('hourRange defaults to 08:00-23:00 and grows only when something needs it', () => {
  assert.deepEqual(K.hourRange([]), { startHour: 8, endHour: 23 });
  assert.deepEqual(K.hourRange([[9 * 60, 10 * 60], [18 * 60 + 30, 23 * 60 + 30]]), { startHour: 8, endHour: 24 });
  assert.deepEqual(K.hourRange([[6 * 60 + 30, 7 * 60]]), { startHour: 6, endHour: 23 });
  assert.deepEqual(K.hourRange([[20 * 60, 26 * 60 + 10]]), { startHour: 8, endHour: 27 });
  assert.equal(K.hourRange([[20 * 60, 40 * 60]]).endHour, 30);
});

test('prayerSpan places a prayer inside the grid, or drops it', () => {
  const asr = { name: 'Asr', start: '2026-10-17T14:54', end: '2026-10-17T15:24' };
  assert.deepEqual(K.prayerSpan(asr, '2026-10-17', 8, 24), { top: 6 * 60 + 54, bottom: 7 * 60 + 24 });
  const fajr = { name: 'Fajr', start: '2026-10-17T04:40', end: '2026-10-17T05:10' };
  assert.equal(K.prayerSpan(fajr, '2026-10-17', 8, 24), null);
  assert.equal(K.prayerLabel(asr), 'Asr 14:54-15:24');
  assert.equal(K.minuteToPx(9 * 60, 8, 72), 72);
});

// ------------------------------------------------------------------ the strip

const task = (id, day, time, extra = {}) => ({ source: 'task', title: `Task ${id}`, start: `${day}T${time}`, end: `${day}T${time}`, status: 'todo', ...extra });

test('groupStrip groups tasks and deadlines per day, deadlines first', () => {
  const days = ['2026-10-18', '2026-10-19'];
  const items = [
    task(1, '2026-10-18', '23:59'),
    { source: 'assessment', title: 'Quiz 2', start: '2026-10-18T23:00', end: '2026-10-18T23:00' },
    { source: 'event', title: 'Class', start: '2026-10-18T09:00', end: '2026-10-18T10:00' },
    task(2, '2026-10-19', '12:00'),
  ];
  const g = K.groupStrip(items, days);
  assert.deepEqual(g['2026-10-18'].chips.map((c) => c.title), ['Quiz 2', 'Task 1']);
  assert.equal(g['2026-10-18'].total, 2);
  assert.deepEqual(g['2026-10-19'].chips.map((c) => c.title), ['Task 2']);
});

test('groupStrip folds the surplus into a "+N" and keeps done tasks last', () => {
  const day = '2026-10-18';
  const items = [
    task(1, day, '09:00', { status: 'done' }),
    task(2, day, '10:00'), task(3, day, '11:00'), task(4, day, '12:00'), task(5, day, '13:00'),
  ];
  const g = K.groupStrip(items, [day], { maxRows: 3 })[day];
  assert.equal(g.total, 5);
  assert.equal(g.chips.length, 2);
  assert.equal(g.more.length, 3);
  assert.equal(g.chips.length + g.more.length, 5);
  assert.equal(g.more[g.more.length - 1].title, 'Task 1'); // the done one is last
  assert.equal(K.groupStrip(items.slice(0, 4), [day], { maxRows: 4 })[day].more.length, 0);
});

test('stripLabel adds the course code unless the title already starts with it', () => {
  assert.equal(K.stripLabel({ title: 'Lab report 3' }, { code: 'SW 614' }), 'SW 614 · Lab report 3');
  assert.equal(K.stripLabel({ title: 'SW 614 Quiz' }, { code: 'SW 614' }), 'SW 614 Quiz');
  assert.equal(K.stripLabel({ title: 'Study: SW 612 chapter 7' }, { code: 'SW 612' }), 'Study: SW 612 chapter 7');
  assert.equal(K.stripLabel({ title: 'Read ch 4' }, null), 'Read ch 4');
  assert.deepEqual(K.moreLabel(3), { text: '+3', name: '3 more' });
});

test('a wide table scrolls inside its own box instead of widening the page on a phone', () => {
  const css = readFileSync(join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'web', 'css', 'app.css'), 'utf8');
  const rule = /^\.table-wrap\s*\{([^}]*)\}/m.exec(css)?.[1] || '';
  assert.match(rule, /overflow-x:\s*auto/);
  assert.match(rule, /position:\s*relative/);          // or the hidden "Actions" header escapes the scroll box
});

test('the days shaded as off are the ones that are not class days, wherever the weekend falls', () => {
  const week = ['2027-01-03', '2027-01-04', '2027-01-05', '2027-01-06', '2027-01-07', '2027-01-08', '2027-01-09'];   // Sunday first
  const off = (days) => week.map((d) => K.isDayOff(d, days));
  assert.deepEqual(off([1, 2, 3, 4, 5]), [true, false, false, false, false, false, true]);
  assert.deepEqual(off([0, 1, 2, 3, 4]), [false, false, false, false, false, true, true]);
  assert.deepEqual(off([]), [false, false, false, false, false, false, false]);       // none set: nothing is greyed
  assert.deepEqual(off(undefined), off([]));
});
