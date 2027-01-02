// Calendar: Day, Week (starts on the week_start setting) and Agenda views.
//   - The time grid shows only things with a time slot: classes, work, meetings, suggested focus blocks. It runs from
//     08:00 to 23:00 (and grows when something starts earlier or runs later). Overlapping items share the width in
//     columns with a minimum readable width; beyond that a "+N" opens the list.
//   - Tasks and deadlines live in a "Due / To do" strip under each day header, not in the grid.
//   - Courses keep their colour (tinted fill, solid left edge); other areas use their category colour.
//   - Prayer times are thin marks on the left edge of each day plus a tick in the time gutter; the name and time
//     show on hover or focus. They never take clicks.
//   - Click an empty slot to add an event, click a block to edit it (a weekly block opens "This day only / Every week").
// The pure parts (colours, columns, strip grouping, text fitting) are in js/calendarkit.js with node tests.

import { api, asList } from '../api.js';
import { store, currentDay, weekStartDay } from '../store.js';
import {
  h, mount, button, iconButton, linkButton, chip, pageHeader, errorState, loading, toast,
  formDialog, confirmDialog, modal, segmented, icon, courseChip, local, debounce,
  labelFor, CATEGORIES, EVENT_KINDS, ASSESSMENT_TYPES, plural,
} from '../ui.js';
import { words, roleOf, capital, eventKinds, isStudyKind, courseName } from '../rolekit.js';
import { renames } from '../teachkit.js';
import * as D from '../dates.js';
import * as C from '../calendarkit.js';
import { visibleCategories } from '../modulekit.js';
import { openTaskDialog, focusHref } from '../taskkit.js';
import { openOccurrenceDialog, restoreOccurrence } from '../occurrences.js';
import { occurrenceOf, skippedLabel, movedTitle } from '../occurrencekit.js';
import { EXAM_TYPES, isInProgress, inProgressLabel, SCORE_FIELDS, beforeTermWarning } from '../examkit.js';

// Pixels per hour: the week is compact enough to scroll comfortably, the day view has big blocks.
const HOUR_PX = { week: 72, day: 96 };
const GUTTER_PX = { week: 48, day: 56 };
const MIN_COL_PX = { week: 60, day: 120 }; // narrowest a block may get before extra ones fold into "+N"
const MORE_PX = 28; // width kept free for the "+N" chip
const MIN_BLOCK_PX = 24;
const SIDE_LEFT = 4; // room for the prayer mark on the left edge of a day
const SIDE_GAP = 7; // left offset + right gap
const TEXT_SCALE = { week: 1, day: 1.1 };
const STRIP_ROWS = { week: 3, day: 8, narrowDay: 4 };
const NARROW_PX = 500; // below this the week would get columns under ~64px, so Day is shown instead
const REFRESH_TOPICS = ['events', 'tasks', 'assessments', 'dayplan', 'courses', 'settings'];
const VIEWS = ['day', 'week', 'agenda'];

const CLASS_KINDS = new Set(['lecture', 'lab']);
/** Events that belong to a course: the ones you attend, and the ones you teach. */
const TAUGHT_KINDS = new Set(['teaching', 'office_hours']);
const COURSE_KINDS = new Set(['lecture', 'lab', 'teaching', 'office_hours']);
/** Attendance belongs to courses the user takes, and to classes with no course. */
const isTaken = (courseId) => !courseId || isStudyKind(store.courseById(courseId)?.kind);

function savedView() {
  const v = local.get('calendar.view', null);
  return VIEWS.includes(v) ? v : null;
}

