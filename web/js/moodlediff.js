// moodlediff.js: "Check Moodle now" and the diff dialog (V3 step 5).
//
// The dialog starts a check (POST /api/moodle/sync), shows its progress, and then lists what Moodle has that Compass
// does not, as checkable rows. Nothing changes until Apply (D5). After Apply the dialog says what was done and offers
// Undo; closing it keeps an Undo toast for 12 seconds, the same as the Tell box. The logic that can be tested without a
// browser is in moodlediffkit.js; the server side is app/moodlesync.py. Rows look like the Tell box's (tell-* styles).

import { api, refreshCourses } from './api.js';
import { store } from './store.js';
import { h, mount, icon, button, modal, toast, errorMessage, loading, uid, emptyState } from './ui.js';
import * as K from './moodlediffkit.js';

const UNDO_MS = 12000;
let active = null;

/** Open the dialog and start a check (or show run `runId`). Returns a handle with focus() and close(). */
export function openMoodleCheck({ runId = null, onClose } = {}) {
  if (active) {
    active.focus();
    return active;
  }
  active = createDialog(runId, onClose);
  return active;
}

function sleep(ms) {
  return new Promise((resolve) => { setTimeout(resolve, ms); });
}

function createDialog(initialRunId, onClose) {
  let run = null;
  let rows = [];
  let busy = false;
  let notice = null;
  let result = null; // { log_id, count, undoable, undone, message }
  let stopped = false;

  const body = h('div.mdiff', { 'aria-live': 'polite' });
  const ctrl = modal({
    title: 'Check Moodle',
    description: K.introLine(),
    size: 'lg',
    className: 'mdiff-dialog',
    body,
    onClose: async () => {
      stopped = true;
      active = null;
      // Cancel (or closing) puts the proposal aside; the page that opened this hears about it afterwards.
      const putAside = run && run.proposal_id && !result && K.runState(run) === 'ready'
        ? api.post(`assistant/dismiss/${run.proposal_id}`, {}, { quiet: true }).catch(() => {})
        : null;
      if (result && result.undoable && !result.undone) offerUndo(result);
      if (putAside) await putAside;
      if (onClose) onClose(run);
    },
  });

  function focus() {
    const target = body.querySelector('input, button');
    if (target) target.focus();
  }

  // ------------------------------------------------------------ talking to the server
  async function begin() {
    notice = null;
    run = null;
    rows = [];
    draw();
    try {
      let id = initialRunId;
      initialRunId = null;
      if (!id) id = (await api.post('moodle/sync', {})).run_id;
      let polls = 0;
      for (;;) {
        run = await api.get(`moodle/runs/${id}`, undefined, { quiet: true });
        if (stopped) return;
        if (K.pollDone(run, polls)) break;
        draw();
        polls += 1;
        await sleep(K.POLL_MS);
        if (stopped) return;
      }
      if (run.status === 'running') {
        notice = 'This is taking longer than usual. Close this and check again in a minute.';
      }
      rows = K.rowsFromRun(run);
      if (run.auto && run.auto.count) { // D14: the check added these by itself, so the pages behind the dialog change
        store.emit('assessments');
        store.emit('tasks');
      }
    } catch (err) {
      run = null;
      notice = errorMessage(err);
    }
    draw();
  }

  async function apply() {
    const chosen = K.selectedRows(rows);
    if (!chosen.length || busy) return;
    busy = true;
    draw();
    try {
      const res = await api.post(`moodle/runs/${run.id}/apply`, { items: K.selectedKeys(rows) });
      const topics = K.topicsFor(chosen);
      if (topics.includes('courses')) await refreshCourses().catch(() => {});
      for (const topic of topics) store.emit(topic);
      result = { log_id: res.log_id, count: chosen.length, undoable: !!res.undo_available, undone: false, topics,
        message: K.changeCount(chosen.length) };
      notice = null;
    } catch (err) {
      notice = errorMessage(err);
    } finally {
      busy = false;
    }
    draw();
  }

  async function undoAuto() {
    if (!run || !run.auto || busy) return;
    busy = true;
    draw();
    try {
      const res = await api.post(`assistant/undo/${run.auto.log_id}`, {});
      store.emit('assessments');
      store.emit('tasks');
      const everything = !(res.kept && res.kept.length);
      run.auto = { ...run.auto, undone: everything, undo_available: !everything };
      notice = everything ? null : K.undoMessage(res);
    } catch (err) {
      notice = errorMessage(err);
    } finally {
      busy = false;
    }
    draw();
  }

  async function undo() {
    if (!result || busy) return;
    busy = true;
    draw();
    try {
      const res = await api.post(`assistant/undo/${result.log_id}`, {});
      for (const topic of result.topics) store.emit(topic);
      if (result.topics.includes('courses')) await refreshCourses().catch(() => {});
      const everything = !(res.kept && res.kept.length);
      result = { ...result, undone: everything, undoable: !everything, message: K.undoMessage(res) };
    } catch (err) {
      notice = errorMessage(err);
    } finally {
      busy = false;
    }
    draw();
  }

  // ------------------------------------------------------------ drawing
  function draw() {
    const state = result ? 'applied' : K.runState(run);
    const parts = [];
    if (notice) parts.push(callout('alert', notice, 'warn'));
    if (state === 'applied') parts.push(...appliedView());
    else if (state === 'running') parts.push(runningView());
    else if (state === 'error') parts.push(errorView());
    else if (state === 'closed') parts.push(callout('info', K.closedLine(run), 'quiet'), closeRow());
    else if (state === 'empty') parts.push(...emptyView());
    else parts.push(...readyView());
    mount(body, parts);
  }

  function callout(iconName, text, tone) {
    return h('div', { class: ['callout', tone === 'accent' && 'callout-accent', tone === 'warn' && 'tell-callout-warn'], role: tone === 'warn' ? 'alert' : null },
      icon(iconName), h('div', text));
  }

  function closeRow(label = 'Close') {
    return h('div.mdiff-foot', h('div.mdiff-actions', button(label, () => ctrl.close('done'), { variant: 'ghost' })));
  }

  function runningView() {
    return h('div.stack-sm',
      loading('Checking Moodle', { lines: 3 }),
      h('p.small.muted.mdiff-progress', K.progressText(run)),
      h('div.mdiff-foot', h('div.mdiff-actions', button('Cancel', () => ctrl.close('cancel'), { variant: 'ghost' }))));
  }

  function errorView() {
    return h('div.stack-sm',
      callout('alert', K.errorText(run), 'warn'),
      h('div.mdiff-foot', h('div.mdiff-actions',
        button('Close', () => ctrl.close('cancel'), { variant: 'ghost' }),
        button('Try again', () => begin(), { variant: 'primary', icon: 'repeat' }))));
  }

  function extras() {
    const diff = run && run.diff;
    const out = [];
    const mapping = K.mappingLine(diff);
    if (mapping) out.push(h('p.small.muted.mdiff-note', mapping));
    const history = K.historyLine(diff);
    if (history) out.push(h('p.small.muted.mdiff-note', history));
    const gone = K.goneLines(diff);
    if (gone.length) {
      out.push(h('div.mdiff-gone.stack-xs',
        h('p.small.muted', `Not on Moodle any more (${gone.length}). Compass keeps them.`),
        h('ul.small.muted.mdiff-gone-list', gone.map((t) => h('li', t)))));
    }
    for (const line of K.partialErrors(run)) out.push(h('p.small.mdiff-warn', icon('info', { size: 14 }), line));
    for (const line of (diff && diff.notes) || []) out.push(h('p.small.muted.mdiff-note', line));
    return out;
  }

  /** What the check added by itself (D14), with one Undo for the batch. */
  function autoView() {
    const line = K.autoLine(run);
    if (!line) return null;
    const canUndo = run.auto.undo_available && !run.auto.undone;
    return h('div.callout.callout-accent', icon('check'),
      h('div.stack-sm.grow', h('span', line),
        canUndo ? h('div', button('Undo', () => undoAuto(), { size: 'sm', variant: 'secondary', icon: 'repeat', disabled: busy })) : null));
  }

  function emptyView() {
    return [
      autoView(),
      emptyState({ icon: 'check', title: K.emptyLine(run), message: K.checkedLine(run && run.diff), compact: true }),
      ...extras(),
      closeRow(),
    ];
  }

  function readyView() {
    const diff = run.diff;
    const actions = h('div.mdiff-actions');
    const groups = K.groupRows(run, rows).map((g) => groupEl(g, actions));
    paintActions(actions);
    return [
      autoView(),
      h('div.mdiff-head',
        h('span.strong', K.summaryLine(diff.counts)),
        h('span.small.muted', K.checkedLine(diff))),
      ...groups,
      ...extras(),
      h('div.mdiff-foot', actions),
    ];
  }

  function paintActions(actions) {
    const n = K.selectedCount(rows);
    mount(actions,
      button('Cancel', () => ctrl.close('cancel'), { variant: 'ghost' }),
      button(K.applyLabel(rows), () => apply(), { variant: 'primary', disabled: n === 0 || busy, className: 'mdiff-apply' }));
  }

  function groupEl(group, actions) {
    const list = h('ul.tell-rows');
    const toggle = button(K.groupToggleLabel(group.rows), () => {
      const next = K.groupState(rows.filter((r) => r.group === group.id)) !== 'all';
      rows = K.setGroup(rows, group.id, next);
      const fresh = rows.filter((r) => r.group === group.id);
      mount(list, fresh.map((r) => rowEl(r, group, list, toggle, actions)));
      toggle.querySelector('.btn-label').textContent = K.groupToggleLabel(fresh);
      paintActions(actions);
    }, { variant: 'ghost', size: 'sm' });
    mount(list, group.rows.map((r) => rowEl(r, group, list, toggle, actions)));
    return h('section.mdiff-group',
      h('div.mdiff-group-head', h('h3.mdiff-group-title', K.groupHeading(group)), toggle),
      list);
  }

  function rowEl(row, group, list, toggle, actions) {
    const id = uid('mdiff-row');
    const box = h('input.checkbox-input', {
      type: 'checkbox', id, checked: row.checked, disabled: !!row.error, 'aria-describedby': `${id}-detail`,
    });
    const li = h('li', { class: ['tell-row', `is-${K.rowState(row)}`] });
    box.addEventListener('change', () => {
      rows = K.setChecked(rows, row.key, box.checked);
      const now = rows.find((r) => r.key === row.key);
      li.className = `tell-row is-${K.rowState(now)}`;
      toggle.querySelector('.btn-label').textContent = K.groupToggleLabel(rows.filter((r) => r.group === group.id));
      paintActions(actions);
    });
    mount(li,
      box,
      h('div.tell-row-main', { id: `${id}-detail` },
        h('label.tell-row-title', { for: id }, row.summary),
        row.error ? h('p.tell-error.small', icon('alert', { size: 14 }), `Can't apply: ${row.error}`) : null,
        row.notes.map((n) => h('p.tell-note.xs', n)),
        row.warnings.map((w) => h('p.tell-warn.small', icon('info', { size: 14 }), w))));
    return li;
  }

  function appliedView() {
    return [
      callout('check', result.message, 'accent'),
      h('div.mdiff-foot', h('div.mdiff-actions',
        result.undoable ? button('Undo', () => undo(), { variant: 'secondary', icon: 'repeat', disabled: busy }) : null,
        button('Done', () => ctrl.close('done'), { variant: 'primary' }))),
    ];
  }

  begin();
  return { focus, close: () => ctrl.close() };
}

/** After the dialog closes with something applied: Undo stays in a toast for a while, like the Tell box. */
function offerUndo(result) {
  toast(result.message, {
    tone: 'success',
    timeout: UNDO_MS,
    action: {
      label: 'Undo',
      onClick: async () => {
        try {
          const res = await api.post(`assistant/undo/${result.log_id}`, {});
          for (const topic of result.topics) store.emit(topic);
          if (result.topics.includes('courses')) await refreshCourses().catch(() => {});
          toast(K.undoMessage(res), { tone: res.kept && res.kept.length ? 'warn' : 'success' });
        } catch (err) {
          if (!err || !err.handled) toast(errorMessage(err), { tone: 'warn' });
        }
      },
    },
  });
}

/** The Settings button: a chip-free "Check Moodle now". */
export function checkButton(opts = {}) {
  return button('Check Moodle now', () => openMoodleCheck(opts), { variant: 'primary', icon: 'repeat' });
}
