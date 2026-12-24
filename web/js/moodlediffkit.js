// moodlediffkit.js: pure helpers behind the Moodle diff dialog (V3 step 5). No DOM, no fetch, so they are node-tested
// in tests/web/moodlediffkit.test.mjs. moodlediff.js builds the dialog from these.
//
// A run (GET /api/moodle/runs/<id>) is { id, status: 'running'|'ok'|'error', progress, errors: [{message}],
// proposal_id, proposal_status, diff: { checked_at, counts, groups: [{id, title, rows}], gone, notes, history,
// other_section, mapping_needed } }. A row is { key, item, kind, op, name, course_code, summary, warnings, notes,
// error, checked, fields }. The check/uncheck rules are the same as the Tell box's, so they come from tellkit.js.

import { rowState, setChecked, selectedRows, selectedCount } from './tellkit.js';
import { formatDateTime } from './dates.js';

export { rowState, setChecked, selectedRows, selectedCount };

export const POLL_MS = 1000;
export const MAX_POLLS = 240; // four minutes; a check normally takes 10 to 30 seconds

export const ATTENDANCE_NOTE = "Attendance isn't available through Moodle's app service; Compass keeps your own marks.";

/** What the dialog should show for a run: running | error | empty | ready | closed. */
export function runState(run) {
  if (!run) return 'running';
  if (run.status === 'running') return 'running';
  if (run.status === 'error') return 'error';
  const groups = (run.diff && run.diff.groups) || [];
  if (run.proposal_id && run.proposal_status && run.proposal_status !== 'pending') return 'closed';
  return groups.some((g) => g.rows && g.rows.length) ? 'ready' : 'empty';
}

/** Every row of every group, in order, with its group id and a boolean `checked`. */
export function rowsFromRun(run) {
  const groups = (run && run.diff && run.diff.groups) || [];
  return groups.flatMap((g) => (g.rows || []).map((r) => ({
    key: String(r.key),
    group: g.id,
    kind: r.kind,
    op: r.op,
    name: r.name || '',
    course: r.course_code || '',
    summary: r.summary || '',
    warnings: r.warnings || [],
    notes: r.notes || [],
    error: r.error || null,
    checked: !r.error && r.checked !== false,
  })));
}

/** Group headings with their rows: [{id, title, rows}] in the order the server gave them. */
export function groupRows(run, rows) {
  const groups = (run && run.diff && run.diff.groups) || [];
  return groups
    .map((g) => ({ id: g.id, title: g.title, rows: rows.filter((r) => r.group === g.id) }))
    .filter((g) => g.rows.length);
}

/** 'all' | 'some' | 'none' for the rows that can be ticked in a group. */
export function groupState(rows) {
  const tickable = rows.filter((r) => !r.error);
  if (!tickable.length) return 'none';
  const on = tickable.filter((r) => r.checked).length;
  return on === 0 ? 'none' : on === tickable.length ? 'all' : 'some';
}

/** Tick or clear every row of one group (rows with an error stay off). */
export function setGroup(rows, groupId, checked) {
  return rows.map((r) => (r.group === groupId ? { ...r, checked: !!checked && !r.error } : r));
}

/** Label for the group's select-all button. */
export function groupToggleLabel(rows) {
  return groupState(rows) === 'all' ? 'Clear' : 'Select all';
}

/** "Apply", "Apply 1 change", "Apply 8 changes". */
export function applyLabel(rows) {
  const n = selectedCount(rows);
  if (!n) return 'Apply';
  return n === 1 ? 'Apply 1 change' : `Apply ${n} changes`;
}

/** The keys to send to POST /api/moodle/runs/<id>/apply. */
export function selectedKeys(rows) {
  return selectedRows(rows).map((r) => r.key);
}

/** Store topics to emit after an apply, so open views reload what they show. */
export function topicsFor(rows) {
  const topics = new Set();
  for (const r of rows) {
    if (r.op === 'set_course') topics.add('courses');
    else { topics.add('assessments'); topics.add('tasks'); }
  }
  return [...topics];
}

export function changeCount(n) {
  return n === 1 ? '1 change made.' : `${n} changes made.`;
}

// ------------------------------------------------------------------ text
const plural = (n, one, many) => `${n} ${n === 1 ? one : many}`;