export async function render(root, ctx) {
  const weekParam = ctx.query.get('week');
  const dayParam = ctx.query.get('day');
  const anchor = dayParam && D.isDateStr(dayParam) ? dayParam
    : weekParam && D.isDateStr(weekParam) ? weekParam : currentDay();
  const start = D.weekStart(anchor, weekStartDay());
  const days = D.weekDays(start, weekStartDay());
  const end = days[6];
  let today = currentDay();
  let isThisWeek = days.includes(today);
  let mode = dayParam && D.isDateStr(dayParam) ? 'day' : (savedView() || (window.innerWidth < 760 ? 'day' : 'week'));
  let viewDay = dayParam && D.isDateStr(dayParam) ? dayParam : (days.includes(today) ? today : start);
  let items = [];
  let blocks = [];
  let prayers = [];
  let nowTimer = null;
  let freshScroll = true;
  let narrowAuto = false; // Week was swapped for Day only because the screen is narrow
  let drawnColW = 0;
  const onResize = debounce(() => {
    if (ctx.signal.aborted || mode === 'agenda' || !root.querySelector('.cal')) return;
    if ((isNarrow() && mode === 'week') || (!isNarrow() && narrowAuto)) { draw(); return; }
    if (Math.abs(colWidth() - drawnColW) > 6) draw();
  }, 200);

  async function load() {
    const [cal, todayData, prayerList] = await Promise.all([
      api.get('calendar', { from: start, to: end }),
      isThisWeek ? api.get('today', undefined, { quiet: true }).catch(() => null) : Promise.resolve(null),
      api.get('prayers', { from: start, to: end }, { quiet: true }).catch(() => []),
    ]);
    items = asList(cal);
    prayers = asList(prayerList);
    blocks = todayData && Array.isArray(todayData.blocks) ? todayData.blocks.map((b) => ({ ...b, date: todayData.date })) : [];
  }

  async function refresh({ quiet = false } = {}) {
    if (!quiet) mount(root, toolbar(), loading('Loading the week', { lines: 6 }));
    try {
      await load();
      if (ctx.signal.aborted) return;
      draw();
    } catch (err) {
      if (ctx.signal.aborted) return;
      mount(root, toolbar(), errorState(err, () => refresh(), { title: 'The calendar did not load.' }));
    }
  }

  const soft = debounce(() => refresh({ quiet: true }), 150);
  for (const t of REFRESH_TOPICS) store.on(t, soft, { signal: ctx.signal });

  await refresh();
  window.addEventListener('resize', onResize);
  return () => {
    clearInterval(nowTimer);
    window.removeEventListener('resize', onResize);
    onResize.cancel();
    soft.cancel();
  };

  // -------------------------------------------------------------- navigation
  function go(d) { location.hash = d ? `#/calendar?week=${d}` : '#/calendar'; }

  function goDay(d) {
    if (days.includes(d)) {
      viewDay = d;
      draw();
      return;
    }
    local.set('calendar.view', 'day');
    location.hash = `#/calendar?day=${d}`;
  }

  function setMode(v) {
    mode = v;
    narrowAuto = false;
    local.set('calendar.view', v);
    freshScroll = true;
    if (v === 'day' && !days.includes(viewDay)) viewDay = isThisWeek ? today : start;
    draw();
  }

  function openDay(d) {
    viewDay = d;
    setMode('day');
  }

  // -------------------------------------------------------------- toolbar
  function rangeLabel() {
    const a = D.toDate(start);
    const b = D.toDate(end);
    const sameMonth = a.getMonth() === b.getMonth();
    return sameMonth
      ? `${a.getDate()}–${b.getDate()} ${D.MONTH_SHORT[b.getMonth()]} ${b.getFullYear()}`
      : `${D.formatDate(start, 'dm')} – ${D.formatDate(end, 'dm')} ${b.getFullYear()}`;
  }

  function toolbar() {
    const dayMode = mode === 'day';
    return h('div',
      pageHeader({
        title: 'Calendar',
        subtitle: `Each ${words(store.get('settings')).container} keeps its colour. Dashed means tentative. Tasks and deadlines sit under each day.`,
        actions: [linkButton('Import (.ics)', '#/settings?section=data', { variant: 'ghost', icon: 'upload', size: 'sm' }),
          button('New event', () => openEventDialog({ date: dayMode ? viewDay : (isThisWeek ? today : start), time: '09:00' }), { variant: 'primary', icon: 'plus', size: 'sm' })],
      }),
      h('div.cal-toolbar',
        dayMode
          ? h('div.row-tight', { role: 'group', 'aria-label': 'Change day' },
            iconButton('chevron-left', 'Previous day', () => goDay(D.addDays(viewDay, -1)), { size: 'sm', variant: 'secondary' }),
            button('Today', () => goDay(today), { size: 'sm', variant: viewDay === today ? 'ghost' : 'secondary', disabled: viewDay === today }),
            iconButton('chevron-right', 'Next day', () => goDay(D.addDays(viewDay, 1)), { size: 'sm', variant: 'secondary' }))
          : h('div.row-tight', { role: 'group', 'aria-label': 'Change week' },
            iconButton('chevron-left', 'Previous week', () => go(D.addDays(start, -7)), { size: 'sm', variant: 'secondary' }),
            button('This week', () => go(null), { size: 'sm', variant: isThisWeek ? 'ghost' : 'secondary', disabled: isThisWeek }),
            iconButton('chevron-right', 'Next week', () => go(D.addDays(start, 7)), { size: 'sm', variant: 'secondary' })),
        h('h2.cal-range', { 'aria-live': 'polite' }, dayMode ? D.formatDate(viewDay, 'full') : rangeLabel()),
        h('span.spacer'),
        segmented({
          label: 'Calendar view',
          size: 'sm',
          options: [{ value: 'day', label: 'Day' }, ...(isNarrow() ? [] : [{ value: 'week', label: 'Week' }]), { value: 'agenda', label: 'Agenda' }],
          value: mode,
          onChange: setMode,
        })));
  }

  function isNarrow() { return root.clientWidth > 0 && root.clientWidth < NARROW_PX; }

  function draw() {
    clearInterval(nowTimer);
    if (isNarrow() && mode === 'week') {
      mode = 'day';
      narrowAuto = true;
      freshScroll = true;
    } else if (!isNarrow() && narrowAuto && mode === 'day') {
      mode = 'week';
      narrowAuto = false;
      freshScroll = true;
    }
    today = currentDay();
    isThisWeek = days.includes(today);
    const old = root.querySelector('.cal-scroll');
    const keep = old && !freshScroll ? old.scrollTop : null;
    mount(root, toolbar(), mode === 'agenda' ? agenda() : grid(), legend());
    if (mode === 'agenda') return;
    const scroller = root.querySelector('.cal-scroll');
    if (scroller) {
      if (keep != null) {
        scroller.scrollTop = keep;
      } else {
        const startHour = Number(root.querySelector('.cal').dataset.startHour);
        const showsToday = shownDays().includes(today);
        const focusHour = showsToday ? Math.max(startHour, nowMinute() / 60 - 1.5) : startHour;
        scroller.scrollTop = Math.max(0, (focusHour - startHour) * hourPx());
      }
    }
    freshScroll = false;
    nowTimer = setInterval(placeNowLine, 60000);
  }

  // ------------------------------------------------------------ helpers
  function hourPx() { return HOUR_PX[mode === 'day' ? 'day' : 'week']; }
  function shownDays() { return mode === 'day' ? [viewDay] : days; }

  // Width of one day column in pixels (the layout needs it to decide how many columns fit).
  function colWidth() {
    const total = root.clientWidth || Math.min(window.innerWidth - 32, 1120);
    const gutter = GUTTER_PX[mode === 'day' ? 'day' : 'week'];
    const n = shownDays().length;
    return Math.max(40, (total - gutter - 2) / n);
  }

  function courseOf(it) { return it.course_id != null ? store.courseById(it.course_id) : null; }
  function paletteOf(it) { return C.paletteFor(it, courseOf(it)); }

  function isAllDayEvent(it) { return it.source === 'event' && !!it.all_day; }

  // Minutes from the start of the logical today: 00:10 after a late night is 24:10, so the
  // now line lands in today's column when the grid runs past midnight.
  function nowMinute() {
    return D.diffMinutes(`${today}T00:00`, D.now());
  }

  function currentHourRange() {
    const spans = [];
    for (const it of items) {
      if (it.source !== 'event' || it.all_day) continue;
      const day = D.datePart(it.start);
      spans.push([D.minuteOfDay(it.start), C.minutesOn(day, it.end || it.start)]);
    }
    for (const b of blocks) spans.push([C.minutesOn(b.date, b.start), C.minutesOn(b.date, b.end)]);
    return C.hourRange(spans);
  }

  function allDayFor(day) {
    return items.filter((it) => isAllDayEvent(it) && D.datePart(it.start) <= day && D.datePart(it.end || it.start) >= day);
  }

  // Everything that sits in the time grid for one day, laid out in columns.
  function layoutFor(day, startHour, endHour, colW) {
    const hp = hourPx();
    const total = (endHour - startHour) * 60;
    const base = `${day}T00:00`;
    const entries = [];
    for (const it of items) {
      if (it.source !== 'event' || it.all_day || D.datePart(it.start) !== day) continue;
      const s = Math.min(Math.max(0, D.diffMinutes(base, it.start) - startHour * 60), total - 15);
      const raw = Math.max(s + 15, Math.min(D.diffMinutes(base, it.end || it.start) - startHour * 60, total));
      entries.push({ id: it.key, it, kind: 'event', top: s, rawBottom: raw, bottom: C.visualBottom(s, raw, hp, MIN_BLOCK_PX), rank: it.skipped ? 3 : (it.confirmed ? 0 : 1) });
    }
    blocks.forEach((b, i) => {
      if (b.date !== day) return;
      const s = Math.min(Math.max(0, D.diffMinutes(base, b.start) - startHour * 60), total - 15);
      const raw = Math.max(s + 15, Math.min(D.diffMinutes(base, b.end) - startHour * 60, total));
      entries.push({ id: `block:${i}`, it: b, kind: 'block', top: s, rawBottom: raw, bottom: C.visualBottom(s, raw, hp, MIN_BLOCK_PX), rank: 2 });
    });
    return C.layoutColumns(entries, { width: colW, minColWidth: MIN_COL_PX[mode === 'day' ? 'day' : 'week'], moreWidth: MORE_PX });
  }

  // ---------------------------------------------------------------- grid
  function grid() {
    const dayMode = mode === 'day';
    const list = shownDays();
    const { startHour, endHour } = currentHourRange();
    const hp = hourPx();
    const hours = endHour - startHour;
    const height = hours * hp;
    const colW = colWidth();
    drawnColW = colW;
    const hasAllDay = list.some((d) => allDayFor(d).length);
    const tickDay = list.includes(today) ? today : list[0];

    const head = h('div.cal-cols.cal-head',
      h('div'),
      list.map((d) => dayHead(d, dayMode)));

    const allDayRow = hasAllDay ? h('div.cal-cols.cal-allday',
      h('div.cal-allday-label', 'All day'),
      list.map((d) => h('div.cal-allday-cell', allDayFor(d).map(allDayChip)))) : null;

    const times = h('div.cal-times', { style: { height: `${height}px` } },
      h('div', { 'aria-hidden': 'true' },
        Array.from({ length: hours }, (_, i) => (i === 0 ? null : h('span.cal-time', { style: { top: `${i * hp}px` } }, D.minToTime((startHour + i) * 60))))),
      prayers.filter((p) => p.date === tickDay).map((p) => prayerTick(p, tickDay, startHour, endHour, hp)));

    const cols = list.map((d) => {
      const col = h('div', {
        class: ['cal-day', d === today && 'is-today', C.isDayOff(d, store.setting('class_days', [])) && 'is-weekend'],
        style: { height: `${height}px` },
        dataset: { date: d },
        title: 'Click an empty spot to add an event',
        onClick: (e) => {
          if (e.target !== col) return;
          const minutes = Math.floor(((startHour * 60) + (e.offsetY / hp) * 60) / 30) * 30;
          openEventDialog({ date: d, time: D.minToTime(minutes) });
        },
      });
      const dayPrayers = prayers.filter((p) => p.date === d);
      for (const p of dayPrayers) appendPrayer(col, p, d, startHour, endHour, hp);
      watchPrayers(col, dayPrayers, d, startHour, endHour, hp);
      const laid = layoutFor(d, startHour, endHour, colW);
      for (const p of laid.placed) col.append(blockEl(p, colW));
      for (const m of laid.more) col.append(moreEl(m, d, hp));
      return col;
    });

    const strip = stripRow(list, dayMode);
    const body = h('div.cal-cols.cal-body', times, cols);
    const wrap = h('div', {
      class: ['cal', dayMode && 'is-day'],
      role: 'region',
      'aria-label': dayMode ? `Day calendar, ${D.formatDate(viewDay, 'long')}` : 'Week calendar',
      style: { '--hour-h': `${hp}px`, '--n': String(list.length) },
    }, head, strip, allDayRow, h('div.cal-scroll', { tabindex: '-1' }, body));
    wrap.dataset.startHour = String(startHour);
    wrap.dataset.endHour = String(endHour);
    queueMicrotask(placeNowLine);
    return wrap;
  }

  function dayHead(d, dayMode) {
    const dow = D.dayOfWeek(d);
    const cls = ['cal-dayhead', d === today && 'is-today', C.isDayOff(d, store.setting('class_days', [])) && 'is-weekend', dayMode && 'is-day'];
    const inner = [
      h('span.cal-dayhead-dow', dayMode ? D.DOW_LONG[dow] : D.DOW_SHORT[dow]),
      h('span.cal-dayhead-num', String(D.toDate(d).getDate())),
      dayMode ? h('span.cal-dayhead-month', `${D.MONTH_LONG[D.toDate(d).getMonth()]} ${D.toDate(d).getFullYear()}`) : null,
      d === today ? h('span.cal-dayhead-today', 'Today') : null,
    ];
    if (dayMode) return h('div', { class: cls }, inner);
    return h('button', {
      type: 'button',
      class: cls,
      'aria-label': `${D.formatDate(d, 'long')}${d === today ? ', today' : ''}. Open this day.`,
      title: 'Open this day',
      onClick: () => openDay(d),
    }, inner);
  }

  // ----------------------------------------------------------- prayers
  // A thin mark on the left edge of the day (drawn under everything, clicks pass through).
  function appendPrayer(col, p, d, startHour, endHour, hp) {
    const span = C.prayerSpan(p, d, startHour, endHour);
    if (!span) return;
    col.append(h('div.cal-prayer', {
      style: { top: `${(span.top / 60) * hp}px`, height: `${Math.max(6, ((span.bottom - span.top) / 60) * hp)}px` },
      'aria-hidden': 'true',
    }));
  }

  // The name and time of a prayer appear when the pointer rests on an empty part of the day near its mark
  // (the mark itself takes no clicks). The tick in the time gutter shows it on hover and on keyboard focus.
  function watchPrayers(col, dayPrayers, d, startHour, endHour, hp) {
    if (!dayPrayers.length) return;
    const tip = h('div.cal-prayer-tip', { hidden: true, 'aria-hidden': 'true' });
    col.append(tip);
    col.addEventListener('mousemove', (e) => {
      if (e.target !== col) { tip.hidden = true; return; }
      const y = e.offsetY;
      const hit = dayPrayers.find((p) => {
        const span = C.prayerSpan(p, d, startHour, endHour);
        if (!span) return false;
        const top = (span.top / 60) * hp;
        const bottom = Math.max(top + 6, (span.bottom / 60) * hp);
        return y >= top - 4 && y <= bottom + 4;
      });
      if (!hit) { tip.hidden = true; return; }
      const span = C.prayerSpan(hit, d, startHour, endHour);
      tip.textContent = C.prayerLabel(hit);
      tip.style.top = `${(span.top / 60) * hp}px`;
      tip.hidden = false;
    });
    col.addEventListener('mouseleave', () => { tip.hidden = true; });
  }

  function prayerTick(p, d, startHour, endHour, hp) {
    const span = C.prayerSpan(p, d, startHour, endHour);
    if (!span) return null;
    const label = C.prayerLabel(p);
    return h('button.cal-ptick', {
      type: 'button',
      style: { top: `${(span.top / 60) * hp}px` },
      'aria-label': `${label} prayer time`,
      dataset: { label },
    });
  }

  // ---------------------------------------------------------- now line
  function placeNowLine() {
    const wrap = root.querySelector('.cal');
    if (!wrap) return;
    wrap.querySelectorAll('.cal-now').forEach((n) => n.remove());
    const col = wrap.querySelector(`.cal-day[data-date="${today}"]`);
    if (!col) return;
    const startHour = Number(wrap.dataset.startHour);
    const endHour = Number(wrap.dataset.endHour);
    const m = nowMinute();
    if (m < startHour * 60 || m > endHour * 60) return;
    col.append(h('div.cal-now', { style: { top: `${C.minuteToPx(m, startHour, hourPx())}px` }, 'aria-hidden': 'true' }));
  }

  // ------------------------------------------------------------ blocks
  function geometry(p, colW) {
    const hp = hourPx();
    const heightPx = C.blockHeightPx(p.top, p.rawBottom, hp, MIN_BLOCK_PX);
    const r = p.reserve || 0;
    const widthPx = (colW - r) / p.cols - SIDE_GAP;
    return {
      heightPx,
      widthPx,
      style: {
        top: `${(p.top / 60) * hp}px`,
        height: `${heightPx}px`,
        left: `calc((100% - ${r}px) * ${p.col / p.cols} + ${SIDE_LEFT}px)`,
        width: `calc((100% - ${r}px) / ${p.cols} - ${SIDE_GAP}px)`,
      },
    };
  }

  function blockEl(p, colW) {
    const it = p.it;
    const g = geometry(p, colW);
    const scale = TEXT_SCALE[mode === 'day' ? 'day' : 'week'];
    if (p.kind === 'block') return suggestedBlock(it, g, scale);
    const palette = paletteOf(it);
    const range = D.formatRange(it.start, it.end);
    const tentative = !it.confirmed;
    const name = C.accessibleName({ title: it.title, range, location: it.location, tentative, skipped: !!it.skipped, moved: !!it.moved });
    const tip = it.moved ? `${name}. ${movedTitle(occurrenceOf(it))}` : name;
    const fit = C.blockMode({ heightPx: g.heightPx, widthPx: g.widthPx, title: it.title, hasLocation: !!it.location, scale });
    const style = { ...g.style, ...C.paletteStyle(palette), '--lines': String(fit.titleLines) };
    if (it.skipped) return skippedGhost(it, style, fit, tip);
    return h('button', {
      type: 'button',
      class: ['cal-item', tentative ? 'cal-item-tentative' : 'cal-item-event', `is-${fit.mode}`, it.moved && 'is-moved'],
      style,
      title: tip,
      'aria-label': tip,
      onClick: () => openEvent(it),
    }, blockText(it, fit, range));
  }

  function blockText(it, fit, range) {
    const startTime = D.timePart(it.start);
    if (fit.mode === 'one') {
      return [
        h('span.cal-item-title', it.title),
        fit.showTime ? h('span.cal-item-time', `· ${startTime}`) : null,
      ];
    }
    const moved = it.moved ? h('span.cal-moved', 'moved') : null;
    return [
      h('span.cal-item-title', it.title),
      h('span.cal-item-time', fit.showRange ? range : D.timePart(it.start), moved),
      fit.showLocation ? h('span.cal-item-loc', it.location) : null,
    ];
  }

  function suggestedBlock(b, g, scale) {
    const range = D.formatRange(b.start, b.end);
    const tip = `Suggested block: ${b.label}, ${range}. Click to focus.`;
    const palette = C.paletteFor({ source: 'block' }, null);
    const fit = C.blockMode({ heightPx: g.heightPx, widthPx: g.widthPx, title: b.label, scale });
    return h('button', {
      type: 'button',
      class: ['cal-item', 'cal-item-block', `is-${fit.mode}`],
      style: { ...g.style, ...C.paletteStyle(palette), '--lines': String(fit.titleLines) },
      title: tip,
      'aria-label': tip,
      onClick: () => { location.hash = focusHref({ id: b.task_id }, b.minutes); },
    },
    h('span.cal-item-title', b.label),
    fit.mode === 'one' ? null : h('span.cal-item-time', `${range} · suggested`));
  }

  // A skipped day stays on the calendar as a faint, struck-through ghost so it can be put back.
  function skippedGhost(it, style, fit, tip) {
    const occ = occurrenceOf(it);
    return h('div', {
      class: ['cal-item', 'cal-item-skipped', `is-${fit.mode}`],
      style,
      title: `${it.title}, ${skippedLabel(it.date === today)}`,
      'aria-label': tip,
    },
    h('span.cal-item-title', it.title),
    h('span.cal-skip-row',
      fit.mode === 'one' ? null : h('span.cal-item-time', 'Skipped'),
      h('button.cal-restore', {
        type: 'button',
        'aria-label': `Restore ${it.title} on ${D.formatDate(it.date)}`,
        onClick: (e) => { e.stopPropagation(); restoreOccurrence(occ).catch((err) => toast(err.message, { tone: 'error' })); },
      }, 'Restore')));
  }

  // "+N" for the items that did not fit beside the others; it opens the list.
  function moreEl(m, day, hp) {
    const top = (m.top / 60) * hp;
    const extent = ((m.bottom - m.top) / 60) * hp;
    const rows = m.ids.map((id) => hiddenRow(id, day)).filter(Boolean);
    const label = C.moreLabel(m.count);
    return h('button.cal-more', {
      type: 'button',
      style: { top: `${top}px`, height: `${Math.min(Math.max(extent, MIN_BLOCK_PX), 72)}px`, left: `calc(100% - ${MORE_PX - 2}px)`, width: `${MORE_PX - 4}px` },
      title: `${label.name}: ${rows.map((r) => r.it.title).join(', ')}`,
      'aria-label': `${label.name} at the same time: ${rows.map((r) => r.it.title).join(', ')}. Open the list.`,
      onClick: () => openList(`${D.formatDate(day, 'long')}, at the same time`, rows),
    }, label.text);
  }

  // The item behind a hidden entry id (events by key, suggested blocks by index).
  function hiddenRow(id, day) {
    if (String(id).startsWith('block:')) {
      const b = blocks[Number(String(id).slice(6))];
      return b ? { it: { ...b, source: 'block', title: b.label }, time: D.formatRange(b.start, b.end) } : null;
    }
    const it = items.find((x) => x.key === id && D.datePart(x.start) === day);
    return it ? { it, time: D.formatRange(it.start, it.end) } : null;
  }

  function allDayChip(it) {
    const palette = paletteOf(it);
    const tentative = !it.confirmed;
    return h('button', {
      type: 'button',
      class: ['cal-chip-allday', tentative && 'is-tentative', it.skipped && 'is-skipped'],
      style: C.paletteStyle(palette),
      title: `${it.title}${tentative ? ', tentative' : ''}`,
      onClick: () => openEvent(it),
    }, h('span.truncate', it.title));
  }

  // ---------------------------------------------------- the Due / To do strip
  function stripRow(list, dayMode) {
    const rows = dayMode && colWidth() < 500 ? STRIP_ROWS.narrowDay : STRIP_ROWS[dayMode ? 'day' : 'week'];
    const groups = C.groupStrip(items, list, { maxRows: rows });
    if (!list.some((d) => groups[d].total)) return null;
    return h('div', { class: ['cal-cols', 'cal-strip', dayMode && 'is-day'] },
      h('div.cal-strip-label', 'Due / To do'),
      list.map((d) => {
        const g = groups[d];
        return h('div', { class: ['cal-strip-cell', d === today && 'is-today'], role: 'group', 'aria-label': `Due or to do on ${D.formatDate(d, 'long')}` },
          g.chips.map((it) => stripChip(it, dayMode)),
          g.more.length ? moreChip(g.more, d) : null);
      }));
  }

  function stripChip(it, dayMode) {
    const course = courseOf(it);
    const palette = paletteOf(it);
    const isDeadline = it.source === 'assessment';
    const done = it.status === 'done';
    const planned = it.source === 'task' && it.phase === 'planned';
    const label = C.stripLabel(it, course);
    const when = isDeadline ? `due ${D.formatDateTime(it.start)}` : planned ? 'planned for this day' : `due ${D.formatDateTime(it.start)}`;
    const tip = `${label}, ${isDeadline ? `${labelFor(ASSESSMENT_TYPES, it.kind) || 'deadline'}, ` : ''}${when}${done ? ', done' : ''}`;
    return h('button', {
      type: 'button',
      class: ['cal-sc', isDeadline && 'is-deadline', planned && 'is-planned', done && 'is-done'],
      style: C.paletteStyle(palette),
      title: tip,
      'aria-label': tip,
      onClick: () => (isDeadline ? openAssessment(it) : openTask(it)),
    },
    icon(isDeadline ? 'flag' : done ? 'check' : planned ? 'calendar' : 'tasks', { size: 12 }),
    h('span.cal-sc-text', label),
    dayMode && !planned ? h('span.cal-sc-time', D.timePart(it.start)) : null);
  }

  function moreChip(rest, d) {
    const label = C.moreLabel(rest.length);
    return h('button.cal-sc.cal-sc-more', {
      type: 'button',
      title: `${label.name} on ${D.formatDate(d, 'long')}`,
      'aria-label': `${label.name} due or to do on ${D.formatDate(d, 'long')}. Open the list.`,
      onClick: () => openList(`Due / To do, ${D.formatDate(d, 'long')}`, C.groupStrip(items, [d], { maxRows: 999 })[d].chips.map((it) => ({ it, time: stripTime(it) }))),
    }, `${label.text} more`);
  }

  function stripTime(it) {
    if (it.source === 'task' && it.phase === 'planned') return 'Planned';
    return `Due ${D.timePart(it.start)}`;
  }

  // A small dialog listing items that did not fit; picking one opens it as usual.
  function openList(title, rows) {
    modal({
      title,
      size: 'sm',
      body: (c) => h('div.stack-sm', rows.map(({ it, time }) => agendaItem(it, time, () => c.close()))),
    });
  }

  // ------------------------------------------------------------- legend
  function legend() {
    const list = mode === 'day' ? [viewDay] : days;
    const visible = items.filter((it) => list.includes(D.datePart(it.start)));
    const lg = C.legendFor(blocks.length && mode !== 'agenda' ? [...visible, { source: 'block' }] : visible, (id) => store.courseById(id));
    const swatch = (e) => h('span', h('span.cal-sw', { style: { '--c': e.c, '--tint': `${e.tint}%` } }),
      e.area === 'academic' ? words(store.get('settings')).mainWork : e.code || e.label);
    const anyPrayer = prayers.some((p) => list.includes(p.date));
    return h('div.cal-legend', { role: 'group', 'aria-label': 'Legend' },
      lg.courses.length ? h('span.cal-legend-group', lg.courses.map(swatch)) : null,
      lg.areas.length ? h('span.cal-legend-group', lg.areas.map(swatch)) : null,
      h('span.cal-legend-group',
        lg.flags.tentative ? h('span', h('span.cal-sw.is-tentative'), 'Tentative') : null,
        lg.flags.skipped ? h('span', h('span.cal-sw.is-skipped'), 'Skipped day') : null,
        lg.flags.moved ? h('span', h('span.cal-moved', 'moved'), 'Moved day') : null,
        lg.flags.block ? h('span', h('span.cal-sw.is-block'), 'Suggested block') : null,
        lg.flags.deadline ? h('span', h('span.cal-legend-icon', icon('flag', { size: 12 })), 'Deadline') : null,
        lg.flags.task ? h('span', h('span.cal-legend-icon', icon('tasks', { size: 12 })), 'Task') : null,
        anyPrayer ? h('span', h('span.cal-sw.is-prayer'), 'Prayer time') : null),
      h('span.subtle', 'Click an empty spot to add an event, or a weekly block to change just one day.'));
  }

  // -------------------------------------------------------------- agenda
  function agenda() {
    return h('div.agenda', days.map((d) => {
      const list = [
        ...allDayFor(d).map((it) => ({ it, time: 'All day', sort: '0' })),
        ...items.filter((it) => !isAllDayEvent(it) && D.datePart(it.start) === d).map((it) => ({ it, time: it.source === 'event' ? D.formatRange(it.start, it.end) : stripTime(it), sort: it.start })),
        ...blocks.filter((b) => b.date === d).map((b) => ({ it: { ...b, source: 'block', title: b.label }, time: D.formatRange(b.start, b.end), sort: b.start })),
      ].sort((a, b) => D.compareISO(a.sort, b.sort));
      return h('section.agenda-day', { 'aria-label': D.formatDate(d, 'long') },
        h('div', { class: ['agenda-day-head', d === today && 'is-today'] },
          h('h3.group-heading', D.formatDate(d, 'long')),
          d === today ? chip('Today', { tone: 'accent' }) : null,
          h('span.spacer'),
          iconButton('plus', `Add event on ${D.formatDate(d)}`, () => openEventDialog({ date: d, time: '09:00' }), { size: 'sm' })),
        list.length ? h('div.stack-sm', list.map(({ it, time }) => agendaItem(it, time)))
          : h('p.small.subtle', { style: { paddingLeft: 'var(--s-12)' } }, 'Free.'));
    }));
  }

  function agendaItem(it, time, after) {
    if (it.source === 'event' && it.skipped) return agendaSkipped(it, time);
    const course = courseOf(it);
    const tentative = it.source === 'event' && !it.confirmed;
    const outlined = it.source === 'task' || it.source === 'block';
    const act = it.source === 'event' ? () => openEvent(it)
      : it.source === 'assessment' ? () => openAssessment(it)
        : it.source === 'block' ? () => { location.hash = focusHref({ id: it.task_id }, it.minutes); }
          : () => openTask(it);
    const onClick = after ? () => { after(); setTimeout(act, 0); } : act;
    return h('button', {
      type: 'button',
      class: ['agenda-item', tentative && 'is-tentative', outlined && 'is-task', it.source === 'task' && it.status === 'done' && 'is-done'],
      style: C.paletteStyle(paletteOf(it)),
      onClick,
    },
    h('span.agenda-time', time),
    h('span.stack-xs.grow',
      h('span.strong', it.title),
      h('span.list-item-meta',
        it.source === 'assessment' ? chip(labelFor(ASSESSMENT_TYPES, it.kind) || 'Deadline', { icon: 'flag' }) : null,
        it.source === 'block' ? chip('Suggested block', { tone: 'accent' }) : null,
        it.source === 'task' ? chip(it.phase === 'planned' ? 'Planned task' : 'Task due', { icon: 'tasks' }) : null,
        course ? courseChip(course) : null,
        it.location ? h('span', it.location) : null,
        it.moved ? chip('Moved', { tone: 'info', title: movedTitle(occurrenceOf(it)) }) : null,
        it.source === 'assessment' && it.postponed ? chip('Postponed, date to come', { tone: 'warn' }) : null,
        tentative ? chip('Tentative') : null)));
  }

  function agendaSkipped(it, time) {
    const course = courseOf(it);
    const occ = occurrenceOf(it);
    return h('div', { class: ['agenda-item', 'is-skipped'], style: C.paletteStyle(paletteOf(it)) },
      h('span.agenda-time', time),
      h('span.stack-xs.grow',
        h('span.strong.agenda-struck', it.title),
        h('span.list-item-meta',
          chip(skippedLabel(it.date === today)),
          course ? courseChip(course) : null)),
      button('Restore', () => restoreOccurrence(occ), { size: 'sm', variant: 'secondary', icon: 'repeat' }));
  }

  // ------------------------------------------------------------- dialogs
  async function openTask(it) {
    try {
      const task = await api.get(`tasks/${it.ref_id}`);
      await openTaskDialog(task);
    } catch (err) {
      toast(err.message, { tone: 'error' });
    }
  }

  async function openAssessment(it) {
    let a;
    try {
      a = await api.get(`assessments/${it.ref_id}`);
    } catch (err) {
      toast(err.message, { tone: 'error' });
      return;
    }
    const course = store.courseById(a.course_id);
    // A date of a course you teach has no grade, weight or status of your own.
    const taught = course?.kind === 'teaching';
    const saved = await formDialog({
      title: a.title,
      description: `${course ? `${course.code} · ` : ''}${labelFor(ASSESSMENT_TYPES, a.type)} · due ${D.formatDateTime(a.due)}${isInProgress(a, D.now()) ? ` · ${inProgressLabel(a).toLowerCase()}` : ''}`,
      fields: [
        { name: 'title', label: 'Title', type: 'text', required: true, full: true },
        { name: 'type', label: 'Type', type: 'select', options: ASSESSMENT_TYPES },
        { name: 'status', label: 'Status', type: 'select', options: ['upcoming', 'submitted', 'graded', 'missed', 'excused'].map((s) => ({ value: s, label: s[0].toUpperCase() + s.slice(1) })) },
        { name: 'due', label: 'Due', type: 'datetime', required: true },
        { name: 'duration_min', label: 'Exam length (minutes)', type: 'number', min: 1, max: 1440, show: (v) => EXAM_TYPES.includes(v.type), hint: 'Due is the start time. Empty means 2 hours.' },
        { name: 'weight', label: 'Weight (%)', type: 'number', min: 0, max: 100, step: 0.5 },
        ...SCORE_FIELDS,
        { name: 'notes', label: 'Notes', type: 'textarea', rows: 2 },
      ].filter((f) => !(taught && ['status', 'weight', 'score', 'max_score'].includes(f.name))),
      values: a,
      extraActions: (c) => [
        taught ? button('Open course', () => { c.close(null); location.hash = `#/courses/${course.id}`; }, { variant: 'ghost', icon: 'book' }) : null,
        button('Delete', async () => {
          c.close(null);
          if (await confirmDialog({ title: 'Delete this deadline?', message: `"${a.title}" will be removed.`, confirmLabel: 'Delete', danger: true })) {
            await api.remove('assessments', a.id);
            store.emit('assessments');
            toast('Deleted.');
          }
        }, { variant: 'ghost', icon: 'trash' }),
      ],
      onSubmit: async (v) => {
        const updated = await api.update('assessments', a.id, v);
        if (taught && v.title !== a.title) {
          const tasks = await api.list('tasks', { course_id: course.id });
          for (const t of renames(tasks, a, updated.title)) await api.update('tasks', t.id, { title: t.title });
        }
        return updated;
      },
    });
    if (saved) {
      store.emit('assessments');
      const early = beforeTermWarning(saved, store.setting('term_start', ''));
      toast(early || 'Saved.', { tone: early ? 'info' : 'success' });
    }
  }

  async function openEvent(it) {
    if (it.recurring) {
      await openOccurrenceDialog(it, { editSeries: () => openSeries(it) });
      return;
    }
    await openSeries(it);
  }

  async function openSeries(it) {
    try {
      const ev = await api.get(`events/${it.ref_id}`);
      await openEventDialog({ event: ev });
    } catch (err) {
      toast(err.message, { tone: 'error' });
    }
  }
}

