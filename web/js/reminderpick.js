// reminderpick.js: pure choice of which reminders to show now, hold for later, or drop silently.
// No DOM, no fetch (unit-tested). reminders.js feeds it the polled list.

export const LATE_GRACE_MS = 15 * 60 * 1000;

/** One group per thing being reminded about: the same item (and occurrence) with several leads. */
export function groupKey(rem) {
  const raw = rem.raw || {};
  const src = raw.source || rem.kind;
  const ref = raw.ref_id ?? raw.id ?? rem.title;
  return `${src}:${ref}:${rem.when || ''}`;
}

/**
 * Sort polled reminders into three piles. `rems` are normalised ({key, fireAt, when, raw, ...});
 * `wallMs` turns a wall-time string into ms; `skip(key)` is true for reminders already fired or timed.
 *
 *   showNow   fire these now (at most one per item when the item is still ahead)
 *   silent    mark fired without showing
 *   schedule  [{ rem, delayMs }] to set a timer for (due within `scheduleWithinMs`)
 *
 * A late lead (already past) for an item whose target time is still ahead is not dropped: the most
 * recent one is shown ("SW 612 Quiz 3 in 30 min") and the older leads for that item go silent.
 * A reminder more than the grace period late whose target has passed (or is unknown) goes silent.
 */
export function selectReminders(rems, nowMs, { wallMs, skip = () => false, graceMs = LATE_GRACE_MS, scheduleWithinMs = 6 * 60 * 1000 } = {}) {
  const showNow = [];
  const silent = [];
  const schedule = [];
  const pastByGroup = new Map();
  for (const rem of rems) {
    if (!rem.fireAt || skip(rem.key)) continue;
    const fireMs = wallMs(rem.fireAt);
    if (Number.isNaN(fireMs)) continue;
    const ms = fireMs - nowMs;
    if (ms > 0) {
      if (ms < scheduleWithinMs) schedule.push({ rem, delayMs: ms });
      continue;
    }
    const targetMs = rem.when ? wallMs(rem.when) : NaN;
    const targetAhead = Number.isFinite(targetMs) && targetMs > nowMs;
    if (targetAhead) {
      const g = groupKey(rem);
      if (!pastByGroup.has(g)) pastByGroup.set(g, []);
      pastByGroup.get(g).push({ rem, fireMs });
    } else if (ms > -graceMs) {
      showNow.push(rem);
    } else {
      silent.push(rem);
    }
  }
  for (const list of pastByGroup.values()) {
    list.sort((a, b) => a.fireMs - b.fireMs || (a.rem.key < b.rem.key ? -1 : 1));
    const latest = list.pop();
    showNow.push(latest.rem);
    for (const o of list) silent.push(o.rem);
  }
  return { showNow, silent, schedule };
}
