// inboundkit.js: pure helpers behind the Today "Found for you" card and Settings > Email (V3 steps 7-9, D15).
// No DOM, no fetch; node-tested in tests/web/inboundkit.test.mjs.
//
// GET /api/inbound is { unconfirmed: [{ assessment_id, title, course_code, type, due, quote, change, source, log_id }],
//                       recent:      [{ ...the same, change 'moved' }]  (moved by itself in the last 48 h; Undo only),
//                       proposals:   [{ log_id, kind, title, from, date, excerpt, count }] }.
// GET /api/email/status is { enabled, days, outlook: 'unknown'|'ready'|'not_installed'|'no_profile'|'switched_to_new'|
//                            'blocked', message, last_check, read, added, proposals, pending, last_outcome }.

import { formatDateTime } from './dates.js';

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

const SOURCE = { announcement: 'an announcement', email: 'an email', tell: 'pasted text' };
const QUOTE_MAX = 240;

/** Does Today need the card? Only when something was found or is waiting. */
export function isVisible(data) {
  return !!data && ((data.unconfirmed || []).length + (data.recent || []).length + (data.proposals || []).length) > 0;
}

/** "From an announcement" / "From an email", or "Found by Compass" when the source is not known. */
export function sourceLine(kind) {
  return SOURCE[kind] ? `From ${SOURCE[kind]}` : 'Found by Compass';
}

/** The sentence the exam was found in, shortened for the card. */
export function shortQuote(text, max = QUOTE_MAX) {
  const t = String(text || '').replace(/\s+/g, ' ').trim();
  if (!t) return '';
  return t.length <= max ? t : `${t.slice(0, max - 1).trimEnd()}…`;
}

const CHANGE = {
  added: { badge: 'Not confirmed', undo: 'Not an exam', confirm: 'Confirm' },
  moved: { badge: 'Moved', undo: 'Keep the old date', confirm: 'Confirm' },
  postponed: { badge: 'Postponed, date to come', undo: 'Not postponed', confirm: 'OK' },
};

/** One exam Compass added, moved or marked postponed by itself, as the card shows it. */
export function unconfirmedView(item) {
  const due = item && item.due ? formatDateTime(item.due) : '';
  const change = CHANGE[item.change] || CHANGE.added;
  return {
    badge: change.badge,
    undoLabel: change.undo,
    confirmLabel: change.confirm,
    canConfirm: true,
    change: CHANGE[item.change] ? item.change : 'added',
    postponed: item.change === 'postponed',
    id: item.assessment_id,
    title: item.title || '',
    course: item.course_code || '',
    when: due,
    quote: shortQuote(item.quote),
    from: sourceLine(item.source),
    logId: item.log_id || null,
    canUndo: !!item.log_id,
  };
}

/** An exam Compass moved by itself to an explicit date: nothing to confirm, only Undo. */
export function recentView(item) {
  const view = unconfirmedView({ ...item, change: 'moved' });
  return { ...view, badge: 'Moved by Compass', canConfirm: false };
}

/** One proposal waiting for a decision, as the card shows it. */
export function proposalView(p) {
  return {
    logId: p.log_id,
    headline: p.title || (p.kind === 'email' ? 'An email' : 'An announcement'),
    from: [sourceLine(p.kind), p.from].filter(Boolean).join(' · '),
    when: p.date ? formatDateTime(p.date) : '',
    excerpt: shortQuote(p.excerpt, 160),
    count: plural(p.count || 0, 'possible change', 'possible changes'),
  };
}

/** The card's title line. */
export function headline(data) {
  const u = ((data && data.unconfirmed) || []).length;
  const r = ((data && data.recent) || []).length;
  const p = ((data && data.proposals) || []).length;
  const parts = [];
  if (u) parts.push(`${plural(u, 'exam', 'exams')} to confirm`);
  if (r) parts.push(`${plural(r, 'exam', 'exams')} moved for you`);
  if (p) parts.push(`${plural(p, 'message', 'messages')} to review`);
  return parts.join(' · ');
}

/** The body of the PATCH that confirms an exam. */
export function confirmPatch() {
  return { confirmed: 1 };
}

/** What Undo says after the exam is taken out again. */
export function removedMessage(title, change = 'added') {
  const name = title || 'it';
  if (change === 'moved') return `${name} is back on its old date.`;
  if (change === 'postponed') return `${name} is no longer marked postponed.`;
  return `Took ${name} out.`;
}

// ------------------------------------------------------------------ Settings > Email
export const EMAIL_NOTE = 'Compass reads your inbox on this computer through classic Outlook, read only. '
  + 'Nothing is sent, moved, flagged or deleted, and the mail never leaves the laptop.';

export const SETUP_STEPS = [
  'Open classic Outlook once from the Start menu and add your university account. Do not press "Try the new Outlook".',
  'Come back here and press "Check email now". The first read can take a minute.',
  'Turn on "Read email every 30 minutes" if you want it to run by itself.',
];

const OUTLOOK_TEXT = {
  unknown: { text: 'Not checked yet.', tone: 'neutral' },
  ready: { text: 'Classic Outlook is ready.', tone: 'success' },
  not_installed: { text: "Classic Outlook isn't installed. You can still paste an email into Tell Compass.", tone: 'warn' },
  no_profile: { text: 'Classic Outlook has no mail account yet. Open it once and add your university account.', tone: 'warn' },
  switched_to_new: { text: 'Outlook was switched to the new app. Turn the toggle off in the new Outlook.', tone: 'warn' },
  blocked: { text: 'Outlook asked for permission, so nothing was read. Compass will try again.', tone: 'warn' },
};

/** { text, tone } for the status line at the top of the section. */
export function statusView(st) {
  if (!st) return { text: 'Loading…', tone: 'neutral' };
  const base = OUTLOOK_TEXT[st.outlook] || OUTLOOK_TEXT.unknown;
  // Outlook can be "ready" while the last read still failed (it took too long, or was catching up): say that.
  const failed = st.last_outcome && st.last_outcome !== 'ok';
  if (st.message && (base.tone === 'warn' || failed)) return { text: st.message, tone: 'warn' };
  return base;
}

/** "Last checked Sat 17 Oct, 15:00: read 4, added 1, 2 to review" or "Not checked yet". */
export function lastLine(st) {
  if (!st || !st.last_check) return 'Not checked yet.';
  const bits = [];
  if (st.last_outcome === 'ok') {
    bits.push(`read ${st.read || 0}`);
    if (st.added) bits.push(`added ${st.added}`);
    if (st.proposals) bits.push(`${st.proposals} to review`);
  }
  return `Last checked ${formatDateTime(st.last_check)}${bits.length ? `: ${bits.join(', ')}` : ''}.`;
}

/** "Read email every 30 minutes" is on or off. */
export function isOn(st) {
  return !!(st && st.enabled);
}
