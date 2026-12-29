// taskkit.js: shared task UI + actions (used by Today, Tasks, Triage, Calendar, quick add).
// Every write emits a store topic so open views refresh themselves.

import { api } from './api.js';
import { readProfile } from './profilekit.js';
import { visibleCategories } from './modulekit.js';
import { store, currentDay } from './store.js';
import { remember, verdict } from './recurnext.js';
import {
  h, chip, categoryChip, courseChip, dueChip, toast, formDialog, confirmDialog, modal, button,
  CATEGORIES, TASK_KINDS, CONSEQUENCES, icon, copyText, labelFor, local,
} from './ui.js';
import { words, roleOf, capital, taskKinds, defaultTaskKind, roleReason, courseName } from './rolekit.js';
import {
  durationLabel, formatDate, dayOfWeek, DOW_LONG, diffDays, now as nowStr, datePart,
} from './dates.js';

export const ESTIMATES = [10, 15, 25, 30, 45, 50, 60, 75, 90, 120, 180, 240];

/** "#/focus?task=12&minutes=25" — the Focus view reads these params. */
export function focusHref(task, minutes) {
  const p = new URLSearchParams();
  if (task && task.id != null) p.set('task', task.id);
  if (minutes) p.set('minutes', minutes);
  const q = p.toString();
  return `#/focus${q ? `?${q}` : ''}`;
}

export function courseOptions({ empty, keep } = {}) {
  const none = empty ?? `No ${words(store.get('settings')).container}`;
  return [{ value: '', label: none }, ...store.courses({ keep }).map((c) => ({ value: c.id, label: `${courseName(c)}${c.archived ? ' (archived)' : ''}` }))];
}

const toIdOrNull = (v) => (v === '' || v === null || v === undefined ? null : Number(v));

/** Field definitions for the task form. */
export function taskFields({ editing = false, estimate, category = null, courseId, kind = null } = {}) {
  const est = ESTIMATES.includes(Number(estimate)) || !estimate ? ESTIMATES : [...ESTIMATES, Number(estimate)].sort((a, b) => a - b);
  return [
    { name: 'title', label: 'Task', type: 'text', required: true, autofocus: true, full: true, placeholder: 'What needs doing?' },
    { name: 'category', label: 'Area', type: 'select', options: visibleCategories(CATEGORIES, store.get('settings'), category) },
    { name: 'course_id', label: capital(words(store.get('settings')).container), type: 'select', options: courseOptions({ keep: courseId }), parse: toIdOrNull, show: (v) => v.category === 'academic' },
    { name: 'kind', label: 'Type', type: 'select', options: taskKinds(TASK_KINDS, store.get('settings'), kind) },
    { name: 'due', label: 'Due', type: 'datetime', hint: 'Leave empty when there is no real deadline.' },
    { name: 'estimate_min', label: 'Estimate', type: 'select', options: est.map((m) => ({ value: m, label: durationLabel(m) })), parse: Number },
    { name: 'consequence', label: 'If it slips', type: 'select', options: CONSEQUENCES, parse: Number },
    { name: 'planned_date', label: 'Plan for', type: 'date', hint: 'Optional. Compass suggests a day when empty.' },
    { name: 'optional', label: 'Optional (paused on heavy days)', type: 'checkbox' },
    editing ? { name: 'owner', label: 'Delegated to', type: 'text', placeholder: 'Name, if someone else owns it' } : null,
    { name: 'notes', label: 'Notes', type: 'textarea', rows: 3, full: true },
  ].filter(Boolean);
}

function cleanTask(v) {
  const out = { ...v };
  if (out.category !== 'academic') out.course_id = out.course_id ?? null;
  for (const k of ['due', 'planned_date', 'owner']) if (out[k] === '') out[k] = null;
  out.notes = out.notes || ''; // text columns take '' rather than null
  out.optional = out.optional ? 1 : 0;
  return out;
}

/**
 * Create or edit a task in a dialog. Resolves with the saved task or null.
 * defaults: initial values for a new task (e.g. { category: 'club', planned_date: today }).
 */
