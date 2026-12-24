// moodlecardkit.js: pure helpers behind the Today "Moodle" card (V3 step 6, D14). No DOM, no fetch, node-tested in
// tests/web/moodlecardkit.test.mjs. today.js builds the card from these.
//
// GET /api/moodle/daily is { visible, state: 'off'|'ok'|'offline'|'expired'|'error', via: 'key'|'ics'|null, last_check,
// message, run_id, added: { log_id, count, items: [{assessment_id, title, course_code, type, due}], undo_available,
// run_id } | null, review: { count, run_id, proposal_id } | null }.

import { formatDateTime } from './dates.js';

export { undoMessage } from './moodlediffkit.js';

export const SETTINGS_HREF = '#/settings?section=moodle';

const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** Should Today draw the card at all? Not connected, or nothing to say, means no card. */
export function isVisible(card) {
  return !!card && card.visible === true && card.state !== 'off';
}

/** "Added from Moodle: 2" or ''. */
export function addedHeadline(card) {
  const n = card && card.added ? card.added.count : 0;
  return n ? `Added from Moodle: ${n}` : '';
}

/** One added item as { title, due }: "SW 614 L Lab 7", "due Sun 25 Oct, 23:59". */
export function itemView(item) {
  const due = item && item.due ? formatDateTime(item.due) : '';
  return { title: (item && item.title) || '', due: due ? `due ${due}` : '' };
}

/** The items shown under the headline, and how many more there are. */
export function shownItems(card, max = 6) {
  const items = (card && card.added && card.added.items) || [];
  return { items: items.slice(0, max).map(itemView), more: Math.max(0, items.length - max) };
}

/** Whether the batch can still be undone from the card. */
export function canUndo(card) {
  return !!(card && card.added && card.added.undo_available && card.added.log_id);
}

/** "3 updates to review" / "1 update to review", or ''. */
export function reviewLine(card) {
  const n = card && card.review ? card.review.count : 0;
  return n ? `${plural(n, 'update', 'updates')} to review` : '';
}

/** "Last checked Sat 17 Oct, 15:00" or "Not checked yet". */
export function lastCheckLine(card) {
  return card && card.last_check ? `Last checked ${formatDateTime(card.last_check)}` : 'Not checked yet';
}

/** A calm sentence for the way Moodle was read, only when it is not the usual way. */
export function viaNote(card) {
  return card && card.via === 'ics' ? 'Read from your calendar link, so only deadlines.' : '';
}

/** The offline / expired / other-trouble notice: { tone, title, detail, action } or null when all is well. */
export function problem(card) {
  if (!card) return null;
  if (card.state === 'offline') {
    return { tone: 'quiet', title: "Couldn't reach Moodle", detail: 'Compass will try again later. Nothing was changed.', action: null };
  }
  if (card.state === 'expired') {
    return {
      tone: 'warn', title: 'Your Moodle key expired',
      detail: "New deadlines won't appear until you reconnect. It takes about two minutes.",
      action: { label: 'Reconnect in Settings', href: SETTINGS_HREF },
    };
  }
  if (card.state === 'error') {
    return { tone: 'quiet', title: "The last Moodle check didn't finish", detail: card.message || 'Nothing was changed.', action: null };
  }
  return null;
}

/** The card's title. */
export function cardTitle() {
  return 'Moodle';
}
