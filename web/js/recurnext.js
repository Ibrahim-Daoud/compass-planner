// recurnext.js: pure helpers for undoing a completed weekly task without leaving a duplicate.
// Completing a weekly task makes the server spawn next week's copy (`next_task`). We remember
// that copy so reopening the finished task can remove it, but only when it is clearly untouched.

const KEEP = 40;

/** What we keep about a spawned copy: enough to tell later whether it changed. */
export function entryFor(next) {
  if (!next || next.id === undefined || next.id === null) return null;
  return { id: Number(next.id), title: String(next.title || ''), due: next.due || null };
}

/** Add (or replace) the remembered copy for a completed task; keeps only the newest KEEP. */
export function remember(map, taskId, next) {
  const out = { ...(map || {}) };
  const entry = entryFor(next);
  if (!entry) return out;
  delete out[taskId];
  out[taskId] = entry;
  const keys = Object.keys(out);
  for (const k of keys.slice(0, Math.max(0, keys.length - KEEP))) delete out[k];
  return out;
}

/**
 * Decide what to do with the remembered copy, given the copy as it is now.
 *   'delete'  still a plain to-do with the same title and due: safe to remove
 *   'ask'     it exists but was touched (edited, started, or title/due differ): confirm first
 *   'leave'   done, dropped or delegated: it has had its own life, keep it
 *   'gone'    already deleted
 */
export function verdict(entry, current) {
  if (!entry) return 'none';
  if (!current) return 'gone';
  if (['done', 'dropped', 'delegated'].includes(current.status)) return 'leave';
  const same = String(current.title || '') === entry.title && (current.due || null) === (entry.due || null);
  if (current.status === 'todo' && same) return 'delete';
  return 'ask';
}