export async function openTaskDialog(task = null, { defaults = {}, title } = {}) {
  const editing = !!(task && task.id);
  const values = editing ? { ...task } : {
    category: 'academic', kind: defaultTaskKind(store.get('settings')), estimate_min: 25, consequence: 3, optional: false, ...defaults,
  };
  if (!editing && values.category === 'academic' && defaults.consequence === undefined) values.consequence = 4;
  const saved = await formDialog({
    title: title || (editing ? 'Edit task' : 'New task'),
    fields: taskFields({ editing, estimate: values.estimate_min, category: values.category, courseId: values.course_id, kind: values.kind }),
    values,
    submitLabel: editing ? 'Save' : 'Add task',
    extraActions: editing ? (ctrl) => [
      button('Delete', async () => {
        ctrl.close(null);
        await deleteTask(task);
      }, { variant: 'ghost', icon: 'trash' }),
    ] : null,
    onSubmit: async (v) => {
      const body = cleanTask(v);
      return editing ? api.update('tasks', task.id, body) : api.create('tasks', { source: 'manual', status: 'todo', ...body });
    },
  });
  if (saved) {
    store.emit('tasks', { action: editing ? 'update' : 'create', task: saved });
    toast(editing ? 'Saved.' : 'Added. It will show up where it fits.', { tone: 'success' });
  }
  return saved;
}

/** Quick add (keyboard `n`). */
export function quickAdd(defaults = {}) {
  return openTaskDialog(null, { defaults, title: 'Quick add' });
}

const DONE_LINES = ['Done.', 'Done. One less thing.', 'Done. Steady progress.', 'Done. Nice and calm.'];

const NEXT_KEY = 'recur.next';

/** Remember the weekly copy the server made when `taskId` was completed (see reopenTask). */
export function rememberNextTask(taskId, next) {
  if (!next) return;
  local.set(NEXT_KEY, remember(local.get(NEXT_KEY, {}), taskId, next));
}

function forgetNextTask(taskId) {
  const map = { ...local.get(NEXT_KEY, {}) };
  delete map[taskId];
  local.set(NEXT_KEY, map);
}

export async function completeTask(task) {
  const res = await api.post(`tasks/${task.id}/complete`, {});
  rememberNextTask(task.id, res && res.next_task);
  store.emit('tasks', { action: 'complete', task: res });
  toast(...completionToast({ ...task, ...res }));
  return res;
}

/** What `toast` is given once a task is done: a line, and Undo for a tick made by mistake. */
export function completionToast(task, reopen = reopenTask) {
  const line = DONE_LINES[(Number(task.id) || 0) % DONE_LINES.length];
  const undo = async () => {
    try { await reopen(task); } catch (err) { toast(err.message, { tone: 'error' }); }
  };
  return [task.recur === 'weekly' ? `${line} Next week's copy is ready.` : line, { tone: 'success', action: { label: 'Undo', onClick: undo } }];
}

/** The spawned weekly copy of `task`, remembered or (if we never saw it) found by title. */
async function removeSpawnedCopy(task) {
  const entry = (local.get(NEXT_KEY, {}) || {})[task.id];
  if (entry) {
    let current = null;
    try { current = await api.one('tasks', entry.id, { quiet: true }); } catch (err) {
      if (err.status !== 404) throw err;
    }
    const v = verdict(entry, current);
    if (v === 'delete') {
      await api.remove('tasks', entry.id);
    } else if (v === 'ask') {
      const ok = await confirmDialog({
        title: "Remove next week's copy too?",
        message: `"${entry.title}" for next week has been changed since it was made. Remove it so you do not end up with two?`,
        confirmLabel: 'Remove it',
      });
      if (ok) await api.remove('tasks', entry.id);
    }
    forgetNextTask(task.id);
    return;
  }
  // Completed before this page loaded: look for an open weekly copy with the same title.
  let found = [];
  try { found = await api.list('tasks', { title: task.title, recur: 'weekly', status: 'todo,doing' }, { quiet: true }); } catch { return; }
  found = found.filter((t) => t.id !== task.id && t.title === task.title && (!task.due || !t.due || t.due > task.due));
  if (found.length === 1) {
    const ok = await confirmDialog({
      title: "Remove next week's copy too?",
      message: `Marking "${task.title}" not done leaves its next weekly copy open${found[0].due ? ` (due ${formatDate(found[0].due.slice(0, 10), 'dm')})` : ''}. Remove that copy so you do not end up with two?`,
      confirmLabel: 'Remove it',
    });
    if (ok) await api.remove('tasks', found[0].id);
  }
}

