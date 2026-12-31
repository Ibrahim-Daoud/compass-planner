// Work hours: a timer and typed sessions per workplace, the week against its limit, a monthly timesheet and CSV.
// Everything, the running timer included, is in the database (/api/work), so it survives a reload or a restart.
// The sums are in workkit.js.

import { api, asList } from '../api.js';
import { store, currentDay, weekStartDay } from '../store.js';
import {
  h, mount, pageHeader, card, button, iconButton, chip, input, field, selectEl, buildForm, formDialog, confirmDialog,
  toast, emptyState, errorState, loading, progressBar, details, copyText, copyBlock, local, errorMessage,
} from '../ui.js';
import * as D from '../dates.js';
import * as W from '../workkit.js';

const PLACE_KEY = 'work.place';
const NOTE_KEY = 'work.note';

export async function render(root, ctx) {
  let places = [];
  let timer = null;
  let fetchedAt = 0;
  let sessions = [];
  let placeId = local.get(PLACE_KEY, null);
  let weekDay = currentDay();
  let month = currentDay().slice(0, 7);
  let parts = null;       // the containers of the chosen workplace
  let builtFor = null;    // which workplace and project list the add form was made for
  let clockEls = null;
  let timerShown = '';    // what the timer card was drawn for: an unchanged one keeps what is half typed in it

  const place = () => places.find((p) => p.id === placeId) || null;
  const projectOptions = (p, current = '') => {
    const names = [...p.projects];
    if (current && !names.includes(current)) names.push(current);
    return [{ value: '', label: W.NO_PROJECT }, ...names.map((n) => ({ value: n, label: n }))];
  };
  const amountText = (value) => (value === null ? '' : value.toFixed(2));

  // ---------------------------------------------------------------- loading

  async function load({ quiet = false } = {}) {
    if (!quiet) mount(root, header(), loading('Loading work hours'));
    try {
      const out = await api.get('work');
      if (ctx.signal.aborted) return;
      places = asList(out.workplaces);
      timer = out.timer;
      fetchedAt = Date.now();
      if (!place()) {
        const first = places.find((p) => timer && p.id === timer.workplace_id) || places.find((p) => !p.archived) || places[0];
        placeId = first ? first.id : null;
      }
      sessions = placeId ? asList(await api.get(`work/workplaces/${placeId}/sessions`)) : [];
      if (ctx.signal.aborted) return;
      draw();
    } catch (err) {
      if (ctx.signal.aborted) return;
      parts = null;
      mount(root, header(), errorState(err, () => load(), { title: 'Work hours did not load.' }));
    }
  }

  const reload = () => load({ quiet: true });

  /** Run a change, then show what the server now holds (also after a refusal: another device may have moved on). */
  async function act(fn) {
    try {
      return await fn();
    } catch (err) {
      if (!err.handled) toast(errorMessage(err), { tone: 'error' });
      return null;
    } finally {
      await reload();
    }
  }

  function choose(id) {
    placeId = id;
    local.set(PLACE_KEY, id);
    return load({ quiet: true });
  }

  // ------------------------------------------------------------------ shell

  function header() {
    return pageHeader({
      title: 'Work hours',
      subtitle: 'Time worked at a job or role, ready for a timesheet.',
      actions: places.length ? button('Add workplace', () => editPlace(null), { icon: 'plus' }) : null,
    });
  }

  function draw() {
    const p = place();
    if (!p) {
      parts = null;
      mount(root, h('div.stack', header(), emptyState({
        icon: 'clock',
        title: 'No workplaces yet',
        message: 'Add a job, a lab or a role to start logging its hours.',
        action: button('Add workplace', () => editPlace(null), { variant: 'primary', icon: 'plus' }),
      })));
      return;
    }
    const built = `${p.id}:${p.archived}:${p.projects.join('\n')}`;
    if (!parts || builtFor !== built) {
      builtFor = built;
      parts = { top: h('div.stack'), timer: h('div.stack'), add: addCard(p), week: h('div.stack'), month: h('div.stack'),
        data: h('div.stack') };
      mount(root, h('div.stack', header(), parts.top, h('div.grid-2', parts.timer, parts.add), parts.week, parts.month, parts.data));
    }
    drawTop(p);
    drawTimer(p);
    drawWeek(p);
    drawMonth(p);
    drawData(p);
  }

  function drawTop(p) {
    const select = selectEl(
      [...places].sort((a, b) => a.archived - b.archived)
        .map((x) => ({ value: x.id, label: x.archived ? `${x.name} (archived)` : x.name })),
      p.id, { 'aria-label': 'Workplace', name: 'workplace', style: 'max-width:280px' });
    select.addEventListener('change', () => choose(Number(select.value)));
    mount(parts.top, h('div.row', select,
      button('Edit workplace', () => editPlace(p), { variant: 'ghost', icon: 'edit' }),
      p.archived ? chip('Archived', { tone: 'warn' }) : null));
  }

  // ------------------------------------------------------------------ timer

  function drawTimer(p) {
    const other = timer && places.find((x) => x.id === timer.workplace_id);
    const shown = JSON.stringify([p.id, p.archived, p.projects, other && other.name,
      timer && [timer.workplace_id, timer.started_at, timer.paused]]);
    if (shown === timerShown && parts.timer.firstChild) { tick(); return; }
    timerShown = shown;
    clockEls = null;
    let body;
    if (timer && timer.workplace_id === p.id) body = runningTimer();
    else if (timer) {
      body = h('div.stack-sm',
        h('p', `A timer is running at ${other ? other.name : 'another workplace'}.`),
        h('div.row', button('Show it', () => choose(timer.workplace_id), { variant: 'primary' })));
    } else if (p.archived) {
      body = h('p.muted', 'This workplace is archived. Unarchive it to time work here again.');
    } else body = idleTimer(p);
    mount(parts.timer, card({ title: 'Timer', body }));
    tick();
  }

  function idleTimer(p) {
    const project = selectEl(projectOptions(p), p.projects[0] || '', { name: 'timer-project' });
    return h('div.stack-sm',
      h('p.work-clock.num', { 'aria-hidden': 'true' }, '0:00:00'),
      field('Project', project),
      h('div.row', button('Start timer', () => act(() => api.post('work/timer/start',
        { workplace_id: p.id, project: project.value })), { variant: 'primary', icon: 'play' })));
  }

  function runningTimer() {
    const clock = h('p.work-clock.num', { role: 'timer', 'aria-label': 'Time worked' }, '');
    const breaks = h('p.small.muted.num', '');
    clockEls = { clock, breaks };
    const note = input({ value: local.get(NOTE_KEY, ''), maxlength: 500, name: 'timer-note', placeholder: 'What you worked on' });
    note.addEventListener('input', () => local.set(NOTE_KEY, note.value));
    const endedAt = input({ type: 'datetime-local', name: 'ended-at' });

    const stop = (extra) => act(async () => {
      const wasPaused = timer.paused;
      const row = await api.post('work/timer/stop', { note: note.value, ...extra });
      local.remove(NOTE_KEY);
      const where = wasPaused && row.end ? ` It ends at ${row.end.slice(11)}, where the break began.` : '';
      toast(`Saved ${W.fmtMinutes(row.minutes)}.${where}`, { tone: 'success' });
      warnDayOff(row);
    });

    const since = timer.started_at;
    return h('div.stack-sm',
      h('div.row', h('span.strong', timer.project || W.NO_PROJECT),
        timer.paused ? chip('On break, not counting', { tone: 'warn' }) : chip('Working', { tone: 'success', dot: true })),
      clock,
      h('p.small.muted', `Started ${D.formatDate(since)} at ${since.slice(11, 16)}`),
      breaks,
      field('Note (optional)', note),
      h('div.row',
        button(timer.paused ? 'Resume work' : 'Take a break',
          () => act(() => api.post(`work/timer/${timer.paused ? 'resume' : 'pause'}`)), { icon: timer.paused ? 'play' : 'coffee' }),
        button('Stop and save', () => stop({}), { variant: 'primary', icon: 'check' }),
        button('Discard', async () => {
          const ok = await confirmDialog({ title: 'Discard this timer?', message: 'Its time is not saved.', confirmLabel: 'Discard', danger: true });
          if (!ok) return;
          await act(() => api.del('work/timer'));
          local.remove(NOTE_KEY);
        }, { variant: 'ghost', icon: 'x' })),
      details({
        summary: 'Forgot to stop? Set when it ended',
        body: h('div.stack-sm', field('It ended at', endedAt),
          h('div.row', button('Stop at this time', () => {
            if (!endedAt.value) { toast('Pick the time you stopped.', { tone: 'warn' }); return null; }
            return stop({ ended_at: endedAt.value });
          }))),
      }));
  }

  function tick() {
    if (!clockEls || !timer) return;
    const now = W.timerNow(timer, fetchedAt, Date.now());
    clockEls.clock.textContent = W.clockText(now.worked);
    clockEls.breaks.textContent = now.onBreak > 0 || timer.paused ? `Breaks so far ${W.clockText(now.onBreak)}` : '';
  }

  function warnDayOff(row) {
    const p = places.find((x) => x.id === row.workplace_id);
    const warning = p ? W.dayOffWarning(p, row.day) : '';
    if (warning) toast(warning, { tone: 'warn' });
  }

  // ---------------------------------------------------------- past sessions

  function sessionFields(p, current = '') {
    return [
      { name: 'day', label: 'Date', type: 'date', required: true },
      { name: 'project', label: 'Project', type: 'select', options: projectOptions(p, current) },
      { name: 'start', label: 'Start', type: 'time' },
      { name: 'end', label: 'End', type: 'time', hint: 'Earlier than the start means past midnight.' },
      { name: 'break_min', label: 'Break (minutes)', type: 'number', min: 0, step: 1 },
      { name: 'hours', label: 'Or just the hours', type: 'number', min: 0, max: 24, step: 0.25, hint: 'Leave start and end empty.' },
      { name: 'note', label: 'Note (optional)', type: 'text', full: true, attrs: { maxlength: 500 } },
    ];
  }

  function addCard(p) {
    const form = buildForm(sessionFields(p), { day: currentDay(), project: p.projects[0] || '' });
    form.el.append(h('div.field-full.row', h('button.btn.btn-primary', { type: 'submit' }, h('span.btn-label', 'Add session'))));
    form.el.addEventListener('submit', async (e) => {
      e.preventDefault();
      form.setError(null);
      const values = form.read();
      const problem = form.validate(values);
      if (problem) { form.setError(problem); return; }
      const submit = form.el.querySelector('[type="submit"]');
      if (submit.disabled) return;
      submit.disabled = true;
      try {
        const row = await api.post('work/sessions', { workplace_id: p.id, ...values });
        for (const name of ['start', 'end', 'break_min', 'hours', 'note']) form.controls[name].value = '';
        toast(`Added ${W.fmtMinutes(row.minutes)} on ${D.formatDate(row.day)}.`, { tone: 'success' });
        warnDayOff(row);
        weekDay = row.day;
        month = row.day.slice(0, 7);
        await reload();
      } catch (err) {
        form.setError(errorMessage(err));
      } finally {
        submit.disabled = false;
      }
    });
    return card({ title: 'Add a past session', body: form.el });
  }

  function editSession(p, s) {
    const values = {
      day: s.day, project: s.project, note: s.note, start: s.start ? s.start.slice(11) : '', end: s.end ? s.end.slice(11) : '',
      break_min: s.start ? s.break_min : null, hours: s.start ? null : Math.round((s.minutes / 60) * 100) / 100,
    };
    return formDialog({
      title: 'Edit session',
      fields: sessionFields(p, s.project),
      values,
      onSubmit: async (v) => {
        const row = await api.patch(`work/sessions/${s.id}`, v);
        await reload();
        warnDayOff(row);
      },
    });
  }

  function removeSession(s) {
    return act(async () => {
      const { session } = await api.del(`work/sessions/${s.id}`);
      toast(`Deleted ${W.fmtMinutes(session.minutes)} on ${D.formatDate(session.day)}.`, {
        action: { label: 'Undo', onClick: () => act(() => api.post('work/sessions/restore', session)) },
      });
    });
  }

  // ------------------------------------------------------------------- week

  function drawWeek(p) {
    const view = W.weekView(sessions, weekDay, weekStartDay());
    const limit = W.limitState(view.minutes, p.weekly_limit);
    const move = (by) => { weekDay = D.addDays(weekDay, by); drawWeek(p); };
    const total = h('div.stack-xs',
      h('p', h('span.work-total.num', W.fmtMinutes(view.minutes)),
        limit ? h('span.num', { class: limit.over ? 'work-over' : 'muted' }, ` of ${W.fmtMinutes(limit.max)}, ${limit.text}`) : null),
      limit ? progressBar(view.minutes, limit.max, { label: `Weekly limit: ${limit.text}`, tone: limit.over ? 'danger' : null }) : null);
    const projects = view.byProject.length ? h('ul.work-list', { 'aria-label': 'By project' }, view.byProject.map((x) => h('li.work-row',
      h('span.work-main.wrap-anywhere', x.project || W.NO_PROJECT),
      h('span.num', W.fmtMinutes(x.minutes)),
      h('span.small.muted.num', `${Math.round((x.minutes / view.minutes) * 100)}%`)))) : null;
    const days = view.days.map((day) => h('div.stack-xs',
      h('div.row-between',
        h('h3.h4', D.formatDate(day.date)),
        h('div.row', (p.days_off || []).includes(D.dayOfWeek(day.date)) ? chip('Day off', { tone: 'warn' }) : null,
          h('span.num.strong', W.fmtMinutes(day.minutes)))),
      h('ul.work-list', day.sessions.map((s) => sessionRow(p, s)))));

    mount(parts.week, card({
      title: 'Week',
      subtitle: `${D.formatDate(view.start, 'dm')} to ${D.formatDate(view.end, 'dmy')}`,
      actions: [
        iconButton('chevron-left', 'Previous week', () => move(-7)),
        button('This week', () => { weekDay = currentDay(); drawWeek(p); }, { variant: 'ghost', size: 'sm' }),
        iconButton('chevron-right', 'Next week', () => move(7)),
      ],
      body: h('div.stack', total, projects,
        days.length ? days : h('p.muted', 'Nothing logged this week.'),
        details({ summary: 'Weekly summary to copy', body: copyBlock(W.weeklySummary(p.name, view), { label: 'Copy summary', rows: 6, success: 'Summary copied.' }) })),
    }));
  }

  function sessionRow(p, s) {
    const when = s.start ? `${s.start.slice(11)} to ${s.end.slice(11)}` : 'Hours only';
    const what = `${W.fmtMinutes(s.minutes)} on ${D.formatDate(s.day)}, ${when}`;
    const extra = [s.break_min ? `break ${W.fmtMinutes(s.break_min)} not counted` : '', s.note].filter(Boolean).join(' · ');
    return h('li.work-row',
      h('span.small.muted.num.work-when', when),
      h('span.work-main.wrap-anywhere', h('span', s.project || W.NO_PROJECT), extra ? h('span.small.muted', extra) : null),
      h('span.row-tight.work-end',
        h('span.num.strong', W.fmtMinutes(s.minutes)),
        iconButton('edit', `Edit ${what}`, () => editSession(p, s), { size: 'sm' }),
        iconButton('trash', `Delete ${what}`, () => removeSession(s), { size: 'sm' })));
  }

  // -------------------------------------------------------------- timesheet

  function drawMonth(p) {
    const start = weekStartDay();
    const table = W.monthTable(sessions, month, start, { limit: p.weekly_limit, rate: p.rate });
    const label = `${D.MONTH_LONG[Number(month.slice(5)) - 1]} ${month.slice(0, 4)}`;
    const move = (by) => { month = W.shiftMonth(month, by); drawMonth(p); };
    const names = Array.from({ length: 7 }, (_, i) => D.DOW_SHORT[(start + i) % 7]);

    const rows = table.rows.map((r) => h('tr',
      h('th', { scope: 'row' }, `Week ${r.n}`),
      r.cells.map((c) => h('td.num', { class: c.inMonth ? null : 'work-outside' },
        h('span.work-daynum', String(Number(c.date.slice(8)))),
        c.minutes ? W.decimalHours(c.minutes) : '')),
      h('td.num.strong', { class: r.over ? 'work-over' : null },
        r.minutes ? W.decimalHours(r.minutes) : '', r.over ? h('span.small', ' over limit') : null),
      p.rate ? h('td.num', r.minutes ? amountText(r.amount) : '') : null,
      h('td', button('Copy', () => copyText(r.copy, { success: `Week ${r.n} copied: seven daily totals.` }),
        { size: 'sm', variant: 'ghost', attrs: { 'aria-label': `Copy week ${r.n} daily totals` } }))));

    mount(parts.month, card({
      title: 'Monthly timesheet',
      subtitle: `${label}, ${W.decimalHours(table.minutes)} hours`,
      actions: [
        iconButton('chevron-left', 'Previous month', () => move(-1)),
        button('This month', () => { month = currentDay().slice(0, 7); drawMonth(p); }, { variant: 'ghost', size: 'sm' }),
        iconButton('chevron-right', 'Next month', () => move(1)),
      ],
      body: h('div.stack-sm',
        h('div.table-wrap', { tabindex: '0', role: 'region', 'aria-label': `Timesheet for ${label}` },
          h('table.table.work-table',
            h('thead', h('tr', h('th', 'Week'), names.map((n) => h('th', n)), h('th', 'Total hours'),
              p.rate ? h('th', 'Amount') : null, h('th', h('span.visually-hidden', 'Copy')))),
            h('tbody', rows),
            h('tfoot', h('tr', h('th', { colspan: 8, scope: 'row' }, 'Month total'),
              h('td.num.strong', W.decimalHours(table.minutes)),
              p.rate ? h('td.num.strong', amountText(table.amount)) : null,
              h('td'))))),
        h('p.small.muted', 'Hours are decimal. Copy puts one week’s seven daily totals on the clipboard, tab-separated, to paste into a spreadsheet row.')),
    }));
  }

  // ------------------------------------------------------------ CSV, import

  function drawData(p) {
    const file = h('input', { type: 'file', accept: '.json,application/json', hidden: true });
    file.addEventListener('change', () => { const chosen = file.files[0]; file.value = ''; if (chosen) importFile(p, chosen); });
    mount(parts.data, card({
      title: 'Export and import',
      body: h('div.stack-sm',
        h('div.row',
          h('a.btn.btn-secondary', { href: `/api/work/workplaces/${p.id}/export.csv`, download: '' }, h('span.btn-label', 'Download CSV')),
          button('Import a backup', () => file.click(), { icon: 'upload' }),
          file),
        h('p.small.muted', 'Import reads a JSON backup with a list of entries (start, end, minutes, project, note). Importing the same file again adds nothing.')),
    }));
  }

  async function importFile(p, chosen) {
    let body;
    try {
      body = JSON.parse(await chosen.text());
    } catch {
      toast('That file is not a JSON backup.', { tone: 'error' });
      return;
    }
    await act(async () => {
      const out = await api.post(`work/workplaces/${p.id}/import`, body);
      const already = out.skipped ? ` ${out.skipped} already here.` : '';
      toast(`Imported ${out.added} sessions (${W.fmtMinutes(out.minutes)}) into ${p.name}.${already}`, { tone: 'success' });
      if (out.warning) toast(out.warning, { tone: 'warn', timeout: 0 });
    });
  }

  // ------------------------------------------------------------- workplaces

  function editPlace(p) {
    return formDialog({
      title: p ? 'Edit workplace' : 'Add workplace',
      fields: [
        { name: 'name', label: 'Name', required: true, autofocus: true, full: true, attrs: { maxlength: 80 }, placeholder: 'Harbor Lab' },
        { name: 'weekly_limit', label: 'Weekly limit (hours)', type: 'number', min: 0, max: 168, step: 0.5, hint: 'Optional. Going over only warns.' },
        { name: 'rate', label: 'Pay per hour', type: 'number', min: 0, step: 0.01, hint: 'Optional. Adds amounts to the timesheet.' },
        { name: 'days_off', label: 'Days you do not work here', type: 'days' },
        { name: 'projects', label: 'Projects, one per line', type: 'textarea', rows: 4, parse: W.parseProjects },
      ],
      values: p ? { ...p, projects: p.projects.join('\n') } : { days_off: [] },
      submitLabel: p ? 'Save' : 'Add',
      extraActions: p ? (dialog) => [
        button(p.archived ? 'Unarchive' : 'Archive', async () => {
          await api.patch(`work/workplaces/${p.id}`, { archived: !p.archived });
          dialog.close(null);
          await reload();
        }, { variant: 'ghost' }),
        button('Delete', async () => { if (await removePlace(p)) dialog.close(null); }, { variant: 'ghost', icon: 'trash' }),
      ] : null,
      onSubmit: async (values) => {
        if (p) {
          await api.patch(`work/workplaces/${p.id}`, values);
          await reload();
        } else {
          const made = await api.post('work/workplaces', values);
          await choose(made.id);
        }
      },
    });
  }

  /** Never drops hours without saying how many. Returns whether the workplace is gone. */
  async function removePlace(p) {
    const url = `work/workplaces/${p.id}`;
    if (!p.sessions) {
      const sure = await confirmDialog({ title: `Delete ${p.name}?`, message: 'No hours are recorded there.', confirmLabel: 'Delete', danger: true });
      if (!sure) return false;
    }
    try {
      await api.del(url);
    } catch (err) {
      if (err.status !== 409 || !/session/.test(err.message)) throw err;
      const sure = await confirmDialog({
        title: 'Delete the hours too?',
        message: `${err.message} Deleted hours cannot be brought back except from a backup.`,
        confirmLabel: 'Delete with its hours',
        danger: true,
      });
      if (!sure) return false;
      await api.del(url, { params: { force: 1 } });
    }
    placeId = null;
    await reload();
    return true;
  }

  // ------------------------------------------------------------------ start

  const timerId = setInterval(tick, 1000);
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') reload(); }, { signal: ctx.signal });
  store.on('settings', () => { if (parts && place()) { drawWeek(place()); drawMonth(place()); } }, { signal: ctx.signal });
  await load();
  return () => clearInterval(timerId);
}
