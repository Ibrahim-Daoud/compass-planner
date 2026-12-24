// Pure helpers for Settings > Moodle (V3 step 4). No DOM, node-tested in tests/web/moodlekit.test.mjs.
// The key itself never reaches the browser: the API only says whether one is stored.

import { formatDateTime } from './dates.js';

const LINK = /moodlemobile:\/\/token=[A-Za-z0-9+/_=%-]+/i;
const CALENDAR = /^https:\/\/[^\s/]+\/calendar\/export_execute\.php\?\S*authtoken=\S+$/i;

/** The steps for getting the key, in plain words (V3-DESIGN 3.2). */
export const CONNECT_STEPS = [
  'Press Open Moodle. A new tab opens. You are already signed in, so there is no password.',
  'In that tab press F12, choose the Network tab and tick Preserve log. Then press F5 to reload the page.',
  'Click the row called launch.php. Under Response Headers, copy the whole value of Location. It starts with moodlemobile://token=',
  'Paste it below and press Connect. Compass checks it with Moodle and keeps the key on this computer, outside its database.',
];

export const CONNECT_NOTES = [
  'If Edge asks to open an app, press Cancel. If Moodle asks you to confirm, confirm.',
  'This is the same key the Moodle phone app uses, so the phone keeps working.',
  'Compass only reads from Moodle. It never submits, posts or changes anything there.',
];

/** The moodlemobile:// link inside whatever was pasted (a header line, quotes, spaces), or ''. */
export function extractLink(text) {
  const found = LINK.exec(String(text ?? ''));
  return found ? found[0] : '';
}