/**
 * Add or edit an event (weekly recurrence for classes). Exported so other views, such as
 * the Courses class-times editor, can reuse it: openEventDialog({ date, time, defaults }).
 * Resolves with the saved event or null.
 */
export async function openEventDialog({ event = null, date = currentDay(), time = '09:00', defaults = {} } = {}) {
  const editing = !!event;
  const termEnd = store.setting('term_end', null);
  const courses = store.courses();
  const startDate = editing ? D.datePart(event.start) : date;
  const startTime = editing ? D.timePart(event.start) : (time || '09:00');
  let endTime = editing ? D.timePart(event.end) : D.minToTime(D.timeToMin(startTime) + 60);
  if (!endTime) endTime = D.minToTime(D.timeToMin(startTime) + 60);
  const values = editing ? {
    title: event.title,
    kind: event.kind,
    course_id: event.course_id ?? '',
    category: event.category || (CLASS_KINDS.has(event.kind) || TAUGHT_KINDS.has(event.kind) ? 'academic' : 'personal'),
    date: startDate,
    start_time: event.all_day ? '09:00' : startTime,
    end_time: event.all_day ? '10:00' : endTime,
    all_day: !!event.all_day,
    location: event.location || '',
    tentative: !event.confirmed,
    required: !!event.required,
    weekly: event.recurrence === 'weekly',
    days: event.days_of_week || [D.dayOfWeek(startDate)],
    until: event.repeat_until || termEnd || '',
    notes: event.notes || '',
  } : {
    kind: 'event', category: 'personal', course_id: '', date: startDate, start_time: startTime, end_time: endTime,
    all_day: false, tentative: false, required: false, weekly: false, days: [D.dayOfWeek(startDate)], until: termEnd || '',
  };

  const recurring = editing && event.recurrence === 'weekly';
  const fields = [
    { name: 'title', label: 'Title', type: 'text', full: true, autofocus: true, placeholder: roleOf(store.get('settings')) === 'student' ? 'e.g. CS 101 Lecture (filled from the course if empty)' : `Title (filled from the ${words(store.get('settings')).container} if empty)` },
    { name: 'kind', label: 'Type', type: 'select', options: eventKinds(EVENT_KINDS, store.get('settings'), values.kind) },
    { name: 'category', label: 'Area', type: 'select', options: visibleCategories(CATEGORIES, store.get('settings'), values.category) },
    { name: 'course_id', label: capital(words(store.get('settings')).container), type: 'select', options: [{ value: '', label: `No ${words(store.get('settings')).container}` }, ...courses.map((c) => ({ value: c.id, label: courseName(c) }))], parse: (v) => (v === '' || v == null ? null : Number(v)), show: (v) => COURSE_KINDS.has(v.kind) || v.kind === 'exam' || v.category === 'academic' },
    // An event of kind exam gets reminders only: the countdown and the study sessions come from an assessment.
    { name: 'exam_note', type: 'heading', label: 'Want a countdown and study sessions?', hint: `Add the exam on the ${words(store.get('settings')).container} page instead (Add assessment). An event here only shows in the calendar and reminds you.`, show: (v) => !editing && v.kind === 'exam' && courses.some((c) => isStudyKind(c.kind)) },
    { name: 'location', label: 'Room or place', type: 'text', placeholder: 'e.g. Room 12' },
    { name: 'date', label: recurring ? 'Starts on' : 'Date', type: 'date', required: true },
    { name: 'all_day', label: 'All day', type: 'checkbox' },
    { name: 'start_time', label: 'Starts', type: 'time', show: (v) => !v.all_day },
    { name: 'end_time', label: 'Ends', type: 'time', show: (v) => !v.all_day, hint: 'Earlier than the start means it runs past midnight.' },
    { name: 'weekly', label: roleOf(store.get('settings')) === 'student' ? 'Repeats every week (classes, work hours)' : 'Repeats every week', type: 'checkbox', full: true },
    { name: 'days', label: 'On these days', type: 'days', show: (v) => v.weekly },
    { name: 'until', label: 'Until', type: 'date', show: (v) => v.weekly, hint: termEnd ? `Defaults to the end of term (${D.formatDate(termEnd, 'dmy')}).` : null },
    { name: 'required', label: 'Attendance counts', type: 'checkbox', show: (v) => CLASS_KINDS.has(v.kind) && isTaken(v.course_id) },
    { name: 'tentative', label: 'Tentative (may change, ignored when planning)', type: 'checkbox' },
    { name: 'notes', label: 'Notes', type: 'textarea', rows: 2 },
  ];

  const saved = await formDialog({
    title: editing ? 'Edit event' : 'New event',
    description: recurring ? 'This is a weekly event. Changes apply to every week.' : null,
    fields,
    values,
    submitLabel: editing ? 'Save' : 'Add event',
    size: 'lg',
    extraActions: editing ? (c) => [
      button('Delete', async () => {
        c.close(null);
        const ok = await confirmDialog({
          title: 'Delete this event?',
          message: recurring ? `"${event.title}" repeats weekly. Deleting removes every week of it${TAUGHT_KINDS.has(event.kind) || !isTaken(event.course_id) ? '' : ', including attendance records'}.` : `"${event.title}" will be removed.`,
          confirmLabel: 'Delete',
          danger: true,
        });
        if (!ok) return;
        await api.remove('events', event.id);
        store.emit('events');
        toast('Deleted.');
      }, { variant: 'ghost', icon: 'trash' }),
    ] : null,
    onSubmit: async (v) => {
      const course = v.course_id != null ? store.courseById(v.course_id) : null;
      let title = (v.title || '').trim();
      if (!title && course) title = `${course.code} ${labelFor(eventKinds(EVENT_KINDS, store.get('settings'), v.kind), v.kind)}`.trim();
      if (!title) throw new Error(`Give it a title, or pick a ${words(store.get('settings')).container}.`);
      let startDt;
      let endDt;
      if (v.all_day) {
        startDt = `${v.date}T00:00`;
        endDt = `${v.date}T23:59`;
      } else {
        if (!v.start_time || !v.end_time) throw new Error('Add a start and end time, or tick All day.');
        startDt = `${v.date}T${v.start_time}`;
        endDt = `${v.date}T${v.end_time}`;
        if (endDt <= startDt) endDt = D.addDays(endDt, 1);
      }
      if (v.weekly && (!v.days || !v.days.length)) throw new Error('Pick at least one day for a weekly event.');
      const body = {
        title,
        kind: v.kind,
        category: v.category || '',
        course_id: (COURSE_KINDS.has(v.kind) || v.kind === 'exam' || v.category === 'academic') ? v.course_id : null,
        start: startDt,
        end: endDt,
        all_day: v.all_day ? 1 : 0,
        location: v.location || '',
        notes: v.notes || '',
        confirmed: v.tentative ? 0 : 1,
        required: CLASS_KINDS.has(v.kind) && isTaken(v.course_id) && v.required ? 1 : 0,
        recurrence: v.weekly ? 'weekly' : 'none',
        days_of_week: v.weekly ? v.days : null,
        repeat_until: v.weekly ? (v.until || null) : null,
      };
      return editing ? api.update('events', event.id, body) : api.create('events', body);
    },
  });
  if (saved) {
    store.emit('events');
    if (!editing && saved.recurrence === 'weekly') {
      const n = (saved.days_of_week || []).length;
      toast(`Added. It repeats ${plural(n, 'day')} a week${saved.repeat_until ? ` until ${D.formatDate(saved.repeat_until, 'dm')}` : ''}.`, { tone: 'success' });
    } else {
      toast(editing ? 'Saved.' : 'Added to the calendar.', { tone: 'success' });
    }
  }
  return saved || null;
}
