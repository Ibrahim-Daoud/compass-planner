// tell.js: the Tell box. Type or dictate (Win+H) a sentence, read what Compass understood, tick what you want, Apply.
// Nothing changes until Apply, and Undo stays in a toast for 12 seconds. The logic that can be tested without a
// browser lives in tellkit.js; the server side is app/assistant.py (POST /api/assistant/interpret) and
// app/actions.py (validate, apply, undo).
//
// The box is one dialog with three parts that redraw as you go: the sentence field, the answer (a question,
// a reply or "what now"), and the preview card with one checkable row per change.

import { api } from './api.js';
import { store } from './store.js';
import {
  h, mount, icon, button, chip, kbd, linkButton, dueChip, modal, formDialog, toast, errorMessage,
  loading, uid, CATEGORIES, ASSESSMENT_TYPES, EVENT_KINDS,
} from './ui.js';
import { words, eventKinds } from './rolekit.js';
import { prayerShown, visibleCategories } from './modulekit.js';
import * as T from './tellkit.js';
import * as IK from './inboundkit.js';
import { formatDateTime } from './dates.js';

const UNDO_MS = 12000;
let active = null;

/** Open the box (or focus it when it is already open). `text` pre-fills the sentence. */
export function openTell({ text = '' } = {}) {
  if (active) {
    active.focus();
    return active;
  }
  active = createBox(text);
  return active;
}

/** Open a stored proposal from an announcement or an email (Today's "Found for you" card): the same preview card, rows
 *  unchecked until ticked. Closing it leaves the proposal waiting; Apply applies the ticked rows. */
export function openProposal(id, { onClose } = {}) {
  if (active) {
    active.close();
  }
  active = createBox('', { id, onClose });
  return active;
}

export function tellButton() {
  return button('Tell Compass', () => openTell(), {
    variant: 'secondary', icon: 'edit', className: 'btn-block', title: 'Tell Compass (t)',
  });
}

function dismissQuietly(id) {
  if (id) api.post(`assistant/dismiss/${id}`, {}, { quiet: true }).catch(() => {});
}