/** True when the text looks like the Moodle calendar export link (https, /calendar/export_execute.php, authtoken). */
export function looksLikeCalendarUrl(text) {
  return CALENDAR.test(String(text ?? '').trim().replace(/^["'<]+|["'>]+$/g, ''));
}

/** What to say when the pasted text is not usable, or '' when it can be sent. */
export function pasteProblem(text) {
  const t = String(text ?? '').trim();
  if (!t) return 'Paste the link first.';
  if (!extractLink(t)) return 'That is not the link. It should start with moodlemobile://token=';
  return '';
}

/** `{state, chip, tone, headline, detail}` for the status block. state: unavailable | connected | disconnected. */
export function statusView(status) {
  const s = status || {};
  if (s.available === false) {
    return {
      state: 'unavailable', chip: 'Off', tone: 'warn',
      headline: 'Moodle is switched off.',
      detail: s.message || "This computer has no secure place Compass can use, so it can't keep a Moodle key safely.",
    };
  }
  if (s.connected) {
    const when = s.connected_at ? `Connected ${formatDateTime(s.connected_at)}. ` : '';
    return {
      state: 'connected', chip: 'Connected', tone: 'success',
      headline: connectedLine(s),
      detail: `${when}The key is kept on this computer, not in Compass's database.`,
    };
  }
  const again = !!s.needs_reconnect;
  return {
    state: 'disconnected', chip: 'Not connected', tone: again ? 'warn' : 'neutral',
    headline: 'Not connected to Moodle.',
    detail: again ? 'The Moodle address changed, so the saved key was not used. Connect Moodle again.' : 'Connect once and Compass can read your deadlines, grades and attendance. It never changes anything on Moodle.',
  };
}

export function connectedLine(status) {
  const s = status || {};
  if (s.user && s.userid) return `Connected as ${s.user} (user ${s.userid}).`;
  if (s.user) return `Connected as ${s.user}.`;
  return 'Connected to Moodle.';
}

/** Short line under the calendar-link field. */
export function fallbackLine(status) {
  return status && status.fallback_ics
    ? 'A calendar link is saved. It gives deadlines only.'
    : 'No calendar link saved.';
}

/** Steps when one-click connect is on: no F12, no copying. */
export const ONE_CLICK_STEPS = [
  'Press Open Moodle. A new tab opens, and you are already signed in.',
  "Your browser asks whether to open Python, which is Compass's small link helper. Choose Open (you can tick Always allow).",
  'A small Compass message confirms it, and this page switches to Connected by itself.',
];

/**
 * Settings view of the moodlemobile:// link handler (GET /api/moodle/handler).
 * Returns { state: 'unavailable'|'other'|'on'|'stale'|'off', text, action: 'setup'|'remove'|null, actionLabel }.
 */
export function handlerView(h) {
  if (!h || !h.available) return { state: 'unavailable', text: '', action: null, actionLabel: '' };
  if (h.other_app) {
    return { state: 'other', text: 'Another app already opens Moodle links on this computer, so Compass leaves it alone. Use the paste steps.', action: null, actionLabel: '' };
  }
  if (h.on && h.current) return { state: 'on', text: 'On. Moodle sign-in links come straight to Compass.', action: 'remove', actionLabel: 'Turn off' };
  if (h.on) return { state: 'stale', text: 'Set up for an older copy of Compass (the folder or Python moved). Repair points it here again.', action: 'setup', actionLabel: 'Repair' };
  return { state: 'off', text: 'Off. You copy the link from the F12 network log yourself.', action: 'setup', actionLabel: 'Set up' };
}

/** True once a status poll shows a connection made after `before` (the connected_at seen when Open Moodle was pressed). */
export function connectedSince(status, before) {
  return !!(status && status.connected && status.connected_at && status.connected_at !== before);
}

// ------------------------------------------------------------------ checking Moodle (V3 step 5)
export { ATTENDANCE_NOTE } from './moodlediffkit.js';

/** "Last checked Sat 17 Oct 15:00." or "Not checked yet." from GET /api/moodle/status. */
export function lastCheckLine(status) {
  const when = status && status.last_check;
  return when ? `Last checked ${formatDateTime(when)}.` : 'Not checked yet.';
}

/** "3 updates are waiting for you." (from status.pending.all), or ''. */
export function pendingLine(status) {
  const n = status && status.pending && Number(status.pending.all);
  if (!n) return '';
  return n === 1 ? '1 update is waiting for you.' : `${n} updates are waiting for you.`;
}

/** Moodle courses that still need a choice (not linked, not ignored). */
export function unmapped(list) {
  return (list || []).filter((c) => c.state === 'unmapped');
}

/** The select value for a Moodle course: '' (not linked), 'ignore', 'keep' (a combined course such as EC 605 + L) or a Compass course id. */
export function mappingValue(c) {
  if (!c) return '';
  if (c.ignored) return 'ignore';
  const n = c.course_ids ? c.course_ids.length : 0;
  if (n > 1) return 'keep';
  return n === 1 ? String(c.course_ids[0]) : '';
}

/** The body of PUT /api/moodle/courses/<id> for a select value; null for 'keep' (nothing to save). */
export function mappingBody(value) {
  if (value === 'keep') return null;
  if (value === 'ignore') return { course_ids: [], ignored: true };
  if (value === '' || value == null) return { course_ids: [], ignored: false };
  return { course_ids: [Number(value)], ignored: false };
}

/** Options for the select: the combined mapping when there is one, not linked, ignore, then each Compass course. */
export function mappingOptions(courses, current) {
  const combined = current && current.course_ids && current.course_ids.length > 1 && !current.ignored
    ? [{ value: 'keep', label: (current.codes || []).join(' + ') }] : [];
  return [
    ...combined,
    { value: '', label: 'Not linked' },
    { value: 'ignore', label: 'Ignore this course' },
    ...(courses || []).filter((c) => !c.archived).map((c) => ({ value: String(c.id), label: c.code })),
  ];
}

/** Chip text and tone for one Moodle course row. */
export function courseStateView(c) {
  if (c.state === 'ignored') return { text: 'Ignored', tone: 'neutral' };
  if (c.state === 'mapped') return { text: (c.codes || []).join(' + '), tone: 'success' };
  return { text: 'Not linked', tone: 'warn' };
}
