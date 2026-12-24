// Career: goals you are weighing (certifications, courses, programmes), one weekly skill habit, and a gate
// for new opportunities. Everything here is optional. A live course is NEVER put on the calendar unless
// "I registered" is pressed (and confirmed). State lives in settings.career = { goals: [...], habit: {name, minutes_per_week} }
// (PATCH /api/settings). Data: /api/settings, /api/events, /api/tasks, /api/stats/week, /api/focus,
// /api/opportunities and POST /api/opportunities/<id>/gate.

import { api, asList, saveSettings } from '../api.js';
import { store, currentDay } from '../store.js';
import {
  h, mount, button, iconButton, linkButton, chip, card, pageHeader, emptyState, asyncSection, toast, formDialog,
  confirmDialog, modal, selectEl, field, daysPicker, dueChip, icon, local, plural, progressBar, input,
} from '../ui.js';
import * as D from '../dates.js';
import { focusHref, quickAdd, isOpen, completeTask } from '../taskkit.js';
import { phrases, roleReason } from '../rolekit.js';

const GOAL_STATUS = {
  considering: { label: 'Still deciding', tone: 'neutral' },
  registered: { label: 'Registered', tone: 'success' },
  declined: { label: 'Not now', tone: 'neutral' },
  done: { label: 'Done', tone: 'success' },
};
const CHECKS = [
  { key: 'coursework', phrase: 'workCheck' }, // worded by role
  { key: 'afford', text: 'I can afford it without stress.' },
  { key: 'hours', text: 'I have the hours each week.' },
  { key: 'need', text: 'I need it soon, for a deadline or an application.' },
  { key: 'keep', text: 'I would really follow it through.' },
];
const VERDICT = {
  accept_ok: { label: 'OK to say yes', tone: 'success' },
  wait: { label: 'Wait for now', tone: 'info' },
  decline_recommended: { label: 'Better to decline', tone: 'warn' },
};
const KINDS = ['Competition', 'Workshop', 'Internship', 'Research', 'Club or event', 'Course', 'Other'];

