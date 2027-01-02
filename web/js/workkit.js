// workkit.js: the sums behind the Work hours page. Pure functions, no DOM.
// A session is { day: 'YYYY-MM-DD', start: datetime|null, minutes, break_min, project, note }.

import * as D from './dates.js';

export const NO_PROJECT = 'No project';

export function fmtMinutes(min) {
  const m = Math.max(0, Math.round(min));
  return m >= 60 ? `${Math.floor(m / 60)}h ${D.pad2(m % 60)}m` : `${m}m`;
}

export const decimalHours = (min) => (min / 60).toFixed(2);

export function clockText(sec) {
  const s = Math.max(0, Math.floor(sec));
  return `${Math.floor(s / 3600)}:${D.pad2(Math.floor((s % 3600) / 60))}:${D.pad2(s % 60)}`;
}

const total = (list) => list.reduce((sum, s) => sum + s.minutes, 0);

/** The week holding `day`: its total, the split by project (largest first) and its days, newest first. */
export function weekView(sessions, day, weekStart) {
  const start = D.weekStart(day, weekStart);
  const end = D.addDays(start, 6);
  const mine = sessions.filter((s) => s.day >= start && s.day <= end);
  const projects = new Map();
  const days = new Map();
  for (const s of mine) {
    projects.set(s.project, (projects.get(s.project) || 0) + s.minutes);
    if (!days.has(s.day)) days.set(s.day, []);
    days.get(s.day).push(s);
  }
  return {
    start,
    end,
    minutes: total(mine),
    byProject: [...projects].map(([project, minutes]) => ({ project, minutes }))
      .sort((a, b) => b.minutes - a.minutes || a.project.localeCompare(b.project)),
    days: [...days.keys()].sort().reverse().map((date) => {
      const list = days.get(date).sort((a, b) => (a.start || '').localeCompare(b.start || '') || a.id - b.id);
      return { date, minutes: total(list), sessions: list };
    }),
  };
}

/** "x left" or "over by x" against a weekly limit in hours; null without one. */
export function limitState(minutes, limitHours) {
  if (!limitHours) return null;
  const max = Math.round(limitHours * 60);
  const over = minutes > max;
  return { over, text: over ? `over by ${fmtMinutes(minutes - max)}` : `${fmtMinutes(max - minutes)} left`, max };
}

export function shiftMonth(month, by) {
  const [y, m] = month.split('-').map(Number);
  const at = y * 12 + (m - 1) + by;
  return `${Math.floor(at / 12)}-${D.pad2((at % 12) + 1)}`;
}

/**
 * One row per week of the month ('YYYY-MM'). Days of the neighbouring months are blank and left out of the totals,
 * but the weekly limit is about the whole week, so `over` counts them. `copy` is the week's seven daily values,
 * tab-separated, to paste into a spreadsheet row, with four decimals: with two, three 20-minute days add up to 0.99. `amount` is null without a rate.
 */
export function monthTable(sessions, month, weekStart, { limit = null, rate = null } = {}) {
  const perDay = new Map();
  for (const s of sessions) perDay.set(s.day, (perDay.get(s.day) || 0) + s.minutes);
  const amountOf = (minutes) => (rate ? (minutes / 60) * rate : null);
  const first = `${month}-01`;
  const next = `${shiftMonth(month, 1)}-01`;
  const rows = [];
  let monthMinutes = 0;
  for (let day = D.weekStart(first, weekStart); day < next; day = D.addDays(day, 7)) {
    let whole = 0;
    const cells = D.weekDays(day, weekStart).map((date) => {
      const inMonth = date >= first && date < next;
      whole += perDay.get(date) || 0;
      return { date, inMonth, minutes: inMonth ? perDay.get(date) || 0 : 0 };
    });
    const minutes = total(cells);
    monthMinutes += minutes;
    rows.push({
      n: rows.length + 1,
      cells,
      minutes,
      over: !!limit && whole > Math.round(limit * 60),
      amount: amountOf(minutes),
      copy: cells.map((c) => (c.minutes ? String(Math.round((c.minutes / 60) * 10000) / 10000) : '')).join('\t'),
    });
  }
  return { rows, minutes: monthMinutes, amount: amountOf(monthMinutes) };
}

/** Plain text to paste into a message or a report. */
export function weeklySummary(name, view) {
  const lines = view.byProject.map((p) => `${p.project || NO_PROJECT}: ${fmtMinutes(p.minutes)} (${decimalHours(p.minutes)} h)`);
  return [
    `${name} hours, ${D.formatDate(view.start, 'dm')} to ${D.formatDate(view.end, 'dmy')}`,
    ...(lines.length ? lines : ['No hours logged.']),
    `Total: ${fmtMinutes(view.minutes)} (${decimalHours(view.minutes)} h)`,
  ].join('\n');
}

/** A warning for hours on a day the user does not work there, else ''. */
export function dayOffWarning(place, date) {
  if (!(place.days_off || []).includes(D.dayOfWeek(date))) return '';
  return `${D.DOW_LONG[D.dayOfWeek(date)]} is a day you do not work at ${place.name}. The hours are kept.`;
}

/** What the edit form, which has no end date, says about the end of a session that runs a day or longer, else ''. */
export function keptEndDate(s) {
  if (!s.start) return '';
  const days = D.diffDays(s.start, s.end);
  if (days < 1 || (days === 1 && s.end.slice(11) < s.start.slice(11))) return '';
  return `It ends ${days === 1 ? 'the next day' : `${days} days after the date`}, and that is kept.`;
}

/** Seconds worked and on break now, counted on from what the server said when it was fetched. */
export function timerNow(timer, fetchedAt, now) {
  const passed = Math.max(0, Math.floor((now - fetchedAt) / 1000));
  return {
    worked: timer.worked_sec + (timer.paused ? 0 : passed),
    onBreak: timer.break_sec + (timer.paused ? passed : 0),
  };
}

/** Whether a timer stopped during a break was cut back to where the break began: not when an earlier end was given. */
export const endsAtBreak = (paused, given, end) => !!paused && !!end && (!given || given.slice(0, 16) > end);

/** The note half typed for the running timer. One kept for another timer (stopped on another device) is not its note. */
export const noteFor = (saved, startedAt) => (typeof saved === 'string' ? saved : saved?.at === startedAt ? saved.text : '');

export function importText(out, name) {
  return [
    out.added ? `Imported ${out.added} ${out.added === 1 ? 'session' : 'sessions'} (${fmtMinutes(out.minutes)}) into ${name}.`
      : `Nothing new to import into ${name}.`,
    out.skipped ? `${out.skipped} already here.` : '',
    out.deleted ? `Left out ${out.deleted} you had deleted.` : '',
    out.empty ? `Left out ${out.empty} with no time.` : '',
  ].filter(Boolean).join(' ');
}

export const parseProjects = (text) => String(text || '').split('\n').map((line) => line.trim()).filter(Boolean);