/** Undo a completion (sets status back to todo). A weekly task's spawned copy is removed if untouched. */
export async function reopenTask(task) {
  const res = await api.update('tasks', task.id, { status: 'todo', completed_at: null });
  if (task.recur === 'weekly' || res.recur === 'weekly') {
    try { await removeSpawnedCopy(res.recur === 'weekly' ? res : task); } catch (err) {
      toast("Reopened, but next week's copy could not be checked. Look in Tasks for a duplicate.", { tone: 'warn' });
    }
  }
  store.emit('tasks', { action: 'update', task: res });
  return res;
}

function rescheduleLine(date, today) {
  if (!date) return "Rescheduled. That's the system working.";
  const dd = diffDays(today, date);
  const when = dd <= 0 ? 'today' : dd === 1 ? 'tomorrow' : dd < 7 ? DOW_LONG[dayOfWeek(date)].slice(0, 3) : formatDate(date, 'dm');
  return `Rescheduled to ${when}. That's the system working.`;
}

/**
 * POST /api/tasks/<id>/reschedule (or /miss with { missed: true }). The engine picks a
 * realistic day (spread out, never a stacked catch-up day). From the third move on it
 * returns needs_rethink and we offer split / drop / ask for help instead.
 * Server reply: { ...task, reschedule: { date, flag, needs_rethink, message, options } }
 */
export async function rescheduleTask(task, { toDate, quiet = false, missed = false } = {}) {
  const path = missed ? `tasks/${task.id}/miss` : `tasks/${task.id}/reschedule`;
  const res = await api.post(path, toDate && !missed ? { to_date: toDate } : {});
  const info = (res && res.reschedule) || {};
  const saved = res || {};
  const date = info.date || saved.planned_date || toDate;
  store.emit('tasks', { action: 'reschedule', task: saved });
  if (!quiet) {
    if (info.flag === 'no_fit_before_due') {
      toast(info.message || 'Nothing fits before the due date. Keep it small today, or ask for more time.', { tone: 'warn', timeout: 8000 });
    } else if (info.flag === 'past_due') {
      toast(`${rescheduleLine(date, currentDay())} It is already past due, so it went to the next day with room.`, { tone: 'success', timeout: 7000 });
    } else {
      toast(rescheduleLine(date, currentDay()), { tone: 'success' });
    }
    if (info.needs_rethink) await rethinkDialog({ ...task, ...saved }, info.message);
  }
  return saved;
}

/** Offered after three reschedules: split it, drop it, or ask for help. */
export function rethinkDialog(task, message) {
  const guard = { chosen: false }; // double-click guard: one option runs once, whatever else is clicked meanwhile
  const ctrl = modal({
    title: 'This one keeps moving',
    description: message || `"${task.title}" has been moved ${task.reschedule_count || 3} times. That's useful information, not a failure.`,
    size: 'md',
    body: (c) => h('div.stack',
      h('p.muted', 'Usually it means the task is too big, no longer matters, or needs someone else. Pick what fits:'),
      h('div.stack-sm',
        rethinkOption('swap', 'Split it', 'Turn it into two smaller tasks with half the estimate each.', async () => {
          c.close('split');
          await splitTask(task);
        }, guard),
        rethinkOption('x', 'Drop it', 'If it no longer matters, letting it go is a real decision.', async () => {
          c.close('drop');
          await dropTask(task);
        }, guard),
        rethinkOption('mail', 'Ask for help', `Copy a short message you can send to ${roleOf(store.get('settings')) === 'student' ? 'an instructor, TA or teammate' : 'a colleague or teammate'}.`, async () => {
          c.close('help');
          await copyText(helpMessage(task), { success: 'Help message copied. Edit it before sending.' });
        }, guard))),
    footer: (c) => [button('Keep as is', () => c.close('keep'), { variant: 'ghost' })],
  });
  return ctrl.result;
}