/** "2 new deadlines, 1 change, 3 submitted or graded" for the head of the dialog. */
export function summaryLine(counts) {
  const c = counts || {};
  const parts = [];
  if (c.new) parts.push(plural(c.new, 'new deadline', 'new deadlines'));
  if (c.link) parts.push(plural(c.link, 'match', 'matches'));
  if (c.changed) parts.push(plural(c.changed, 'change', 'changes'));
  const done = (c.submitted || 0) + (c.graded || 0);
  if (done) parts.push(`${done} submitted or graded`);
  if (c.total) parts.push(plural(c.total, 'course total', 'course totals'));
  return parts.join(', ');
}

/** "Checked Sat 17 Oct 15:00" (a Compass wall-time string), or ''. */
export function checkedLine(diff) {
  return diff && diff.checked_at ? `Checked ${formatDateTime(diff.checked_at)}` : '';
}

export function emptyLine(run) {
  return run && run.auto && run.auto.count ? 'Nothing else to review.' : 'Nothing new. Compass matches Moodle.';
}

/** What a check added by itself (D14): { count, items: [{title}], undo_available, undone, error } from run.auto. */
export function autoLine(run) {
  const auto = run && run.auto;
  if (!auto || !auto.count) return '';
  const titles = (auto.items || []).slice(0, 3).map((i) => i.title).join(', ');
  const more = auto.count > 3 ? ` and ${auto.count - 3} more` : '';
  const head = auto.count === 1 ? 'Added 1 new deadline from Moodle' : `Added ${auto.count} new deadlines from Moodle`;
  return auto.undone ? `${head}, then undone.` : `${head}: ${titles}${more}.`;
}

export function closedLine(run) {
  const state = run && run.proposal_status;
  if (state === 'applied') return 'Those updates were already applied.';
  if (state === 'undone') return 'Those updates were applied and then undone.';
  return 'Those updates were put aside. Check Moodle again to see them.';
}

/** "12 older or finished items were left out." (work that was handed in and is past its date is not listed). */
export function historyLine(diff) {
  const n = (diff && diff.history) || 0;
  if (!n) return '';
  return n === 1 ? '1 older or finished item was left out.' : `${n} older or finished items were left out.`;
}

/** Moodle courses Compass could not link: one calm sentence, or ''. */
export function mappingLine(diff) {
  const list = (diff && diff.mapping_needed) || [];
  if (!list.length) return '';
  const names = list.slice(0, 3).map((c) => c.name).join(', ');
  const more = list.length > 3 ? ` and ${list.length - 3} more` : '';
  const one = list.length === 1;
  return `${plural(list.length, 'Moodle course isn\'t', 'Moodle courses aren\'t')} linked to a Compass course yet (${names}${more}). `
    + `Link ${one ? 'it' : 'them'}, or ignore ${one ? 'it' : 'them'}, in Settings > Moodle.`;
}

/** Items Moodle no longer lists, as short lines. They are shown, never removed. */
export function goneLines(diff) {
  return ((diff && diff.gone) || []).map((g) => g.title);
}

/** The message for a failed check: the first error, in plain words. */
export function errorText(run) {
  const list = (run && run.errors) || [];
  const first = list.find((e) => e && e.message);
  return first ? first.message : 'The check did not finish. Nothing was changed.';
}

/** Functions that failed while the rest worked: one line each, or []. */
export function partialErrors(run) {
  if (!run || run.status !== 'ok') return [];
  return (run.errors || []).filter((e) => e && e.message).map((e) => (e.what ? `${e.what}: ${e.message}` : e.message));
}

export function progressText(run) {
  return (run && run.progress) || 'Starting';
}

/** Should the poll loop stop? */
export function pollDone(run, polls) {
  return !!run && run.status !== 'running' || polls >= MAX_POLLS;
}

/** Second-person line under the dialog title. */
export function introLine() {
  return 'Nothing changes until you press Apply. You can undo it afterwards.';
}

/** Group heading text with the row count: "New deadlines (3)". */
export function groupHeading(group) {
  return `${group.title} (${group.rows.length})`;
}

/** The toast after Undo, from POST /api/assistant/undo. */
export function undoMessage(result) {
  const undone = (result && result.undone) ? result.undone.length : 0;
  const kept = (result && result.kept) ? result.kept : [];
  if (kept.length && !undone) return kept.map((k) => k.reason).join(' ');
  const base = undone === 1 ? 'Undone.' : `Undone: ${undone} changes.`;
  return kept.length ? `${base} ${kept.map((k) => k.reason).join(' ')}` : base;
}
