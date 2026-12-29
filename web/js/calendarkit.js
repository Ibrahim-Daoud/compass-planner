// calendarkit.js: the pure part of the Calendar page (no DOM, node-tested in tests/web/calendarkit.test.mjs).
//   - colours: which colour an item gets (its course, else its area) and a tint strength that keeps the text
//     readable (4.5:1) on the tinted fill in BOTH themes; plus the contrast maths itself
//   - layout: overlap columns with a minimum readable width and "+N more", how much text a block can show,
//     the visible hour range, prayer marks
//   - the "Due / To do" strip: tasks and deadlines grouped per day
//   - legend contents and the accessible name of a block
// The view (views/calendar.js) turns these answers into elements.

import { layoutOverlaps } from './overlap.js';
import * as D from './dates.js';

// --------------------------------------------------------------------------- days off

/** True for a day the calendar greys: one that is not in the class_days setting (0 = Sunday). */
export function isDayOff(dateStr, classDays) {
  return !!classDays?.length && !classDays.includes(D.dayOfWeek(dateStr));
}

// --------------------------------------------------------------------------- colours

// The token values from css/app.css that the contrast maths needs. tests/web/calendarkit.test.mjs reads app.css and
// fails if these drift from the real tokens.
export const THEMES = {
  light: { surface: '#ffffff', text: '#1c1c1a', text2: '#4f4f4a' },
  dark: { surface: '#1a1a1d', text: '#ececea', text2: '#b4b4ae' },
};

export const CATEGORY_HEX = {
  light: {
    academic: '#3866b0', research: '#26706a', club: '#7253b5', personal: '#46713a',
    competition: '#8a5a16', career: '#a3466e', opportunity: '#5f6672',
  },
  dark: {
    academic: '#86a9e6', research: '#6dc2b4', club: '#b49ee6', personal: '#94c184',
    competition: '#dcae66', career: '#e597b8', opportunity: '#a7adb8',
  },
};
const ACCENT_HEX = { light: '#4655c4', dark: '#8e9aff' };

export const AREAS = ['academic', 'research', 'club', 'personal', 'career', 'competition', 'opportunity'];
export const AREA_LABEL = {
  academic: 'Academic', research: 'Research (lab)', club: 'Club', personal: 'Personal',
  career: 'Job and career', competition: 'Competition', opportunity: 'Other',
};

const MIN_TEXT_CONTRAST = 4.5;
const TINT_STEPS = [32, 28, 24, 20, 17, 14, 11, 8];