function rethinkOption(iconName, title, text, onClick, guard = null) {
  const run = (e) => {
    if (guard) {
      if (guard.chosen) return undefined;
      guard.chosen = true;
      const group = e.currentTarget.parentElement;
      if (group) group.querySelectorAll('button').forEach((btn) => { btn.disabled = true; });
    }
    return onClick(e);
  };
  return h('button.slot-option', { type: 'button', onClick: run },
    h('span.empty-icon', { style: { width: '32px', height: '32px' } }, icon(iconName)),
    h('span.slot-option-main', h('span.strong', title), h('span.small.muted', text)));
}

export function helpMessage(task) {
  const course = store.courseById(task.course_id);
  const name = readProfile(store.get('settings'), local.get('profile', null)).name || '[Your name]';
  return [
    'Hi,',
    '',
    `I'm working on "${task.title}"${course ? ` for ${course.code}` : ''} and I'm stuck on how to move it forward.`,
    'Could you point me to the next step, or let me know a good time to ask a few quick questions?',
    '',
    'Thank you,',
    name,
  ].join('\n');
}

export async function splitTask(task) {
  const half = Math.max(15, Math.round((Number(task.estimate_min) || 50) / 2 / 5) * 5);
  const vals = await formDialog({
    title: 'Split into two',
    description: 'Two smaller steps are easier to start. The original is marked as dropped.',
    fields: [
      { name: 'a', label: 'First part', type: 'text', required: true, full: true, autofocus: true },
      { name: 'b', label: 'Second part', type: 'text', required: true, full: true },
    ],
    values: { a: `${task.title} (part 1)`, b: `${task.title} (part 2)` },
    submitLabel: 'Split',
  });
  if (!vals) return null;
  const base = {
    category: task.category, course_id: task.course_id ?? null, assessment_id: task.assessment_id ?? null,
    kind: task.kind, due: task.due ?? null, consequence: task.consequence, estimate_min: half,
    optional: task.optional ? 1 : 0, source: 'manual', status: 'todo',
  };
  await api.create('tasks', { ...base, title: vals.a });
  await api.create('tasks', { ...base, title: vals.b });
  await api.update('tasks', task.id, { status: 'dropped' });
  store.emit('tasks', { action: 'split' });
  toast('Split into two smaller steps.', { tone: 'success' });
  return true;
}

export async function dropTask(task) {
  const ok = await confirmDialog({
    title: 'Drop this task?',
    message: `"${task.title}" will leave your lists. You can find it again under Dropped.`,
    confirmLabel: 'Drop it',
  });
  if (!ok) return false;
  const res = await api.update('tasks', task.id, { status: 'dropped' });
  store.emit('tasks', { action: 'drop', task: res });
  toast('Dropped. One less thing to carry.', {
    action: { label: 'Undo', onClick: async () => { await api.update('tasks', task.id, { status: 'todo' }); store.emit('tasks'); } },
  });
  return true;
}

export async function deleteTask(task) {
  const ok = await confirmDialog({
    title: 'Delete this task?',
    message: `"${task.title}" will be removed for good. Drop it instead if you might want it later.`,
    confirmLabel: 'Delete',
    danger: true,
  });
  if (!ok) return false;
  await api.remove('tasks', task.id);
  store.emit('tasks', { action: 'delete', id: task.id });
  toast('Deleted.');
  return true;
}

export async function delegateTask(task) {
  const people = (store.get('people') || []).map((p) => p.name).filter(Boolean);
  const vals = await formDialog({
    title: 'Delegate',
    description: 'Who owns this now? It stays visible so you can follow up.',
    fields: [
      people.length
        ? { name: 'owner', label: 'Owner', type: 'select', required: true, options: [{ value: '', label: 'Choose a person' }, ...people, { value: '__other', label: 'Someone else' }] }
        : null,
      { name: 'other', label: people.length ? 'Name' : 'Owner', type: 'text', required: !people.length, autofocus: !people.length,
        show: (v) => !people.length || v.owner === '__other' },
    ].filter(Boolean),
    values: { owner: people.includes(task.owner) ? task.owner : (task.owner ? '__other' : ''), other: people.includes(task.owner) ? '' : (task.owner || '') },
    submitLabel: 'Delegate',
  });
  if (!vals) return null;
  const owner = (!people.length || vals.owner === '__other') ? (vals.other || '').trim() : vals.owner;
  if (!owner) return null;
  vals.owner = owner;
  const res = await api.update('tasks', task.id, { owner: vals.owner, status: 'delegated' });
  store.emit('tasks', { action: 'delegate', task: res });
  toast(`Delegated to ${vals.owner}.`, { tone: 'success' });
  return res;
}

