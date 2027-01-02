// Tasks: every task, grouped by due date or by area, with filters, inline status,
// score + reasons on expand, delegate, and bulk "reschedule realistically".
// Data: GET /api/tasks?scored=1 (score, reasons and course_code come from the engine).

import { api, asList } from '../api.js';
import { store, currentDay, withoutArchived } from '../store.js';
import {
  h, mount, button, iconButton, chip, pageHeader, emptyState, errorState, loading, toast,
  segmented, selectEl, input, icon, local, debounce, plural, categoryColor, confirmDialog,
  CATEGORIES,
} from '../ui.js';
import { words, roleReason, filterChips } from '../rolekit.js';
import * as D from '../dates.js';
import { awaitingMarkIds, runningExamIds } from '../examkit.js';
import {
  taskMeta, reasonsList, scorePill, completeTask, rememberNextTask, rescheduleTask, openTaskDialog, quickAdd,
  delegateTask, dropTask, deleteTask, checkButton, focusHref, TASK_STATUSES, isOpen,
} from '../taskkit.js';

const OPEN = new Set(['todo', 'doing', 'delegated']);

const DEFAULT_FILTERS = { status: 'open', group: 'due', cats: [], course: '', q: '' };

export async function render(root, ctx) {
  const saved = local.get('tasks.filters', {}) || {};
  const f = { ...DEFAULT_FILTERS, ...saved, q: '' };
  if (ctx.query.get('category')) f.cats = [ctx.query.get('category')];
  if (ctx.query.get('course')) f.course = ctx.query.get('course');
  const ui = { open: new Set(), selecting: false, selected: new Set(), archived: false };
  const isArchived = (id) => Boolean(store.courseById(id)?.archived);
  // A link to an archived course (#/tasks?course=ID) shows its tasks; a filter saved before it was archived is dropped.
  if (isArchived(f.course)) {
    if (ctx.query.get('course')) ui.archived = true; else f.course = '';
  }
  const live = (list) => (ui.archived ? list : withoutArchived(list, store.courses({ includeArchived: true })));
  let tasks = [];
  let exams = []; // the upcoming assessments, to know which exam is running
  let running = new Set(); // their ids, worked out each time the list is drawn
  let listEl = null;
  let bulkEl = null;

  const persist = () => local.set('tasks.filters', { status: f.status, group: f.group, cats: f.cats, course: f.course });

  async function load() {
    const [rows, upcoming] = await Promise.all([
      api.get('tasks', { scored: 1 }),
      api.list('assessments', { status: 'upcoming' }, { quiet: true }).catch(() => []), // Tasks works without them
    ]);
    tasks = asList(rows);
    exams = upcoming;
  }

  async function refresh({ quiet = false } = {}) {
    if (!quiet) mount(root, header(), loading('Loading tasks', { lines: 6 }));
    try {
      await load();
      if (ctx.signal.aborted) return;
      if (!quiet || !listEl) drawAll(); else drawList();
    } catch (err) {
      if (ctx.signal.aborted) return;
      mount(root, header(), errorState(err, () => refresh(), { title: 'Tasks did not load.' }));
    }
  }

  const soft = debounce(() => refresh({ quiet: true }), 150);
  for (const t of ['tasks', 'assessments', 'courses', 'dayplan']) store.on(t, soft, { signal: ctx.signal });

  await refresh();
  return () => soft.cancel();

  // ------------------------------------------------------------- header
  function header() {
    return pageHeader({
      title: 'Tasks',
      subtitle: 'Everything in one place. Scores explain the order; they are not a verdict.',
      actions: [button('New task', () => quickAdd(f.cats.length === 1 ? { category: f.cats[0] } : {}), { variant: 'primary', icon: 'plus', size: 'sm', title: 'New task (n)' })],
    });
  }

  function toolbar() {
    const search = input({ type: 'search', placeholder: 'Search tasks', value: f.q, 'aria-label': 'Search tasks' });
    search.addEventListener('input', debounce(() => { f.q = search.value; drawList(); }, 120));
    const courseSel = selectEl([{ value: '', label: `All ${words(store.get('settings')).containers}` }, ...store.courses({ includeArchived: ui.archived }).map((c) => ({ value: c.id, label: c.archived ? `${c.code} (archived)` : c.code }))], f.course, { 'aria-label': `Filter by ${words(store.get('settings')).container}`, class: 'input-sm' });
    courseSel.style.width = 'auto';
    courseSel.addEventListener('change', () => { f.course = courseSel.value; persist(); drawList(); });

    const catRow = h('div.cat-filter', { role: 'group', 'aria-label': 'Filter by area' }, filterChips(CATEGORIES, store.get('settings'), tasks, f.cats).map((c) => h('button.cat-toggle', {
      type: 'button',
      style: { '--c': categoryColor(c.value) },
      'aria-pressed': String(f.cats.includes(c.value)),
      onClick: (e) => {
        const i = f.cats.indexOf(c.value);
        if (i >= 0) f.cats.splice(i, 1); else f.cats.push(c.value);
        e.currentTarget.setAttribute('aria-pressed', String(f.cats.includes(c.value)));
        persist();
        drawList();
      },
    }, h('span.chip-dot'), c.label)));

    return h('div.stack-sm', { style: { marginBottom: 'var(--s-8)' } },
      h('div.tasks-toolbar',
        h('div.tasks-search', icon('search', { size: 14 }), search),
        segmented({
          label: 'Status', size: 'sm', value: f.status,
          options: [{ value: 'open', label: 'Open' }, { value: 'done', label: 'Done' }, { value: 'dropped', label: 'Dropped' }, { value: 'all', label: 'All' }],
          onChange: (v) => { f.status = v; persist(); drawList(); },
        }),
        segmented({
          label: 'Group by', size: 'sm', value: f.group,
          options: [{ value: 'due', label: 'By date' }, { value: 'category', label: 'By area' }],
          onChange: (v) => { f.group = v; persist(); drawList(); },
        }),
        courseSel,
        h('span.spacer'),
        button(ui.selecting ? 'Done selecting' : 'Select', () => {
          ui.selecting = !ui.selecting;
          ui.selected.clear();
          drawAll();
        }, { size: 'sm', variant: ui.selecting ? 'secondary' : 'ghost', icon: ui.selecting ? 'check' : 'tasks' })),
      catRow);
  }

  function drawAll() {
    listEl = h('div.stack-sm');
    bulkEl = h('div');
    mount(root, header(), toolbar(), listEl, bulkEl);
    drawList();
  }

  // -------------------------------------------------------------- data
  /** The tasks the filters ask for, archived courses' included. */
  function matching() {
    const q = f.q.trim().toLowerCase();
    return tasks.filter((t) => {
      if (f.status === 'open' && !OPEN.has(t.status)) return false;
      if (f.status === 'done' && t.status !== 'done') return false;
      if (f.status === 'dropped' && t.status !== 'dropped') return false;
      if (f.cats.length && !f.cats.includes(t.category)) return false;
      if (f.course && String(t.course_id) !== String(f.course)) return false;
      if (q && !(`${t.title} ${t.notes || ''} ${t.course_code || ''} ${t.owner || ''}`.toLowerCase().includes(q))) return false;
      return true;
    });
  }

  /** Tasks of archived courses are left out until asked for; they are never changed by that. */
  function archivedNote() {
    const matches = matching();
    const n = matches.length - withoutArchived(matches, store.courses({ includeArchived: true })).length;
    if (!n) return null;
    return h('div.row',
      h('span.small.muted', ui.archived ? `Showing ${plural(n, 'task')} from archived ${words(store.get('settings')).containers}.` : `${plural(n, 'task')} from archived ${words(store.get('settings')).containers} ${n === 1 ? 'is' : 'are'} hidden.`),
      button(ui.archived ? 'Hide them' : 'Show them', () => {
        ui.archived = !ui.archived;
        ui.selected.clear();
        if (!ui.archived && isArchived(f.course)) { f.course = ''; persist(); }
        drawAll();
      }, { size: 'sm', variant: 'ghost' }));
  }

  function groups(list) {
    const now = D.now();
    const today = currentDay();
    const byScore = (a, b) => (b.score || 0) - (a.score || 0) || D.compareISO(a.due, b.due);
    if (f.status === 'done') {
      return [{ key: 'done', label: 'Done', items: list.sort((a, b) => D.compareISO(b.completed_at, a.completed_at)) }];
    }
    if (f.group === 'category') {
      return CATEGORIES.map((c) => ({ key: c.value, label: c.label, color: categoryColor(c.value), items: list.filter((t) => t.category === c.value).sort(byScore) }))
        .filter((g) => g.items.length);
    }
    const g = {
      overdue: { key: 'overdue', label: 'Past due', hint: 'Give each a realistic new day.', items: [] },
      stale: { key: 'stale', label: 'Planned on an earlier day', hint: 'These did not happen yet. That is fine; reschedule them.', items: [] },
      unmarked: { key: 'unmarked', label: 'Not marked yet', hint: 'The date has passed. Mark it submitted or missed on Today.', items: [] },
      today: { key: 'today', label: 'Today', items: [] },
      tomorrow: { key: 'tomorrow', label: 'Tomorrow', items: [] },
      week: { key: 'week', label: 'Next 7 days', items: [] },
      later: { key: 'later', label: 'Later', items: [] },
      none: { key: 'none', label: 'No date', items: [] },
      closed: { key: 'closed', label: 'Closed', items: [] },
    };
    const tomorrow = D.addDays(today, 1);
    const weekEnd = D.addDays(today, 7);
    const unmarked = awaitingMarkIds(exams, now, store.courses({ includeArchived: true }));
    for (const t of list) {
      const open = isOpen(t);
      const due = t.due ? (t.due.length === 10 ? `${t.due}T23:59` : t.due) : null;
      const when = due ? D.datePart(due) : (t.planned_date || null);
      if (!open) g.closed.items.push(t);
      else if (running.has(t.assessment_id)) g.today.items.push(t); // nothing to reschedule during the exam
      else if (unmarked.has(t.assessment_id)) g.unmarked.items.push(t);
      else if (due && due < now) g.overdue.items.push(t);
      else if (t.planned_date && t.planned_date < today) g.stale.items.push(t);
      else if (t.planned_date === today || when === today) g.today.items.push(t);
      else if (when === tomorrow || t.planned_date === tomorrow) g.tomorrow.items.push(t);
      else if (when && when <= weekEnd) g.week.items.push(t);
      else if (when) g.later.items.push(t);
      else g.none.items.push(t);
    }
    for (const k of Object.keys(g)) g[k].items.sort(k === 'later' ? (a, b) => D.compareISO(a.due || a.planned_date, b.due || b.planned_date) : byScore);
    return Object.values(g).filter((x) => x.items.length);
  }

  // -------------------------------------------------------------- list
  function drawList() {
    if (!listEl) return;
    running = runningExamIds(exams, D.now());
    const list = live(matching());
    const gs = groups(list);
    if (!list.length) {
      const anyFilter = f.cats.length || f.course || f.q;
      mount(listEl, emptyState({
        icon: f.status === 'open' ? 'leaf' : 'inbox',
        title: f.status === 'open' ? (anyFilter ? 'Nothing matches these filters' : 'No open tasks') : 'Nothing here',
        message: f.status === 'open' && !anyFilter ? 'A clear list. Add something with New task, or enjoy it.' : 'Try clearing a filter.',
      }), archivedNote());
    } else {
      mount(listEl, gs.map(groupSection), archivedNote());
    }
    drawBulk();
  }

  function groupSection(g) {
    const canBulk = (g.key === 'overdue' || g.key === 'stale') && g.items.length > 1;
    return h('section.task-group', { 'aria-label': g.label },
      h('div.task-group-head',
        g.color ? h('span.chip-dot', { style: { color: g.color } }) : null,
        h('h2.group-heading', g.label),
        h('span.task-group-count', String(g.items.length)),
        g.hint ? h('span.small.subtle', { style: { fontWeight: 400 } }, g.hint) : null,
        h('span.spacer'),
        canBulk ? button('Reschedule all realistically', () => bulkReschedule(g.items), { size: 'sm', variant: 'quiet', icon: 'repeat' }) : null),
      h('div', g.items.map(taskRow)));
  }

  function statusSelect(t) {
    const sel = selectEl(TASK_STATUSES, t.status, { class: 'input-sm', 'aria-label': `Status of ${t.title}` });
    sel.style.width = '112px';
    sel.addEventListener('change', async () => {
      const next = sel.value;
      try {
        if (next === 'done') await completeTask(t);
        else if (next === 'delegated') {
          const res = await delegateTask(t);
          if (!res) sel.value = t.status;
        } else if (next === 'dropped') {
          const ok = await dropTask(t);
          if (!ok) sel.value = t.status;
        } else {
          await api.update('tasks', t.id, { status: next });
          store.emit('tasks');
        }
      } catch (err) {
        sel.value = t.status;
        toast(err.message, { tone: 'error' });
      }
    });
    return sel;
  }

  function taskRow(t) {
    const open = ui.open.has(t.id);
    const now = D.now();
    const inExam = isOpen(t) && running.has(t.assessment_id);
    const reasons = inExam ? [] : t.reasons || []; // the score's reasons would call it overdue
    const toggle = () => {
      if (ui.open.has(t.id)) ui.open.delete(t.id); else ui.open.add(t.id);
      drawList();
    };
    const selectBox = ui.selecting ? h('input.task-select', {
      type: 'checkbox',
      checked: ui.selected.has(t.id),
      'aria-label': `Select ${t.title}`,
      onChange: (e) => {
        if (e.currentTarget.checked) ui.selected.add(t.id); else ui.selected.delete(t.id);
        drawBulk();
      },
    }) : null;
    return h('div', { class: ['task-row', open && 'is-open', t.status === 'done' && 'is-done'] },
      h('div.task-row-line',
        selectBox,
        t.status === 'dropped' ? h('span', { style: { width: '20px' } }) : checkButton(t),
        h('div.task-row-main',
          h('button.task-title-btn', { type: 'button', 'aria-expanded': String(open), onClick: toggle }, t.title),
          h('div.task-row-meta', taskMeta(t, { now, showDue: !inExam }), inExam ? chip('Exam in progress', { tone: 'accent', icon: 'clock' }) : null)),
        h('div.task-row-side',
          isOpen(t) ? h('span', { title: reasons.map((r) => roleReason(r, store.get('settings'))).join(' · ') || null }, scorePill(t.score)) : null,
          statusSelect(t))),
      open ? h('div.task-row-detail',
        reasons.length ? h('div.stack-xs', h('span.small.strong', 'Why this score'), reasonsList(reasons)) : null,
        t.notes ? h('p.small.muted', { style: { whiteSpace: 'pre-wrap' } }, t.notes) : null,
        t.planned_date ? h('p.small.muted', `Planned for ${D.formatDate(t.planned_date, 'long')}`) : null,
        h('div.row',
          isOpen(t) ? button('Focus', () => { location.hash = focusHref(t, store.setting('block_min', 25)); }, { size: 'sm', icon: 'play', variant: 'primary' }) : null,
          button('Edit', () => openTaskDialog(t), { size: 'sm', icon: 'edit' }),
          isOpen(t) ? button('Reschedule realistically', () => rescheduleTask(t), { size: 'sm', icon: 'repeat' }) : null,
          isOpen(t) ? button(t.owner ? 'Change owner' : 'Delegate', () => delegateTask(t), { size: 'sm', variant: 'ghost', icon: 'users' }) : null,
          isOpen(t) ? button('Drop', () => dropTask(t), { size: 'sm', variant: 'ghost', icon: 'x' }) : null,
          t.status === 'dropped' ? button('Restore', async () => { await api.update('tasks', t.id, { status: 'todo' }); store.emit('tasks'); toast('Restored.'); }, { size: 'sm', variant: 'ghost' }) : null,
          h('span.spacer'),
          iconButton('trash', `Delete ${t.title}`, () => deleteTask(t), { size: 'sm' }))) : null);
  }

  // -------------------------------------------------------------- bulk
  function drawBulk() {
    if (!bulkEl) return;
    if (!ui.selecting || !ui.selected.size) {
      mount(bulkEl);
      return;
    }
    const chosen = live(tasks).filter((t) => ui.selected.has(t.id));
    const open = chosen.filter(isOpen);
    mount(bulkEl, h('div.bulk-bar', { role: 'region', 'aria-label': 'Bulk actions' },
      h('span.strong', `${chosen.length} selected`),
      h('span.spacer'),
      button('Reschedule realistically', () => bulkReschedule(open), { size: 'sm', icon: 'repeat', variant: 'primary', disabled: !open.length }),
      button('Mark done', async () => {
        for (const t of open) {
          // eslint-disable-next-line no-await-in-loop
          const done = await api.post(`tasks/${t.id}/complete`, {});
          rememberNextTask(t.id, done && done.next_task);
        }
        ui.selected.clear();
        store.emit('tasks');
        toast(`${plural(open.length, 'task')} done.`, { tone: 'success' });
      }, { size: 'sm', icon: 'check', disabled: !open.length }),
      button('Drop', async () => {
        const ok = await confirmDialog({ title: `Drop ${plural(open.length, 'task')}?`, message: 'They leave your lists. You can restore them from Dropped.', confirmLabel: 'Drop' });
        if (!ok) return;
        for (const t of open) {
          // eslint-disable-next-line no-await-in-loop
          await api.update('tasks', t.id, { status: 'dropped' });
        }
        ui.selected.clear();
        store.emit('tasks');
        toast('Dropped. Less to carry.');
      }, { size: 'sm', variant: 'ghost', disabled: !open.length }),
      button('Clear', () => { ui.selected.clear(); drawList(); }, { size: 'sm', variant: 'ghost' })));
  }

  async function bulkReschedule(list) {
    if (!list.length) return;
    let rethink = 0;
    const dates = [];
    for (const t of list) {
      // Sequential on purpose: each move sees the previous ones, so they spread out.
      // eslint-disable-next-line no-await-in-loop
      const res = await rescheduleTask(t, { quiet: true });
      if (res && res.reschedule) {
        if (res.reschedule.needs_rethink) rethink += 1;
        dates.push(res.reschedule.date);
      }
    }
    ui.selected.clear();
    const spread = new Set(dates).size;
    toast(`Rescheduled ${plural(list.length, 'task')} across ${plural(spread || 1, 'day')}. That's the system working.${rethink ? ` ${rethink} of them ${rethink === 1 ? 'has' : 'have'} moved 3 or more times; open ${rethink === 1 ? 'it' : 'them'} to split, drop or ask for help.` : ''}`, { tone: 'success', timeout: rethink ? 9000 : 5000 });
  }
}