function createBox(initialText, preload = null) {
  let rows = [];
  let response = null;
  let said = '';
  let pendingId = null; // a proposal that is waiting for Apply or Cancel
  let applied = false;
  let busy = false;
  let notice = null;

  const inputId = uid('tell-input');
  const input = h('textarea.input.textarea.tell-input', {
    id: inputId, rows: 2, placeholder: 'Tell Compass…', autocomplete: 'off', spellcheck: 'false',
    enterkeyhint: 'send', 'aria-label': 'Tell Compass',
  });
  input.value = initialText;
  const counter = h('span.xs.subtle.num.tell-count', { 'aria-live': 'off' });
  const engineChip = h('span.tell-engine');
  const sendBtn = button('Send', () => { send(); }, { variant: 'primary', icon: 'arrow-right', size: 'sm', title: 'Send (Enter)' });
  const result = h('div.tell-result', { 'aria-live': 'polite' });

  const body = h('div.tell',
    h('div', { class: ['tell-compose', preload && 'is-hidden'] },
      input,
      h('div.row.row-between',
        h('p.small.muted.tell-hint', `${T.TELL_EXAMPLES} `,
          T.hasWinVoiceTyping(globalThis.navigator?.platform) ? ['Press ', kbd('Win'), ' + ', kbd('H'), ' to talk. '] : null,
          kbd('Enter'), ' sends. You can paste a whole email or announcement too.'),
        h('div.row.row-tight', counter, engineChip, sendBtn))),
    result);

  const ctrl = modal({
    title: 'Tell Compass',
    size: 'md',
    className: 'tell-dialog',
    body,
    onClose: () => {
      if (pendingId && !applied) dismissQuietly(pendingId);
      if (active === handle) active = null;
      if (preload && preload.onClose) preload.onClose();
    },
  });

  function focus() {
    input.focus();
    const end = input.value.length;
    try { input.setSelectionRange(end, end); } catch { /* not supported while hidden */ }
  }

  function updateCounter() {
    counter.textContent = T.countLabel(input.value);
    const state = T.textState(input.value);
    sendBtn.disabled = busy || state === 'empty' || state === 'long';
  }

  input.addEventListener('input', updateCounter);
  input.addEventListener('keydown', (e) => {
    if (T.isSendKey(e)) {
      e.preventDefault();
      send();
    }
  });

  // ------------------------------------------------------------ talking to the server
  async function send(text = input.value) {
    const t = T.cleanText(text);
    const state = T.textState(t);
    if (state === 'empty' || busy) return;
    if (state === 'long') {
      notice = `That is a long one. Keep it under ${T.MAX_TEXT} characters, or send it in two parts.`;
      draw();
      return;
    }
    if (pendingId && !applied) dismissQuietly(pendingId);
    pendingId = null;
    busy = true;
    notice = null;
    said = t;
    input.value = t;
    updateCounter();
    mount(result, loading('Reading that', { lines: 2 }));
    try {
      response = await api.post('assistant/interpret', { text: t });
      rows = T.rowsFrom(response);
      pendingId = response.can_apply ? response.proposal_id : null;
      if (response.question && !(response.choices || []).length) {
        input.value = T.prefillForQuestion(t);
      }
    } catch (err) {
      response = null;
      rows = [];
      notice = errorMessage(err);
    } finally {
      busy = false;
    }
    draw();
    if (response && response.question && !(response.choices || []).length) focus();
  }

  async function apply() {
    const chosen = T.selectedRows(rows);
    if (!chosen.length || busy) return;
    busy = true;
    draw();
    try {
      const res = await api.post('assistant/apply', { proposal_id: response.proposal_id, items: T.selections(rows) });
      applied = true;
      ctrl.close('applied');
      finish(res, chosen);
    } catch (err) {
      notice = errorMessage(err);
      busy = false;
      draw();
    }
  }

  function finish(res, chosen) {
    const topics = T.topicsFor(chosen);
    for (const topic of topics) store.emit(topic);
    toast(T.doneMessage(chosen), {
      tone: 'success',
      timeout: UNDO_MS,
      action: res.undo_available ? { label: 'Undo', onClick: () => undo(res.log_id, topics) } : undefined,
    });
  }

  async function undo(logId, topics) {
    try {
      const res = await api.post(`assistant/undo/${logId}`, {});
      for (const topic of topics) store.emit(topic);
      toast(T.undoMessage(res), { tone: res.kept && res.kept.length ? 'warn' : 'success' });
    } catch (err) {
      if (!err || !err.handled) toast(errorMessage(err), { tone: 'warn' });
    }
  }

  async function editRow(row) {
    const settings = store.get('settings');
    const values = T.editValues(row);
    const lists = {
      courses: store.courses(), container: words(settings).container, assessmentTypes: ASSESSMENT_TYPES,
      categories: visibleCategories(CATEGORIES, settings, values.category),
      prayer: prayerShown(settings) || !!values.time_ref,
      eventKinds: eventKinds(EVENT_KINDS, settings, values.kind), // the kind the row already has stays on the list
    };
    const checked = await formDialog({
      title: 'Edit this change',
      description: row.said ? `You said: "${row.said}"` : undefined,
      fields: T.editFields(row.op, lists),
      values,
      submitLabel: 'Update',
      onSubmit: async (values) => {
        const edits = T.formToEdits(row.op, values);
        const res = await api.post('assistant/validate', { op: row.op, fields: T.mergedFields(row, edits) });
        if (!res.ok) throw new Error(res.error);
        return res;
      },
    });
    if (!checked) return;
    rows = T.replaceRow(rows, row.key, checked);
    draw();
    const again = result.querySelector(`[data-edit="${row.key}"]`);
    if (again) again.focus();
  }

  // ------------------------------------------------------------ drawing
  function draw() {
    updateCounter();
    sendBtn.disabled = busy || T.textState(input.value) !== 'ok';
    const parts = [];
    if (notice) parts.push(callout('alert', notice, 'warn'));
    if (response) {
      parts.push(response.source ? sourceCard(response.source) : h('p.tell-said.small', h('span.muted', 'You said '), h('q', said)));
      if (response.question) parts.push(questionCard(response));
      else if (response.answer) parts.push(whatNowCard(response.answer));
      if (rows.length) parts.push(previewCard());
      if (response.reply && !(response.question)) {
        parts.push(callout('info', response.reply, rows.length || response.answer ? 'quiet' : 'accent'));
      }
      if (!rows.length && !response.question && !response.answer && !response.reply) {
        parts.push(callout('info', 'Nothing to change.', 'quiet'));
      }
    }
    mount(result, ...parts);
    mount(engineChip, response ? chip(response.label || 'Simple parser', { dot: true, tone: response.engine === 'model' ? 'success' : 'neutral' }) : null);
  }

  function sourceCard(src) {
    const when = src.date ? formatDateTime(src.date) : '';
    return h('div.tell-source',
      h('p.strong.small', src.title || 'Message'),
      h('p.xs.subtle', [IK.sourceLine(src.kind), src.from, when].filter(Boolean).join(' \u00b7 ')),
      src.excerpt ? h('p.xs.tell-source-excerpt', `\u201c${src.excerpt}\u201d`) : null,
      src.unchecked ? h('p.xs.subtle', 'Nothing here is ticked. Tick what is right, then Apply.') : null);
  }

  async function loadProposal() {
    busy = true;
    mount(result, loading('Opening', { lines: 2 }));
    try {
      response = await api.get(`proposals/${preload.id}`);
      rows = T.rowsFrom(response);
      if (response.status && response.status !== 'pending') notice = 'This one was already dealt with.';
    } catch (err) {
      response = null;
      rows = [];
      notice = errorMessage(err);
    } finally {
      busy = false;
    }
    draw();
  }

  function callout(iconName, text, tone) {
    return h('div', { class: ['callout', tone === 'accent' && 'callout-accent', tone === 'warn' && 'tell-callout-warn'], role: tone === 'warn' ? 'alert' : null },
      icon(iconName), h('div', text));
  }

  function questionCard(res) {
    const choices = res.choices || [];
    return h('div.stack-sm',
      callout('info', res.question, 'accent'),
      choices.length
        ? h('div.tell-choices', choices.map((c) => button(T.choiceLabel(c), () => send(c.text), { variant: 'secondary', className: 'tell-choice' })))
        : h('p.small.muted', 'Add the missing part to your sentence above and press Enter.'));
  }

  function whatNowCard(answer) {
    const lines = T.pickLines(answer);
    return h('div.tell-now.stack-sm',
      lines.length
        ? h('ul.list', lines.map((l) => h('li.list-item',
          h('div.list-item-main',
            h('span.eyebrow', l.label),
            h('span.list-item-title', l.title),
            h('div.list-item-meta',
              l.course ? chip(l.course) : null,
              l.due ? dueChip(l.due) : null,
              l.reasons.length ? h('span', l.reasons.join(' · ')) : null)),
          l.start ? h('div.list-item-actions', linkButton(`Start ${l.minutes} min`, l.href, {
            variant: 'primary', size: 'sm', attrs: { onClick: () => ctrl.close('focus') },
          })) : null)))
        : callout('check', T.emptyWhatNow(answer), 'quiet'),
      answer.note ? h('p.small.muted', answer.note) : null);
  }

  function previewCard() {
    const actions = h('div.tell-actions');
    const list = h('ul.tell-rows', rows.map((row) => rowEl(row, actions)));
    paintActions(actions);
    return h('div.stack-sm.tell-preview', list, h('div.tell-foot', h('span.xs.subtle', T.engineLine(response)), actions));
  }

  function paintActions(actions) {
    const n = T.selectedCount(rows);
    mount(actions,
      button('Cancel', () => ctrl.close('cancel'), { variant: 'ghost' }),
      button(T.applyLabel(rows), () => { apply(); }, { variant: 'primary', disabled: n === 0 || busy, className: 'tell-apply' }));
  }

  function rowEl(row, actions) {
    const id = uid('tell-row');
    const box = h('input.checkbox-input', {
      type: 'checkbox', id, checked: row.checked, disabled: !!row.error || row.soon, 'aria-describedby': `${id}-detail`,
    });
    const li = h('li', { class: ['tell-row', `is-${T.rowState(row)}`] });
    box.addEventListener('change', () => {
      rows = T.setChecked(rows, row.key, box.checked);
      const now = rows.find((r) => r.key === row.key);
      li.className = `tell-row is-${T.rowState(now)}`;
      paintActions(actions);
    });
    mount(li,
      box,
      h('div.tell-row-main', { id: `${id}-detail` },
        h('label.tell-row-title', { for: id }, row.error ? (row.said || row.summary) : row.summary),
        row.error ? h('p.tell-error.small', icon('alert', { size: 14 }), `Can't apply: ${row.error}`) : null,
        row.notes.map((n) => h('p.tell-note.xs', n)),
        row.warnings.map((w) => h('p.tell-warn.small', icon('info', { size: 14 }), w)),
        row.said && !row.error ? h('p.tell-quote.xs', `“${row.said}”`) : null),
      T.canEdit(row)
        ? button('Edit', () => editRow(row), { variant: 'ghost', size: 'sm', attrs: { 'data-edit': row.key }, title: 'Change the details' })
        : null);
    return li;
  }

  updateCounter();
  if (initialText) draw();
  if (preload) loadProposal();
  else focus();
  api.get('assistant/status', null, { quiet: true }).then((s) => {
    if (active === handle && !response) {
      const c = T.statusChip(s);
      mount(engineChip, chip(c.label, { dot: true, tone: c.tone, title: c.hint || null }),
        c.showHint ? h('span.xs.subtle.tell-engine-hint', c.hint) : null);
    }
  }).catch(() => {});
  const handle = { focus, close: () => ctrl.close() };
  return handle;
}