/** PUT /api/dayplans/<date> with partial fields; emits 'dayplan'. */
export async function saveDayPlan(date, partial) {
  const res = await api.put(`dayplans/${date}`, partial);
  store.emit('dayplan', { date, plan: res });
  return res;
}

/** Score pill. */
export function scorePill(score) {
  if (score === null || score === undefined || Number.isNaN(Number(score))) return null;
  return h('span.score', { title: 'Priority score (higher = sooner)' }, Math.round(Number(score)));
}

/** <ul class="reasons"> from an array of strings. */
export function reasonsList(reasons, { label = 'Why this' } = {}) {
  if (!reasons || !reasons.length) return null;
  return h('ul.reasons', { 'aria-label': label }, reasons.map((r) => h('li', roleReason(r, store.get('settings')))));
}

/** Standard chips for a task: area, course, due, estimate, optional, owner, moved count. */
export function taskMeta(task, { now = nowStr(), showCategory = true, showCourse = true, showDue = true } = {}) {
  const course = store.courseById(task.course_id);
  const moved = Number(task.reschedule_count) || 0;
  return [
    showCategory ? categoryChip(task.category) : null,
    showCourse && course ? courseChip(course) : null,
    showDue && task.due && !['done', 'dropped'].includes(task.status) ? dueChip(task.due, now) : null,
    task.estimate_min ? chip(durationLabel(task.estimate_min), { title: 'Estimate' }) : null,
    task.optional ? chip('Optional') : null,
    task.owner ? chip(`With ${task.owner}`, { icon: 'users' }) : null,
    task.recur === 'weekly' ? chip('Weekly', { icon: 'repeat' }) : null,
    moved > 0 ? chip(`Moved ${moved}×`, { title: 'Times rescheduled', icon: 'repeat' }) : null,
    task.status === 'doing' ? chip('In progress', { tone: 'accent' }) : null,
  ].filter(Boolean);
}

export const TASK_STATUSES = [
  { value: 'todo', label: 'To do' },
  { value: 'doing', label: 'Doing' },
  { value: 'done', label: 'Done' },
  { value: 'delegated', label: 'Delegated' },
  { value: 'dropped', label: 'Dropped' },
];

export const statusLabel = (s) => labelFor(TASK_STATUSES, s);

export function isOpen(task) {
  return !['done', 'dropped'].includes(task.status);
}

export function isOverdue(task, now = nowStr()) {
  if (!task.due || !isOpen(task)) return false;
  const due = task.due.length === 10 ? `${task.due}T23:59` : task.due;
  return due < now;
}

/** Planned for a date strictly before today and still open (a "missed" plan). */
export function isStalePlan(task, today = currentDay()) {
  return isOpen(task) && task.planned_date && datePart(task.planned_date) < today;
}

/** Round checkbox-like button that completes a task. */
export function checkButton(task, onDone) {
  const done = task.status === 'done';
  return h('button.check-btn', {
    type: 'button',
    'aria-pressed': String(done),
    'aria-label': done ? `Mark "${task.title}" not done` : `Mark "${task.title}" done`,
    title: done ? 'Mark not done' : 'Mark done',
    onClick: async (e) => {
      const btn = e.currentTarget;
      btn.disabled = true;
      try {
        if (done) await reopenTask(task);
        else {
          btn.setAttribute('aria-pressed', 'true');
          await completeTask(task);
        }
        if (onDone) onDone();
      } catch (err) {
        btn.setAttribute('aria-pressed', String(done));
        toast(err.message || 'Could not update the task.', { tone: 'error' });
      } finally {
        btn.disabled = false;
      }
    },
  }, icon('check', { size: 12 }));
}