export async function render(root, ctx) {
  const say = phrases(store.get('settings'));
  const kindLabel = (k) => (k === 'Course' ? say.courseKind : k);
  const goals = asyncSection(async () => ({ career: await readCareer() }), (d) => goalsBody(d.career), { loadingLabel: 'Loading', lines: 4 });
  const habit = asyncSection(loadHabit, (d) => habitBody(d), { loadingLabel: 'Loading this week', lines: 3 });
  const gate = asyncSection(loadOpportunities, (d) => gateBody(d), { loadingLabel: 'Loading opportunities', lines: 3 });
  store.on('settings', () => { goals.reload({ quiet: true }); habit.reload({ quiet: true }); }, { signal: ctx.signal });
  for (const t of ['tasks', 'focus']) store.on(t, () => habit.reload({ quiet: true }), { signal: ctx.signal });
  for (const t of ['opportunities', 'courses', 'assessments']) store.on(t, () => gate.reload({ quiet: true }), { signal: ctx.signal });

  mount(root,
    pageHeader({
      title: 'Career',
      subtitle: 'Goals you are considering, a skill to keep warm, and new opportunities. All of it is optional.',
      actions: [button('Add a goal', () => goalDialog(null), { variant: 'primary', size: 'sm', icon: 'plus' })],
    }),
    h('div.stack-lg',
      h('div.callout', icon('shield'), h('p', say.comesFirst)),
      h('div.layout-split',
        h('div.stack-lg',
          card({ title: 'Goals I am considering', subtitle: say.goalsSubtitle, body: goals, id: 'goals' }),
          card({ title: 'Opportunity gate', subtitle: say.gateSubtitle, body: gate, id: 'gate' })),
        h('div.stack-lg',
          card({ title: 'Weekly skill habit', subtitle: 'One light session a week is plenty.', body: habit })))));

  // ------------------------------------------------------------ goals
  async function readCareer() {
    let career = store.setting('career', null);
    if (!career) {
      try { career = (await api.get('settings')).career; } catch { career = null; }
    }
    career = career && typeof career === 'object' ? career : {};
    return {
      goals: Array.isArray(career.goals) ? career.goals : [],
      habit: { name: '', minutes_per_week: 25, ...(career.habit || {}) },
    };
  }

  function saveCareer(career) { return saveSettings({ career }); }
  function replaceGoal(career, goal) { return { ...career, goals: career.goals.map((g) => (g.id === goal.id ? goal : g)) }; }
  function newId() { return `g${Date.now().toString(36)}${Math.random().toString(36).slice(2, 5)}`; }

  function liveRange(c) {
    const d = c.live_dates || [];
    if (!d.length) return c.self_paced ? 'Self-paced' : 'Self-paced or dates not set';
    const first = D.formatDate(d[0], 'short');
    const last = D.formatDate(d[d.length - 1], 'short');
    return `${d.length === 1 ? first : `${first} to ${last}`}, ${(c.live_time || [])[0] || ''} to ${(c.live_time || [])[1] || ''}`;
  }

  function costText(c) {
    if (c.cost == null || c.cost === '') return 'Not set';
    return `${Number(c.cost).toLocaleString('en-US')}${c.currency ? ` ${c.currency}` : ''}`;
  }

  function goalsBody(career) {
    if (!career.goals.length) {
      return emptyState({
        icon: 'briefcase', compact: true, title: 'No goals yet',
        message: say.goalsEmpty,
        action: button('Add a goal', () => goalDialog(null), { variant: 'primary', size: 'sm', icon: 'plus' }),
      });
    }
    return h('div.stack-lg', career.goals.map((g) => goalBlock(career, g)));
  }

  function goalBlock(career, c) {
    const st = c.status === 'registered' && c.self_paced ? { label: 'Self-paced', tone: 'info' } : (GOAL_STATUS[c.status] || GOAL_STATUS.considering);
    const head = h('div.stack-sm',
      h('div.row-between', h('h3.h4', c.name), chip(st.label, { tone: st.tone })),
      c.decide_by && c.status === 'considering' ? h('div.row', h('span.small.muted', 'Decide by'), chip(D.formatDate(c.decide_by, 'short')), dueChip(c.decide_by)) : null,
      h('dl.career-facts',
        h('div', h('dt', 'When'), h('dd', liveRange(c))),
        h('div', h('dt', 'Cost'), h('dd.num', costText(c))),
        h('div', h('dt', 'Provider'), h('dd', c.provider || 'Not set'))),
      c.notes ? h('p.small.muted', c.notes) : null);
    const edit = h('div.row', button('Edit details', () => goalDialog(c), { size: 'sm', variant: 'ghost', icon: 'edit' }));

    if (c.status === 'registered') {
      return h('section.stack', { 'aria-label': c.name }, head,
        c.self_paced
          ? h('div.callout.callout-accent', icon('repeat'), h('div.stack-sm',
            h('p', `Self-paced it is. Two optional sessions a week are in your tasks. Skip them freely when ${say.demanding}.`),
            h('div.row', linkButton('Open tasks', '#/tasks?category=career', { size: 'sm' }),
              button('Mark done', () => setStatus(career, c, 'done'), { size: 'sm', variant: 'secondary', icon: 'check' }),
              button('Change my mind', () => reopen(career, c), { size: 'sm', variant: 'ghost' }))))
          : h('div.callout.callout-accent', icon('calendar'), h('div.stack-sm',
            h('p', (c.event_ids || []).length ? 'You are registered. The sessions are on your calendar as confirmed events.' : 'You are registered.'),
            h('div.row', linkButton('Open calendar', '#/calendar', { size: 'sm' }),
              button('Mark done', () => setStatus(career, c, 'done'), { size: 'sm', variant: 'secondary', icon: 'check' }),
              button('Change my mind', () => reopen(career, c), { size: 'sm', variant: 'ghost' })))),
        edit);
    }
    if (c.status === 'done') {
      return h('section.stack', { 'aria-label': c.name }, head,
        h('div.callout', icon('check'), h('div.stack-sm', h('p', 'Finished. Well done.'),
          h('div', button('Reopen', () => reopen(career, c), { size: 'sm' })))),
        edit);
    }
    if (c.status === 'declined') {
      return h('section.stack', { 'aria-label': c.name }, head,
        h('div.callout', icon('leaf'), h('div.stack-sm', h('p', 'Parked for now. Nothing was added to your calendar or tasks. You can come back any time.'),
          h('div', button('Reconsider', () => reopen(career, c), { size: 'sm' })))),
        edit);
    }
    const hasLive = (c.live_dates || []).length > 0;
    return h('section.stack', { 'aria-label': c.name }, head, checklist(c),
      h('div.stack-sm',
        h('div.row',
          button('I registered', () => registered(career, c), { icon: 'check', title: hasLive ? 'Adds the live sessions to your calendar' : 'Marks it as registered' }),
          button('Plan self-paced sessions', () => selfPaced(career, c), { icon: 'repeat', title: 'Adds two optional weekly study tasks' }),
          button('Not now', () => setStatus(career, c, 'declined'), { variant: 'ghost' })),
        h('p.xs.subtle', hasLive ? 'Live sessions stay off your calendar until you press "I registered".' : 'Nothing is added to your calendar or tasks until you press a button.')),
      edit);
  }

  function checklist(c) {
    const key = `career.checks.${c.id}`;
    const state = local.get(key, {}) || {};
    return h('fieldset.career-checks',
      h('legend.small.strong', 'Questions to settle first'),
      CHECKS.map((q) => {
        const box = h('input.checkbox-input', { type: 'checkbox', checked: !!state[q.key] });
        box.addEventListener('change', () => { state[q.key] = box.checked; local.set(key, state); });
        return h('label.checkbox', box, h('span', q.phrase ? say[q.phrase] : q.text));
      }),
      h('p.xs.subtle', 'There is no right score. Just notice which way your answers lean.'));
  }

  async function setStatus(career, c, status) {
    await saveCareer(replaceGoal(career, { ...c, status }));
    toast(status === 'declined' ? 'Parked. Nothing was added to your calendar or tasks.' : 'Saved.', { tone: 'success' });
  }

  async function registered(career, c) {
    const dates = c.live_dates || [];
    const [st, en] = c.live_time || ['18:00', '21:00'];
    if (!dates.length) {
      await saveCareer(replaceGoal(career, { ...c, status: 'registered', self_paced: false }));
      toast('Marked as registered.', { tone: 'success' });
      return;
    }
    let clashes = [];
    try {
      const cal = asList(await api.get('calendar', { from: dates[0], to: dates[dates.length - 1] }, { quiet: true }));
      clashes = cal.filter((x) => x.source === 'event' && x.confirmed && !x.all_day
        && dates.some((d) => D.overlaps(`${d}T${st}`, `${d}T${en}`, x.start, x.end)));
    } catch { clashes = []; }
    const ctrl = modal({
      title: 'Add the live sessions to your calendar?',
      size: 'md',
      body: h('div.stack',
        h('p.muted', `Only press yes if you have registered with ${c.provider || 'the provider'}. This adds ${plural(dates.length, 'confirmed session')}:`),
        h('ul.list', dates.map((d) => h('li.list-item', h('span.list-item-title', D.formatDate(d, 'full')), h('span.small.muted.num', `${st} to ${en}`)))),
        clashes.length ? h('div.callout', icon('info'), h('div.stack-xs',
          h('p.strong', `${plural(clashes.length, 'thing')} already ${clashes.length === 1 ? 'sits' : 'sit'} in those slots:`),
          h('ul', clashes.map((x) => h('li', `${x.title}, ${D.formatDate(x.start, 'short')} ${D.timePart(x.start)}`))))) : null),
      footer: (cc) => [
        button('Not yet', () => cc.close(false), { variant: 'ghost' }),
        button('Yes, I registered', () => cc.close(true), { variant: 'primary', attrs: { autofocus: true } }),
      ],
    });
    if (!(await ctrl.result)) return;
    const created = [];
    try {
      for (const d of dates) {
        const ev = await api.create('events', {
          title: `${c.name} (live)`, category: 'career', kind: 'course', course_id: null,
          start: `${d}T${st}`, end: `${d}T${en}`, all_day: 0, recurrence: 'none', location: '',
          notes: c.provider || '', confirmed: 1, required: 0,
        });
        created.push(ev.id);
      }
    } catch (err) {
      await Promise.allSettled(created.map((id) => api.remove('events', id)));
      throw err;
    }
    await saveCareer(replaceGoal(career, { ...c, status: 'registered', self_paced: false, event_ids: created }));
    store.emit('events');
    toast(`Done. ${plural(created.length, 'session')} added to your calendar.`, { tone: 'success' });
  }

  async function selfPaced(career, c) {
    const picker = daysPicker([1, 3], null, { label: 'Study days' });
    const ctrl = modal({
      title: 'Plan self-paced sessions',
      size: 'md',
      body: h('div.stack',
        h('p.muted', 'This creates two optional weekly study tasks of about 40 minutes. They are easy to skip, and the planner pauses them on heavy days.'),
        field('Which two days?', picker, { hint: 'Pick exactly two. You can move them later in Tasks.' })),
      footer: (cc) => [
        button('Cancel', () => cc.close(false), { variant: 'ghost' }),
        button('Add the two sessions', () => {
          if (picker.getValue().length !== 2) { toast('Pick exactly two days.', { tone: 'info' }); return; }
          cc.close(true);
        }, { variant: 'primary' }),
      ],
    });
    if (!(await ctrl.result)) return;
    const days = picker.getValue();
    const today = currentDay();
    const created = [];
    try {
      for (const [i, dow] of days.entries()) {
        let date = D.addDays(today, 1);
        while (D.dayOfWeek(date) !== dow) date = D.addDays(date, 1);
        const t = await api.create('tasks', {
          title: `${c.name} self-paced study, session ${i + 1} of 2`, category: 'career', kind: 'study', consequence: 2,
          estimate_min: 40, optional: 1, recur: 'weekly', recur_dow: dow, planned_date: date, status: 'todo', source: 'manual',
          notes: `Optional. Skip freely when ${say.demanding}.`,
        });
        created.push(t.id);
      }
    } catch (err) {
      await Promise.allSettled(created.map((id) => api.remove('tasks', id)));
      throw err;
    }
    await saveCareer(replaceGoal(career, { ...c, status: 'registered', self_paced: true, task_ids: created }));
    store.emit('tasks');
    toast('Two optional sessions are in your tasks. Skip them freely.', { tone: 'success' });
  }

  async function reopen(career, c) {
    const ids = c.self_paced ? c.task_ids : c.event_ids;
    if (c.status === 'registered' && ids && ids.length) {
      const kind = c.self_paced ? 'tasks' : 'events';
      const ok = await confirmDialog({
        title: 'Change your mind?',
        message: kind === 'events' ? `This removes the ${plural(ids.length, 'session')} from your calendar and reopens the decision.` : `This removes the ${plural(ids.length, 'study task')} and reopens the decision.`,
        confirmLabel: 'Remove and reopen',
      });
      if (!ok) return;
      await Promise.allSettled(ids.map((id) => api.remove(kind, id)));
      store.emit(kind);
    }
    await saveCareer(replaceGoal(career, { ...c, status: 'considering', self_paced: false, event_ids: [], task_ids: [] }));
    toast('Back to deciding. No rush.', { tone: 'success' });
  }

  async function goalDialog(c) {
    const editing = !!c;
    const career = await readCareer();
    const dates = (c && c.live_dates) || [];
    const saved = await formDialog({
      title: editing ? 'Edit goal' : 'Add a goal',
      fields: [
        { name: 'name', label: 'Name', type: 'text', required: true, full: true, autofocus: true, placeholder: say.goalExample },
        { name: 'provider', label: 'Provider', type: 'text', full: true },
        { name: 'cost', label: 'Cost', type: 'number', min: 0, step: 'any' },
        { name: 'currency', label: 'Currency', type: 'text', placeholder: 'e.g. USD, EUR, SAR' },
        { name: 'decide_by', label: 'Decide by', type: 'date' },
        { name: 'first_day', label: 'Live sessions: first day (optional)', type: 'date', hint: 'Leave empty for a self-paced goal.' },
        { name: 'day_count', label: 'Number of days', type: 'number', min: 1, max: 14 },
        { name: 'start', label: 'Starts', type: 'time' },
        { name: 'end', label: 'Ends', type: 'time' },
        { name: 'notes', label: 'Notes', type: 'textarea', rows: 2 },
      ],
      values: {
        name: c ? c.name : '', provider: c ? c.provider : '', cost: c && c.cost != null ? c.cost : null, currency: c ? c.currency : '',
        decide_by: c ? c.decide_by : '', first_day: dates[0] || '', day_count: dates.length || 1,
        start: (c && (c.live_time || [])[0]) || '18:00', end: (c && (c.live_time || [])[1]) || '21:00', notes: c ? c.notes : '',
      },
      extraActions: editing ? (ctl) => [button('Delete', async () => {
        ctl.close(null);
        const ok = await confirmDialog({ title: 'Delete this goal?', message: `"${c.name}" will be removed from the list. Events or tasks already added stay where they are.`, confirmLabel: 'Delete', danger: true });
        if (!ok) return;
        await saveCareer({ ...career, goals: career.goals.filter((g) => g.id !== c.id) });
        toast('Deleted.');
      }, { variant: 'ghost', icon: 'trash' })] : null,
      onSubmit: async (v) => {
        if (v.end && v.start && v.end <= v.start) throw new Error('The end time must be after the start time.');
        const live = v.first_day ? Array.from({ length: Math.max(1, Math.min(14, v.day_count || 1)) }, (_, i) => D.addDays(v.first_day, i)) : [];
        const goal = {
          ...(c || { id: newId(), status: 'considering', self_paced: false, event_ids: [], task_ids: [] }),
          name: v.name.trim(), provider: v.provider || '', cost: v.cost ?? null, currency: v.currency || '',
          decide_by: v.decide_by || '', live_dates: live, live_time: [v.start || '18:00', v.end || '21:00'], notes: v.notes || '',
        };
        await saveCareer(editing ? replaceGoal(career, goal) : { ...career, goals: [...career.goals, goal] });
        return true;
      },
    });
    if (saved) toast(editing ? 'Saved. The calendar is unchanged.' : 'Goal added.', { tone: 'success' });
  }

  // ------------------------------------------------------------ weekly skill habit
  async function loadHabit() {
    const week = D.weekStart(currentDay());
    const end = D.addDays(week, 6);
    const career = await readCareer();
    const name = (career.habit.name || '').trim().toLowerCase();
    if (!name) return { week, end, stats: {}, tasks: [], sessions: [], career };
    const [stats, tasks, focus] = await Promise.all([
      api.get('stats/week', { start: week }),
      api.get('tasks').then(asList),
      api.get('focus', { from: week, to: end }).then(asList),
    ]);
    const mine = tasks.filter((t) => t.category !== 'academic' && `${t.title} ${t.notes || ''}`.toLowerCase().includes(name));
    const ids = new Set(mine.map((t) => t.id));
    return { week, end, stats, tasks: mine, sessions: focus.filter((f) => ids.has(f.task_id)), career };
  }

  function habitBody({ week, end, stats, tasks, sessions, career }) {
    const name = (career.habit.name || '').trim();
    const minutes = career.habit.minutes_per_week || 25;
    if (!name) {
      const nameIn = input({ type: 'text', placeholder: 'e.g. Spanish, Python, a certification', 'aria-label': 'Skill to keep warm', maxlength: 60 });
      const save = () => saveCareer({ ...career, habit: { ...career.habit, name: nameIn.value.trim() } }).then(() => toast('Saved.', { tone: 'success' }));
      return h('div.stack',
        emptyState({
          icon: 'leaf', compact: true, title: 'Pick a skill to keep warm',
          message: 'A language, a certification, coding. Compass counts tasks and focus sessions whose title or notes mention it.',
        }),
        field('Skill', nameIn),
        h('div', button('Save', () => { if (!nameIn.value.trim()) { toast('Type a skill first.', { tone: 'info' }); return null; } return save(); }, { variant: 'primary', size: 'sm' })));
    }
    const t = (stats.targets || {}).skill_sessions || { count: 0, target: [1, 1] };
    const goal = t.target[1] || 1;
    const upcoming = tasks.filter((x) => isOpen(x) && (!x.planned_date || x.planned_date <= end)).sort((a, b) => (a.planned_date || '').localeCompare(b.planned_date || ''));
    const next = upcoming[0] || null;
    const opts = [20, 25, 30, 45, 60];
    const minSel = selectEl(opts.map((m) => ({ value: m, label: `${m} minutes` })), opts.includes(minutes) ? minutes : 25, { 'aria-label': 'Minutes per session', class: 'input-sm' });
    minSel.style.width = 'auto';
    minSel.addEventListener('change', async () => {
      await saveCareer({ ...career, habit: { ...career.habit, minutes_per_week: Number(minSel.value) } });
      toast('Saved.', { tone: 'success' });
    });
    const done = t.count >= t.target[0] && t.target[0] > 0;
    return h('div.stack',
      h('div.row-between', h('span.strong', name), button('Change skill', () => renameHabit(career), { size: 'sm', variant: 'ghost', icon: 'edit' })),
      h('div.stack-xs',
        h('div.row-between', h('span.small.strong', 'Sessions this week'), chip(`${t.count} of ${goal}`, { tone: done ? 'success' : 'neutral' })),
        progressBar(t.count, goal, { label: `${name} sessions this week`, tone: done ? 'success' : undefined })),
      done
        ? h('p.small.muted', `This week's ${name} session is done. Nothing more is needed.`)
        : next
          ? h('div.callout.callout-accent', icon('timer'), h('div.stack-sm',
            h('p.strong', next.title),
            h('p.small.muted', `Optional. ${minutes} minutes is plenty${next.planned_date ? `, planned for ${D.formatDate(next.planned_date, 'short')}` : ''}.`),
            h('div.row',
              linkButton(`Start ${minutes} min`, focusHref(next, minutes), { size: 'sm', variant: 'secondary', icon: 'play' }),
              button('Mark done', () => completeTask(next), { size: 'sm', variant: 'ghost', icon: 'check' }))))
          : emptyState({
            icon: 'leaf', compact: true, title: `No ${name} session planned`,
            message: 'One light session a week keeps it warm. Add one when you feel like it.',
            action: button('Add a session', () => quickAdd({ title: `${name} session (20-30 min)`, category: 'career', kind: 'study', estimate_min: minutes, optional: true, consequence: 2 }), { size: 'sm' }),
          }),
      sessions.length ? h('div.stack-xs', h('span.small.muted', 'Logged this week'),
        h('ul.list', sessions.map((s) => h('li.list-item',
          h('div.list-item-main', h('span.list-item-title.num', `${D.formatDate(s.started_at, 'short')} · ${D.durationLabel(s.minutes)}`),
            h('div.list-item-meta', s.completed ? chip('Ran to the end') : chip('Ended early'))))))) : null,
      h('div.row', h('span.small.muted', 'Session length'), minSel),
      h('p.xs.subtle', `Week of ${D.formatDate(week, 'dm')}. On a heavy week, skipping this is the right call.`));
  }

  async function renameHabit(career) {
    const saved = await formDialog({
      title: 'Skill to keep warm',
      description: 'Tasks and focus sessions whose title or notes contain this word count towards the week. Clear it to pick nothing.',
      fields: [{ name: 'name', label: 'Skill', type: 'text', full: true, autofocus: true, placeholder: 'e.g. Spanish' }],
      values: { name: career.habit.name || '' },
      onSubmit: async (v) => { await saveCareer({ ...career, habit: { ...career.habit, name: v.name.trim() } }); return true; },
    });
    if (saved) toast('Saved.', { tone: 'success' });
  }

  // ------------------------------------------------------------ opportunity gate
  async function loadOpportunities() {
    const rows = await api.list('opportunities');
    const gates = await Promise.allSettled(rows.map((o) => api.post(`opportunities/${o.id}/gate`, {}, { quiet: true })));
    return rows.map((o, i) => ({ o, gate: gates[i].status === 'fulfilled' ? gates[i].value : null }));
  }

  function gateBody(items) {
    const order = { pending: 0, later: 1, accepted: 2, declined: 3 };
    const sorted = items.slice().sort((a, b) => (order[a.o.decision] ?? 9) - (order[b.o.decision] ?? 9) || b.o.id - a.o.id);
    return h('div.stack',
      h('p.small.muted', say.gateIntro),
      h('div', button('Check a new opportunity', () => opportunityDialog(), { variant: 'secondary', icon: 'plus' })),
      sorted.length ? h('ul.list.career-opps', sorted.map(({ o, gate: g }) => opportunityRow(o, g)))
        : emptyState({ icon: 'briefcase', compact: true, title: 'Nothing under consideration', message: 'When an offer arrives, add it here before replying.' }));
  }

  function opportunityRow(o, g) {
    const v = g ? VERDICT[g.verdict] : null;
    const decision = selectEl([
      { value: 'pending', label: 'Undecided' }, { value: 'accepted', label: 'Accepted' }, { value: 'later', label: 'Later' }, { value: 'declined', label: 'Declined' },
    ], o.decision, { 'aria-label': `Decision on ${o.title}`, class: 'input-sm' });
    decision.style.width = 'auto';
    decision.addEventListener('change', async () => {
      await api.update('opportunities', o.id, { decision: decision.value });
      store.emit('opportunities');
      toast(decision.value === 'accepted' ? 'Marked as accepted. Add a task if you want it on your plan.' : 'Saved.', { tone: 'success' });
    });
    return h('li', { class: ['list-item', 'career-opp', (o.decision === 'declined' || o.decision === 'accepted') && 'is-settled'] },
      h('div.list-item-main',
        h('span.list-item-title', o.title),
        h('div.list-item-meta',
          o.kind ? chip(kindLabel(o.kind)) : null,
          o.est_hours != null ? chip(`${o.est_hours} h`, { icon: 'clock' }) : null,
          o.deadline ? h('span', `Deadline ${D.formatDate(o.deadline, 'short')}`) : null,
          chip(`Fit ${o.goal_fit} of 5`),
          v ? chip(v.label, { tone: v.tone }) : chip('Gate unavailable')),
        g && (g.reasons || []).length ? h('ul.reasons', { 'aria-label': 'Why' }, g.reasons.map((r) => h('li', roleReason(r, store.get('settings'))))) : null,
        o.conflicts ? h('p.small.muted', `Clashes: ${o.conflicts}`) : null,
        o.notes ? h('p.small.muted', o.notes) : null),
      h('div.list-item-actions', decision,
        iconButton('trash', `Delete ${o.title}`, async () => {
          const ok = await confirmDialog({ title: 'Remove this opportunity?', message: `"${o.title}" will be removed from the list.`, confirmLabel: 'Remove', danger: true });
          if (!ok) return;
          await api.remove('opportunities', o.id);
          store.emit('opportunities');
        }, { size: 'sm' })));
  }

  async function opportunityDialog() {
    let verdictFor = null;
    const saved = await formDialog({
      title: 'Check a new opportunity',
      description: 'Be honest about the hours. The gate is a second opinion, not a rule.',
      fields: [
        { name: 'title', label: 'What is it', type: 'text', required: true, full: true, autofocus: true, placeholder: 'e.g. Hackathon team lead' },
        { name: 'kind', label: 'Kind', type: 'select', options: KINDS.map((k) => ({ value: k, label: kindLabel(k) })) },
        { name: 'deadline', label: 'Reply or deadline', type: 'date' },
        { name: 'est_hours', label: 'Hours it would take', type: 'number', min: 0, step: 0.5, hint: 'Per week or in total, whichever you will actually spend.' },
        { name: 'goal_fit', label: 'How well does it fit your goals', type: 'select', options: [5, 4, 3, 2, 1].map((n) => ({ value: n, label: `${n} · ${['', 'Weak fit', 'Some fit', 'Decent fit', 'Strong fit', 'Exactly what I want'][n]}` })), parse: (v) => Number(v) },
        { name: 'conflicts', label: 'What would clash with it', type: 'text', full: true, placeholder: say.clashExample },
        { name: 'notes', label: 'Notes', type: 'textarea', rows: 2 },
      ],
      values: { kind: 'Other', goal_fit: 3 },
      submitLabel: 'Check it',
      size: 'lg',
      onSubmit: async (v) => {
        const row = await api.create('opportunities', {
          title: v.title.trim(), kind: v.kind, deadline: v.deadline || null, est_hours: v.est_hours, conflicts: v.conflicts || '',
          goal_fit: v.goal_fit, decision: 'pending', notes: v.notes || '',
        });
        verdictFor = await api.post(`opportunities/${row.id}/gate`, {}).catch(() => null);
        return row;
      },
    });
    if (!saved) return;
    store.emit('opportunities');
    if (verdictFor) {
      const vv = VERDICT[verdictFor.verdict];
      modal({
        title: vv ? vv.label : 'Gate result',
        description: saved.title,
        size: 'sm',
        body: h('div.stack-sm',
          (verdictFor.reasons || []).length ? h('ul.list', verdictFor.reasons.map((r) => h('li.list-item', h('span.small', r)))) : null,
          h('p.small.muted', 'It is saved in the list below as undecided. Take your time.')),
      });
    }
  }
}