export function isHex(s) { return typeof s === 'string' && /^#[0-9a-f]{6}$/i.test(s); }

export function hexToRgb(hex) {
  const n = parseInt(hex.slice(1), 16);
  return [(n >> 16) & 255, (n >> 8) & 255, n & 255];
}

export function rgbToHex([r, g, b]) {
  return `#${[r, g, b].map((v) => Math.max(0, Math.min(255, Math.round(v))).toString(16).padStart(2, '0')).join('')}`;
}

/** WCAG relative luminance of a #rrggbb colour. */
export function luminance(hex) {
  const [r, g, b] = hexToRgb(hex).map((v) => {
    const c = v / 255;
    return c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4;
  });
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}

/** WCAG contrast ratio between two #rrggbb colours (1 to 21). */
export function contrast(a, b) {
  const la = luminance(a);
  const lb = luminance(b);
  return (Math.max(la, lb) + 0.05) / (Math.min(la, lb) + 0.05);
}

/** `pct` percent of colour `a` over colour `b` (what CSS `color-mix(in srgb, a pct%, b)` gives). */
export function mix(a, b, pct) {
  const ra = hexToRgb(a);
  const rb = hexToRgb(b);
  const t = pct / 100;
  return rgbToHex(ra.map((v, i) => v * t + rb[i] * (1 - t)));
}

/** Whichever candidate text colour has the better contrast on `bg`. */
export function bestText(bg, candidates = ['#1c1c1a', '#ffffff']) {
  let best = candidates[0];
  let bestRatio = -1;
  for (const c of candidates) {
    const r = contrast(c, bg);
    if (r > bestRatio) { best = c; bestRatio = r; }
  }
  return best;
}

/**
 * The strongest fill tint (percent of the item colour mixed into the page surface) at which both the title text and
 * the quieter time text stay at 4.5:1 in both themes. `colors` is { light, dark } hex, or one hex used for both.
 * Stronger is better for telling courses apart, so it starts high and backs off.
 */
export function tintFor(colors) {
  const pair = typeof colors === 'string' ? { light: colors, dark: colors } : colors;
  for (const pct of TINT_STEPS) {
    const ok = ['light', 'dark'].every((theme) => {
      if (!isHex(pair[theme])) return false;
      const fill = mix(pair[theme], THEMES[theme].surface, pct);
      return contrast(THEMES[theme].text, fill) >= MIN_TEXT_CONTRAST && contrast(THEMES[theme].text2, fill) >= MIN_TEXT_CONTRAST;
    });
    if (ok) return pct;
  }
  return TINT_STEPS[TINT_STEPS.length - 1];
}

/** Which area an item belongs to: its own category; a "work" event with no area is a job; no area at all is personal. */
export function areaOf(it) {
  if (!it) return 'personal';
  if (it.source === 'block') return 'academic';
  const cat = AREAS.includes(it.category) ? it.category : '';
  if (it.kind === 'work' && (!cat || cat === 'personal')) return 'career';
  if (cat) return cat;
  return it.course_id ? 'academic' : 'personal';
}

/**
 * The colour of an item. Anything tied to a course keeps the course colour (a hex); everything else gets its area's
 * token. Returns { c: CSS colour, tint: percent, key: 'course:<id>' | 'area:<name>', area, label }.
 */
export function paletteFor(it, course) {
  if (it && it.source === 'block') {
    return { c: 'var(--accent)', tint: tintFor(ACCENT_HEX), key: 'block', area: 'academic', label: 'Suggested block' };
  }
  const hex = (course && isHex(course.color) && course.color) || (it && it.course_id && isHex(it.color) && it.color) || null;
  if (hex) {
    return { c: hex, tint: tintFor(hex), key: `course:${(course && course.id) ?? it.course_id}`, area: 'academic', label: (course && course.code) || it.course_code || 'Course' };
  }
  const area = areaOf(it);
  return {
    c: `var(--cat-${area})`,
    tint: tintFor({ light: CATEGORY_HEX.light[area], dark: CATEGORY_HEX.dark[area] }),
    key: `area:${area}`,
    area,
    label: AREA_LABEL[area],
  };
}

/** Inline style values for a block or chip: the colour and its tint. */
export function paletteStyle(p) {
  return { '--c': p.c, '--tint': `${p.tint}%` };
}

/** What the legend should show for the items on screen: courses, areas, and which markers appear. */
export function legendFor(items, courseById) {
  const courses = new Map();
  const areas = new Map();
  const flags = { tentative: false, skipped: false, deadline: false, task: false, block: false, moved: false };
  for (const it of items) {
    if (it.source === 'block') { flags.block = true; continue; }
    const p = paletteFor(it, it.course_id != null ? courseById(it.course_id) : null);
    if (p.key.startsWith('course:')) courses.set(p.key, { code: p.label, c: p.c, tint: p.tint });
    else areas.set(p.key, { area: p.area, label: p.label, c: p.c, tint: p.tint });
    if (it.source === 'assessment') flags.deadline = true;
    else if (it.source === 'task') flags.task = true;
    else {
      if (!it.confirmed) flags.tentative = true;
      if (it.skipped) flags.skipped = true;
      if (it.moved) flags.moved = true;
    }
  }
  return {
    courses: [...courses.values()].sort((a, b) => a.code.localeCompare(b.code)),
    areas: [...areas.values()].sort((a, b) => AREAS.indexOf(a.area) - AREAS.indexOf(b.area)),
    flags,
  };
}

// --------------------------------------------------------------------------- hours and positions

/**
 * The visible hour range. `spans` are [startMinute, endMinute] counted from the midnight of the day they sit on
 * (an end past 1440 runs past midnight). Defaults to 08:00 to 23:00 and grows to fit anything outside that.
 */
export function hourRange(spans, { start = 8, end = 23, max = 30 } = {}) {
  let startHour = start;
  let endHour = end;
  for (const [s, e] of spans) {
    if (s < startHour * 60) startHour = Math.max(0, Math.floor(s / 60));
    if (e > endHour * 60) endHour = Math.min(max, Math.ceil(e / 60));
  }
  return { startHour, endHour };
}

/** Pixel position of a minute-of-day inside a grid that starts at `startHour`. */
export function minuteToPx(minute, startHour, hourPx) {
  return ((minute - startHour * 60) / 60) * hourPx;
}

/** Minutes, counted from midnight of `day`, of a datetime string. */
export function minutesOn(day, dt) {
  return D.diffMinutes(`${day}T00:00`, dt);
}

/**
 * Where a prayer mark sits: { top, bottom } in minutes from the grid start, or null when it is outside the grid.
 */
export function prayerSpan(prayer, day, startHour, endHour) {
  const a = minutesOn(day, prayer.start);
  const b = minutesOn(day, prayer.end);
  if (b <= startHour * 60 || a >= endHour * 60) return null;
  return { top: Math.max(a, startHour * 60) - startHour * 60, bottom: Math.min(b, endHour * 60) - startHour * 60 };
}

/** "Asr 14:54-15:24" (the name and time shown on hover or focus). */
export function prayerLabel(prayer) {
  return `${prayer.name} ${D.timePart(prayer.start)}-${D.timePart(prayer.end)}`;
}

// --------------------------------------------------------------------------- overlap columns

/**
 * Side-by-side columns for overlapping blocks, with a minimum readable width.
 * entries: { id, top, bottom, rank? } (minutes or any unit; lower rank = more important, kept visible first).
 * width: pixel width of the day column. Returns
 *   placed: the visible entries with { col, cols, reserve } (reserve = pixels kept free on the right for a "+N more" chip)
 *   more:   [{ top, bottom, ids, count }] groups of hidden entries, one chip each
 * When every cluster fits in floor(width / minColWidth) columns nothing is hidden.
 */
export function layoutColumns(entries, { width = 600, minColWidth = 64, moreWidth = 30 } = {}) {
  const base = layoutOverlaps(entries);
  const clusters = new Map();
  for (const e of base) {
    if (!clusters.has(e.cluster)) clusters.set(e.cluster, []);
    clusters.get(e.cluster).push(e);
  }
  const fits = Math.max(1, Math.floor(width / minColWidth));
  const room = Math.max(1, Math.floor((width - moreWidth) / minColWidth));
  const placed = [];
  const more = [];
  for (const group of clusters.values()) {
    if (group[0].cols <= fits) {
      for (const e of group) placed.push({ ...e, reserve: 0 });
      continue;
    }
    const order = [...group].sort((a, b) => (a.rank ?? 0) - (b.rank ?? 0) || a.top - b.top || b.bottom - a.bottom || String(a.id).localeCompare(String(b.id)));
    const kept = [];
    const hidden = [];
    for (const e of order) {
      const trial = layoutOverlaps([...kept, e]);
      const cols = Math.max(...trial.map((t) => t.col + 1));
      if (cols <= room) kept.push(e); else hidden.push(e);
    }
    for (const e of layoutOverlaps(kept)) placed.push({ ...e, reserve: hidden.length ? moreWidth : 0 });
    if (hidden.length) {
      const sub = new Map();
      for (const e of layoutOverlaps(hidden)) {
        if (!sub.has(e.cluster)) sub.set(e.cluster, []);
        sub.get(e.cluster).push(e);
      }
      for (const g of sub.values()) {
        const sorted = [...g].sort((a, b) => a.top - b.top || a.bottom - b.bottom);
        more.push({
          top: Math.min(...g.map((e) => e.top)),
          bottom: Math.max(...g.map((e) => e.bottom)),
          ids: sorted.map((e) => e.id),
          count: g.length,
        });
      }
    }
  }
  const index = new Map(entries.map((e, i) => [e.id, i]));
  placed.sort((a, b) => index.get(a.id) - index.get(b.id));
  return { placed, more };
}

// --------------------------------------------------------------------------- block text

const LINE_PX = 16; // 12px text at 1.3 line height, rounded up
const CHAR_PX = 6.6; // average width of a semibold 12px character
const PAD_Y = 8; // top + bottom padding + border
const PAD_X = 17; // left + right padding + the 4px accent border

/**
 * How much text a block can show.
 *   'one'  one line: "Title · 09:00" (the time only when there is room for it)
 *   'two'  title (one line) and the time
 *   'full' title on up to `titleLines` lines, the time, and the place on its own line when there is room
 * `scale` is the text size relative to 12px (the Day view uses larger text).
 */
export function blockMode({ heightPx, widthPx, title = '', hasLocation = false, scale = 1 }) {
  const lines = Math.floor((heightPx - PAD_Y) / (LINE_PX * scale));
  const innerW = Math.max(24, widthPx - PAD_X);
  if (lines < 2) return { mode: 'one', titleLines: 1, showTime: innerW >= 96, showRange: false, showLocation: false };
  const need = Math.max(1, Math.ceil((title.length * CHAR_PX * scale) / innerW));
  const titleLines = Math.min(need, lines - 1, 3);
  return {
    mode: titleLines >= 2 ? 'full' : 'two',
    titleLines,
    showTime: true,
    showRange: innerW >= 72, // "09:00-09:50" needs about 70px; narrower shows just the start
    showLocation: hasLocation && lines >= titleLines + 2,
  };
}

/** The one-line form: "SW 610 · 09:00". */
export function compactLabel(title, time) {
  return time ? `${title} · ${time}` : title;
}

/** The full text of a block: for the tooltip and for the accessible name (nothing is ever only visible in part). */
export function accessibleName({ title, range, location, tentative, skipped, moved, kind }) {
  const parts = [title];
  if (range) parts.push(range);
  if (location) parts.push(location);
  if (kind) parts.push(kind);
  if (tentative) parts.push('tentative');
  if (skipped) parts.push('skipped');
  if (moved) parts.push('moved');
  return parts.join(', ');
}

/** Pixel height of a block, never less than a readable single line. */
export function blockHeightPx(topMin, bottomMin, hourPx, minPx = 24) {
  return Math.max(minPx, ((bottomMin - topMin) / 60) * hourPx - 2);
}

/** The minutes a block really occupies once it is drawn at least `minPx` tall (so layout sees the real overlap). */
export function visualBottom(topMin, bottomMin, hourPx, minPx = 24) {
  return Math.max(bottomMin, topMin + ((minPx + 2) / hourPx) * 60);
}

// --------------------------------------------------------------------------- the "Due / To do" strip

export function isStripItem(it) {
  return !!it && (it.source === 'task' || it.source === 'assessment');
}

function stripOrder(a, b) {
  const rank = (it) => (it.source === 'task' && it.status === 'done' ? 2 : it.source === 'assessment' ? 0 : 1);
  return rank(a) - rank(b) || D.compareISO(a.start, b.start) || String(a.title).localeCompare(String(b.title));
}

/**
 * Tasks and deadlines grouped by day for the strip under the day header.
 * Returns { 'YYYY-MM-DD': { chips, more, total } }. With more than `maxRows` items, the last row becomes "+N".
 */
export function groupStrip(items, days, { maxRows = 3 } = {}) {
  const out = {};
  for (const day of days) {
    const list = items.filter((it) => isStripItem(it) && D.datePart(it.start) === day).sort(stripOrder);
    const fitAll = list.length <= maxRows;
    out[day] = {
      chips: fitAll ? list : list.slice(0, Math.max(1, maxRows - 1)),
      more: fitAll ? [] : list.slice(Math.max(1, maxRows - 1)),
      total: list.length,
    };
  }
  return out;
}

/** The text of a strip chip: course code first when the title does not already mention it. */
export function stripLabel(it, course) {
  const code = (course && course.code) || it.course_code || '';
  if (!code || String(it.title).toLowerCase().includes(code.toLowerCase())) return it.title;
  return `${code} · ${it.title}`;
}

/** "+3" label and its accessible name for the overflow chip. */
export function moreLabel(count, noun = 'more') {
  return { text: `+${count}`, name: `${count} ${noun}` };
}
