// dates.js: pure date helpers. No DOM, no globals except the clock in now()/todayStr().
//
// Every value in Compass is local wall time stored as a string:
//   date      "YYYY-MM-DD"
//   datetime  "YYYY-MM-DDTHH:MM"   (seconds tolerated on input, never produced)
// Arithmetic treats wall time as if it were UTC ("wall ms"), so results never
// depend on the machine's time zone or DST rules.
// Day of week everywhere: 0 = Sunday ... 6 = Saturday. Weeks start on the week_start setting (0 = Sunday, 1 = Monday, 6 = Saturday), passed in by callers.

export const DOW_SHORT = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
export const DOW_LONG = ['Sunday', 'Monday', 'Tuesday', 'Wednesday', 'Thursday', 'Friday', 'Saturday'];
export const DOW_LETTER = ['S', 'M', 'T', 'W', 'T', 'F', 'S'];
export const MONTH_SHORT = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
export const MONTH_LONG = ['January', 'February', 'March', 'April', 'May', 'June', 'July', 'August',
  'September', 'October', 'November', 'December'];

const MIN = 60000;
const DAY_MIN = 1440;
const RE = /^(\d{4})-(\d{2})-(\d{2})(?:[T ](\d{2}):(\d{2})(?::(\d{2}))?)?$/;

export const pad2 = (n) => String(n).padStart(2, '0');

export function isDateStr(s) {
  return typeof s === 'string' && /^\d{4}-\d{2}-\d{2}$/.test(s);
}

export function isDateTimeStr(s) {
  return typeof s === 'string' && /^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2})?$/.test(s);
}

/** True when the string carries a time part. */
export function hasTime(s) {
  return isDateTimeStr(s);
}

/** Wall-clock milliseconds for a date or datetime string, or NaN. */
export function wallMs(s) {
  if (typeof s !== 'string') return NaN;
  const m = RE.exec(s.trim());
  if (!m) return NaN;
  const [, y, mo, d, hh = '0', mm = '0'] = m;
  const ms = Date.UTC(+y, +mo - 1, +d, +hh, +mm);
  // Reject impossible dates such as 2026-02-31.
  const back = new Date(ms);
  if (back.getUTCMonth() !== +mo - 1 || back.getUTCDate() !== +d) return NaN;
  return ms;
}

/** Inverse of wallMs. withTime=false returns a date string. */
export function fromWallMs(ms, withTime = true) {
  const d = new Date(ms);
  const date = `${d.getUTCFullYear()}-${pad2(d.getUTCMonth() + 1)}-${pad2(d.getUTCDate())}`;
  return withTime ? `${date}T${pad2(d.getUTCHours())}:${pad2(d.getUTCMinutes())}` : date;
}

/** Normalise any accepted input to canonical form ("YYYY-MM-DD" or "YYYY-MM-DDTHH:MM"). */
export function normalize(s) {
  const ms = wallMs(s);
  if (Number.isNaN(ms)) return null;
  return fromWallMs(ms, hasTime(s));
}

/** Local Date object (for the Date API). Prefer the string helpers. */
export function toDate(s) {
  const m = typeof s === 'string' ? RE.exec(s.trim()) : null;
  if (!m) return null;
  const [, y, mo, d, hh = '0', mm = '0'] = m;
  return new Date(+y, +mo - 1, +d, +hh, +mm);
}

/** Date object -> "YYYY-MM-DD" using local fields. */
export function toDateStr(d) {
  return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`;
}

/** Date object -> "YYYY-MM-DDTHH:MM" using local fields. */
export function toDateTimeStr(d) {
  return `${toDateStr(d)}T${pad2(d.getHours())}:${pad2(d.getMinutes())}`;
}

/** Current local datetime string. */
export function now() {
  return toDateTimeStr(new Date());
}

/** Current local date string. */
export function todayStr() {
  return toDateStr(new Date());
}

export function datePart(s) {
  return typeof s === 'string' ? s.slice(0, 10) : '';
}

export function timePart(s) {
  return hasTime(s) ? s.slice(11, 16) : '';
}

export function joinDateTime(date, time) {
  return time ? `${datePart(date)}T${time}` : datePart(date);
}

/** Add n days; keeps the input's format (date stays date, datetime stays datetime). */
export function addDays(s, n) {
  const ms = wallMs(s);
  if (Number.isNaN(ms)) return null;
  return fromWallMs(ms + n * DAY_MIN * MIN, hasTime(s));
}

/** Add n minutes; always returns a datetime. */
export function addMinutes(s, n) {
  const ms = wallMs(s);
  if (Number.isNaN(ms)) return null;
  return fromWallMs(ms + n * MIN, true);
}

/** Minutes from a to b (b later => positive). */
export function diffMinutes(a, b) {
  return Math.round((wallMs(b) - wallMs(a)) / MIN);
}

/** Calendar days from a to b, ignoring time of day. */
export function diffDays(a, b) {
  return Math.round((wallMs(datePart(b)) - wallMs(datePart(a))) / (DAY_MIN * MIN));
}

/** 0 = Sunday ... 6 = Saturday. */
export function dayOfWeek(s) {
  const ms = wallMs(datePart(s));
  return Number.isNaN(ms) ? NaN : new Date(ms).getUTCDay();
}

/** The first day of the week (start: 0 = Sunday, 1 = Monday, 6 = Saturday) on or before the given date. */
export function weekStart(s, start = 0) {
  const d = datePart(s);
  return addDays(d, -((dayOfWeek(d) - start + 7) % 7));
}

/** Seven date strings for the week containing s, beginning on `start` (0 = Sunday, 1 = Monday, 6 = Saturday). */
export function weekDays(s, start = 0) {
  const first = weekStart(s, start);
  return Array.from({ length: 7 }, (_, i) => addDays(first, i));
}

export function isSameDay(a, b) {
  return datePart(a) === datePart(b);
}

/** Compare two ISO strings of the same shape; null/empty sorts last. */
export function compareISO(a, b) {
  if (!a && !b) return 0;
  if (!a) return 1;
  if (!b) return -1;
  return a < b ? -1 : a > b ? 1 : 0;
}

/** "HH:MM" -> minutes after midnight. */
export function timeToMin(t) {
  const m = /^(\d{1,2}):(\d{2})/.exec(t || '');
  return m ? +m[1] * 60 + +m[2] : NaN;
}

/** Minutes after midnight -> "HH:MM". wrap=true folds 24:30 to 00:30. */
export function minToTime(min, wrap = true) {
  let m = Math.round(min);
  if (wrap) m = ((m % DAY_MIN) + DAY_MIN) % DAY_MIN;
  return `${pad2(Math.floor(m / 60))}:${pad2(m % 60)}`;
}

/** Minutes after midnight for a datetime string. */
export function minuteOfDay(s) {
  return timeToMin(timePart(s));
}

/**
 * The day you are "living in". When sleep time is after midnight (e.g. 00:30)
 * and it is now 00:10, you are still in yesterday's day.
 */
export function logicalToday(nowStr, sleepTime = '00:30', wakeTime = '08:00') {
  const d = datePart(nowStr);
  const sleep = timeToMin(sleepTime);
  const wake = timeToMin(wakeTime);
  const cur = minuteOfDay(nowStr);
  if (!Number.isNaN(sleep) && !Number.isNaN(wake) && sleep <= wake && cur < sleep) {
    return addDays(d, -1);
  }
  return d;
}

/**
 * Format a date or datetime.
 *   'short'   Fri 16 Oct          (default)
 *   'long'    Friday, 16 October
 *   'full'    Friday, 16 October 2026
 *   'dm'      16 Oct
 *   'dmy'     16 Oct 2026
 *   'weekday' Fri
 *   'iso'     2026-10-16
 */
export function formatDate(s, style = 'short') {
  const d = datePart(s);
  const ms = wallMs(d);
  if (Number.isNaN(ms)) return '';
  const dt = new Date(ms);
  const day = dt.getUTCDate();
  const mon = dt.getUTCMonth();
  const dow = dt.getUTCDay();
  const year = dt.getUTCFullYear();
  switch (style) {
    case 'long': return `${DOW_LONG[dow]}, ${day} ${MONTH_LONG[mon]}`;
    case 'full': return `${DOW_LONG[dow]}, ${day} ${MONTH_LONG[mon]} ${year}`;
    case 'dm': return `${day} ${MONTH_SHORT[mon]}`;
    case 'dmy': return `${day} ${MONTH_SHORT[mon]} ${year}`;
    case 'weekday': return DOW_SHORT[dow];
    case 'iso': return d;
    default: return `${DOW_SHORT[dow]} ${day} ${MONTH_SHORT[mon]}`;
  }
}

/** "09:00" from a datetime string ('' for a date-only string). */
export function formatTime(s) {
  return timePart(s);
}

/** "Fri 16 Oct, 09:00" (or just the date for a date-only string). */
export function formatDateTime(s) {
  const d = formatDate(s);
  return hasTime(s) ? `${d}, ${timePart(s)}` : d;
}

/** "09:00–10:15". Adds the end date when the range spans days other than past midnight. */
export function formatRange(start, end) {
  if (!start) return '';
  if (!end) return timePart(start);
  const days = diffDays(start, end);
  if (days > 1) return `${formatDateTime(start)} – ${formatDateTime(end)}`;
  return `${timePart(start)}–${timePart(end)}`;
}

/** "25 min", "1 h", "1 h 30 min". */
export function durationLabel(min) {
  const m = Math.max(0, Math.round(Number(min) || 0));
  if (m < 60) return `${m} min`;
  const h = Math.floor(m / 60);
  const r = m % 60;
  return r ? `${h} h ${r} min` : `${h} h`;
}

/**
 * Short relative label for a due date or start time, from the point of view of `nowStr`.
 * Datetime targets:  "now", "in 45 min", "in 20 h", "tomorrow 09:00", "Tue 09:00", "in 12 d",
 *                    "overdue 30 min", "overdue 5 h", "overdue 2 d".
 * Date targets:      "today", "tomorrow", "Tue", "in 12 d", "overdue 2 d".
 */
export function relative(target, nowStr = now()) {
  if (!target || Number.isNaN(wallMs(target))) return '';
  const dd = diffDays(nowStr, target);
  if (!hasTime(target)) {
    if (dd < 0) return `overdue ${-dd} d`;
    if (dd === 0) return 'today';
    if (dd === 1) return 'tomorrow';
    if (dd < 7) return DOW_SHORT[dayOfWeek(target)];
    return `in ${dd} d`;
  }
  const m = diffMinutes(nowStr, target);
  if (m < 0) {
    const a = -m;
    if (a < 60) return `overdue ${a} min`;
    if (a < DAY_MIN) return `overdue ${Math.floor(a / 60)} h`;
    return `overdue ${Math.floor(a / DAY_MIN)} d`;
  }
  if (m < 1) return 'now';
  if (m < 60) return `in ${m} min`;
  if (m < DAY_MIN) return `in ${Math.floor(m / 60)} h`;
  if (dd === 1) return `tomorrow ${timePart(target)}`;
  if (dd < 7) return `${DOW_SHORT[dayOfWeek(target)]} ${timePart(target)}`;
  return `in ${dd} d`;
}

/**
 * Bucket for colouring due dates:
 *   'overdue' | 'soon' (<= 24 h) | 'near' (<= 72 h) | 'week' (<= 7 d) | 'later' | 'none'
 * Date-only targets count as due at 23:59 that day.
 */
export function dueState(target, nowStr = now()) {
  if (!target || Number.isNaN(wallMs(target))) return 'none';
  const t = hasTime(target) ? target : `${target}T23:59`;
  const m = diffMinutes(nowStr, t);
  if (m < 0) return 'overdue';
  if (m <= DAY_MIN) return 'soon';
  if (m <= 3 * DAY_MIN) return 'near';
  if (m <= 7 * DAY_MIN) return 'week';
  return 'later';
}

/** "Good morning" / "Good afternoon" / "Good evening" / "Late night" */
export function greeting(nowStr = now()) {
  const m = minuteOfDay(nowStr);
  if (m < 5 * 60) return 'Late night';
  if (m < 12 * 60) return 'Good morning';
  if (m < 17 * 60) return 'Good afternoon';
  return 'Good evening';
}

/** Lead time in minutes -> compact token: 4320 -> "3d", 120 -> "2h", 15 -> "15m", 90 -> "90m". */
export function formatLead(min) {
  const m = Math.round(Number(min) || 0);
  if (m > 0 && m % DAY_MIN === 0) return `${m / DAY_MIN}d`;
  if (m > 0 && m % 60 === 0) return `${m / 60}h`;
  return `${m}m`;
}

export function formatLeadList(list) {
  return (Array.isArray(list) ? list : []).map(formatLead).join(' ');
}

/**
 * Parse "3d 1d 2h 15m" (commas or spaces; bare numbers are minutes) into minutes,
 * sorted largest first, duplicates removed. Returns null when any token is invalid.
 */
export function parseLeadList(text) {
  const tokens = String(text || '').split(/[\s,;]+/).filter(Boolean);
  const out = [];
  for (const t of tokens) {
    const m = /^(\d+(?:\.\d+)?)\s*(d|h|m|min)?$/i.exec(t);
    if (!m) return null;
    const n = parseFloat(m[1]);
    const unit = (m[2] || 'm').toLowerCase();
    const mins = Math.round(unit === 'd' ? n * DAY_MIN : unit === 'h' ? n * 60 : n);
    if (mins <= 0) return null;
    if (!out.includes(mins)) out.push(mins);
  }
  return out.sort((a, b) => b - a);
}

/** Round a datetime down to the step (minutes), e.g. 30. */
export function floorTo(s, step = 30) {
  const ms = wallMs(s);
  const stepMs = step * MIN;
  return fromWallMs(Math.floor(ms / stepMs) * stepMs, true);
}

/** True when [aStart, aEnd) and [bStart, bEnd) overlap. */
export function overlaps(aStart, aEnd, bStart, bEnd) {
  return wallMs(aStart) < wallMs(bEnd) && wallMs(bStart) < wallMs(aEnd);
}
