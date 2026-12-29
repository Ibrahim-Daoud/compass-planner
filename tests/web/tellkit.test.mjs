import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as T from '../../web/js/tellkit.js';

const response = {
  proposal_id: 7,
  engine: 'parser',
  label: 'Simple parser',
  ms: 12,
  items: [
    { key: '1', op: 'add_assessment', said: 'SW 612 quiz next monday at 1', summary: 'Add quiz: SW 612 Quiz, Mon 19 Oct 13:00',
      fields: { course_id: 5, type: 'quiz', title: 'Quiz', date: '2026-10-19', time: '13:00' }, warnings: [], notes: ['"next monday" = Mon 19 Oct'], error: null, checked: true },
    { key: '2', op: 'mark_attendance', said: 'I missed SW 610 today', summary: 'Mark absent: SW 610 Lecture, Fri 16 Oct',
      fields: { target: { source: 'event', id: 2 }, date: '2026-10-16', status: 'absent' }, warnings: ['This replaces the existing mark: late.'], notes: [], error: null, checked: true },
    { key: '3', op: 'reschedule', said: 'move the sw 610 lecture', summary: '', fields: { target: { source: 'event', id: 2 }, date: '2026-10-20' },
      warnings: [], notes: [], error: 'SW 610 Lecture repeats every week.', checked: false },
    { key: '4', op: 'what_now', said: 'what now', summary: 'Show what to do now', fields: {}, warnings: [], notes: [], error: null, checked: true },
  ],
};

test('rowsFrom keeps the changes and drops what_now', () => {
  const rows = T.rowsFrom(response);
  assert.deepEqual(rows.map((r) => r.key), ['1', '2', '3']);
  assert.equal(rows[2].checked, false);
  assert.deepEqual(T.rowsFrom({}), []);
  assert.deepEqual(T.rowsFrom(null), []);
});

test('rowState: error, off, warn, ready', () => {
  const [a, b, c] = T.rowsFrom(response);
  assert.equal(T.rowState(a), 'ready');
  assert.equal(T.rowState(b), 'warn');
  assert.equal(T.rowState(c), 'error');
  assert.equal(T.rowState({ ...a, checked: false }), 'off');
  assert.equal(T.rowState({ ...b, checked: false }), 'off');
});

test('toggling: an error row can never be checked', () => {
  let rows = T.rowsFrom(response);
  rows = T.toggleRow(rows, '1');
  assert.equal(rows[0].checked, false);
  rows = T.toggleRow(rows, '1');
  assert.equal(rows[0].checked, true);
  rows = T.toggleRow(rows, '3');
  assert.equal(rows[2].checked, false);
  assert.equal(T.setChecked(rows, '3', true)[2].checked, false);
  assert.equal(T.toggleRow(rows, 'nope'), rows);
});

test('counts and the Apply label', () => {
  let rows = T.rowsFrom(response);
  assert.equal(T.selectedCount(rows), 2);
  assert.equal(T.applyLabel(rows), 'Apply 2');
  rows = T.toggleRow(rows, '2');
  assert.equal(T.selectedCount(rows), 1);
  assert.equal(T.applyLabel(rows), 'Apply');
  rows = T.toggleRow(rows, '1');
  assert.equal(T.selectedCount(rows), 0);
});

test('selections: unchecked and error rows are sent unchecked', () => {
  let rows = T.rowsFrom(response);
  assert.deepEqual(T.selections(rows), [
    { key: '1', checked: true }, { key: '2', checked: true }, { key: '3', checked: false },
  ]);
  rows = T.toggleRow(rows, '2');
  assert.equal(T.selections(rows)[1].checked, false);
});

test('edit: values, form to edits, and validate results go back into the row', () => {
  const rows = T.rowsFrom(response);
  const values = T.editValues(rows[0]);
  assert.deepEqual(values, { course_id: 5, type: 'quiz', title: 'Quiz', date: '2026-10-19', time: '13:00', time_ref: null, weight: null });

  const edits = T.formToEdits('add_assessment', { ...values, time: '', time_ref: 'after_isha', weight: Number.NaN, title: 'Quiz 3' });
  assert.deepEqual(edits, { course_id: 5, type: 'quiz', title: 'Quiz 3', date: '2026-10-19', time: null, time_ref: 'after_isha', weight: null });
  assert.equal(T.formToEdits('add_assessment', { ...values, time: '14:00', time_ref: 'after_isha' }).time_ref, null);
  assert.deepEqual(T.mergedFields(rows[0], { title: 'Quiz 3', weight: null }), { ...rows[0].fields, title: 'Quiz 3', weight: null });

  const result = {
    ok: true, op: 'add_assessment', checked: true, error: null, summary: 'Add quiz: SW 612 Quiz 3, Mon 19 Oct 19:26',
    warnings: [], notes: ['after Isha = 19:26'],
    normalized: { course_id: 5, type: 'quiz', title: 'Quiz 3', date: '2026-10-19', time_ref: 'after_isha' },
  };
  const updated = T.replaceRow(rows, '1', result);
  assert.equal(updated[0].summary, result.summary);
  assert.deepEqual(updated[0].edits, { course_id: 5, type: 'quiz', title: 'Quiz 3', date: '2026-10-19', time: null, time_ref: 'after_isha', weight: null });
  assert.deepEqual(T.selections(updated)[0], { key: '1', checked: true, fields: updated[0].edits });
  assert.equal(updated[1], rows[1]);
});

test('edit: fixing an error row makes it selectable; a failed check keeps the row as it was', () => {
  const rows = T.rowsFrom(response);
  const good = { ok: true, normalized: { target: { source: 'task', id: 4 }, date: '2026-10-20' }, summary: 'Move task', warnings: [], notes: [], checked: true };
  const fixed = T.replaceRow(rows, '3', good);
  assert.equal(fixed[2].error, null);
  assert.equal(fixed[2].checked, true);
  assert.equal(T.selectedCount(fixed), 3);
  const failed = T.replaceRow(rows, '1', { ok: false, error: 'date: must be a date like 2026-10-20' });
  assert.equal(failed[0].error, 'date: must be a date like 2026-10-20');
  assert.equal(failed[0].summary, rows[0].summary);
  assert.equal(T.selectedCount(failed), 1);
});

test('edit: a row whose duplicate warning starts it unchecked stays unchecked after an edit', () => {
  const rows = T.rowsFrom(response);
  const dup = T.replaceRow(rows, '1', { ok: true, normalized: rows[0].fields, summary: 's', warnings: ['Already in Compass'], notes: [], checked: false });
  assert.equal(dup[0].checked, false);
  assert.equal(T.rowState(dup[0]), 'off');
});

test('all day clears the times', () => {
  const edits = T.formToEdits('add_event', { title: 'Workshop', date: '2026-10-22', all_day: true, time: '10:00', time_ref: '', end_time: '12:00', kind: 'event' });
  assert.deepEqual([edits.time, edits.time_ref, edits.end_time, edits.all_day], [null, null, null, true]);
  assert.equal(T.formToEdits('add_event', { title: 'x', date: '2026-10-22', all_day: false }).all_day, null);
});

test('editFields: one dialog per op, none for complete_task and what_now', () => {
  const lists = { courses: [{ id: 1, code: 'SW 612', title: 'Hydraulics' }], assessmentTypes: ['quiz'], categories: ['academic'], eventKinds: ['event'] };
  for (const op of ['add_assessment', 'add_task', 'add_event', 'mark_attendance', 'reschedule', 'set_mode', 'mark_assessment']) {
    const fields = T.editFields(op, lists);
    assert.ok(fields.length > 0, op);
    assert.deepEqual(fields.map((f) => f.name).filter((n) => !T.editKeys(op).includes(n)), [], `${op}: every field is an edit key`);
    assert.deepEqual(T.editKeys(op).filter((k) => !fields.some((f) => f.name === k)), [], `${op}: every edit key has a field`);
  }
  assert.deepEqual(T.editFields('complete_task', lists), []);
  assert.deepEqual(T.editFields('what_now', lists), []);
  const task = T.editFields('add_task', lists).find((f) => f.name === 'course_id');
  assert.equal(task.options[0].label, 'No course');
  const project = T.editFields('add_task', { ...lists, container: 'project' }).find((f) => f.name === 'course_id');
  assert.deepEqual([project.label, project.options[0].label], ['Project', 'No project']);
  assert.equal(task.parse(''), null);
  assert.equal(task.parse('3'), 3);
  assert.equal(T.canEdit({ op: 'add_task' }), true);
  assert.equal(T.canEdit({ op: 'complete_task' }), false);
  assert.equal(T.TIME_REF_OPTIONS.length, 16);
  assert.equal(T.TIME_REF_OPTIONS[1].value, 'before_fajr');
});

test('topics to emit after Apply', () => {
  const rows = T.rowsFrom(response);
  assert.deepEqual(T.topicsFor(rows).sort(), ['assessments', 'attendance', 'events', 'tasks']);
  assert.deepEqual(T.topicsFor([{ op: 'set_mode', fields: {} }]), ['dayplan']);
  assert.deepEqual(T.topicsFor([{ op: 'complete_task', fields: {} }]), ['tasks']);
  assert.deepEqual(T.topicsFor([{ op: 'add_event', fields: {} }]), ['events']);
  assert.deepEqual(T.topicsFor([{ op: 'reschedule', fields: { target: { source: 'task', id: 1 } } }]), ['tasks']);
  assert.deepEqual(T.topicsFor([{ op: 'reschedule', fields: { target: { source: 'assessment', id: 1 } } }]).sort(), ['assessments', 'tasks']);
  assert.deepEqual(T.topicsFor([{ op: 'reschedule', fields: { target: { source: 'event', id: 1 } } }]), ['events']);
  assert.deepEqual(T.topicsFor([]), []);
});

test('messages are calm and have no exclamation marks', () => {
  const rows = T.rowsFrom(response);
  assert.equal(T.doneMessage(rows), '3 changes made.');
  assert.equal(T.doneMessage([rows[0]]), '1 change made.');
  assert.equal(T.doneMessage([rows[1]]), 'Logged as absent. It is data, not a verdict.');
  assert.equal(T.undoMessage({ undone: [{ key: '1' }], kept: [] }), 'Undone.');
  assert.equal(T.undoMessage({ undone: [{ key: '1' }, { key: '2' }], kept: [] }), 'Undone: 2 changes.');
  assert.equal(T.undoMessage({ undone: [{ key: '1' }], kept: [{ key: '2', reason: 'SW 612 Quiz 3 was edited after this, so it was left as it is.' }] }),
    'Undone. SW 612 Quiz 3 was edited after this, so it was left as it is.');
  assert.equal(T.undoMessage({ undone: [], kept: [{ key: '2', reason: 'Left as it is.' }] }), 'Left as it is.');
  for (const msg of [T.doneMessage(rows), T.undoMessage({ undone: [{}], kept: [] }), T.emptyWhatNow({}), T.emptyWhatNow({ mode: 'mvd' })]) {
    assert.ok(!msg.includes('!'), msg);
  }
});

test('what now: Next then Then, with a Start link to Focus', () => {
  const answer = { picks: [
    { task_id: 17, title: 'Prepare: Quiz 3', course_code: 'SW 612', category: 'academic', due: '2026-10-19T13:00', reasons: ['Due in 3 d'], minutes: 25 },
    { task_id: 4, title: 'Confirm workshop', course_code: null, category: 'club', due: null, reasons: [], minutes: 25 },
  ] };
  const lines = T.pickLines(answer);
  assert.deepEqual(lines.map((l) => l.label), ['Next', 'Then']);
  assert.equal(lines[0].href, '#/focus?task=17&minutes=25');
  assert.equal(lines[0].start, true);
  assert.equal(lines[1].start, false);
  assert.equal(lines[1].course, null);
  assert.deepEqual(T.pickLines({ picks: [] }), []);
  assert.deepEqual(T.pickLines(null), []);
  assert.match(T.emptyWhatNow({ mode: 'mvd' }), /minimum day/);
});

test('text: cleaning, limits and the counter', () => {
  assert.equal(T.cleanText('  a   b \n c '), 'a b c');
  assert.equal(T.cleanText(null), '');
  assert.equal(T.textState('   '), 'empty');
  assert.equal(T.textState('hello'), 'ok');
  assert.equal(T.textState('x'.repeat(500)), 'ok');
  assert.equal(T.textState('x'.repeat(501)), 'ok'); // a pasted message (4.2)
  assert.equal(T.textState('x'.repeat(4000)), 'ok');
  assert.equal(T.textState('x'.repeat(4001)), 'long');
  assert.equal(T.isPaste('x'.repeat(501)), true);
  assert.equal(T.isPaste('x'.repeat(500)), false);
  assert.equal(T.countLabel('x'.repeat(600)), 'Pasted text, 600 / 4000');
  assert.equal(T.countLabel('short'), '');
  assert.equal(T.countLabel('x'.repeat(450)), '450 / 500');
  assert.equal(T.prefillForQuestion('SW 612 quiz'), 'SW 612 quiz ');
  assert.equal(T.prefillForQuestion(''), '');
});

test('the t key opens the box only when not typing and no dialog is open', () => {
  const key = (k, extra = {}) => ({ key: k, defaultPrevented: false, ctrlKey: false, metaKey: false, altKey: false, shiftKey: false, ...extra });
  assert.equal(T.shouldOpenOnKey(key('t')), true);
  assert.equal(T.shouldOpenOnKey(key('t'), { typing: true }), false);
  assert.equal(T.shouldOpenOnKey(key('t'), { dialogOpen: true }), false);
  assert.equal(T.shouldOpenOnKey(key('T', { shiftKey: true })), false);
  assert.equal(T.shouldOpenOnKey(key('t', { ctrlKey: true })), false);
  assert.equal(T.shouldOpenOnKey(key('t', { defaultPrevented: true })), false);
  assert.equal(T.shouldOpenOnKey(key('n')), false);
  assert.equal(T.shouldOpenOnKey(null), false);
});

test('Enter sends, Shift+Enter and composing Enter do not', () => {
  const e = (extra) => ({ key: 'Enter', shiftKey: false, ctrlKey: false, metaKey: false, altKey: false, isComposing: false, ...extra });
  assert.equal(T.isSendKey(e()), true);
  assert.equal(T.isSendKey(e({ shiftKey: true })), false);
  assert.equal(T.isSendKey(e({ isComposing: true })), false);
  assert.equal(T.isSendKey({ key: 'a' }), false);
});

test('engine line', () => {
  assert.equal(T.engineLine({ engine: 'parser', label: 'Simple parser', ms: 12 }), 'Understood by Simple parser (12 ms)');
  assert.equal(T.engineLine({ engine: 'model', label: 'Qwen', ms: 2100 }), 'Understood by Qwen (2.1 s)');
  assert.equal(T.engineLine({ engine: 'parser' }), 'Understood by Simple parser');
  assert.equal(T.engineLine(null), '');
  assert.equal(T.choiceLabel({ label: 'x'.repeat(200) }).length, 90);
  assert.equal(T.choiceLabel({ label: 'short' }), 'short');
});

test('engine line says why the model did not answer', () => {
  assert.equal(
    T.engineLine({ engine: 'parser', label: 'Simple parser', ms: 31200, fallback: 'Qwen 8B took too long, so the simple parser answered.' }),
    'Understood by Simple parser (31.2 s). Qwen 8B took too long, so the simple parser answered.');
  assert.equal(T.engineLine({ engine: 'model', label: 'Qwen 8B', ms: 1400, fallback: null }), 'Understood by Qwen 8B (1.4 s)');
});

test('status chip: Qwen when the model answers, the parser with a hint when it cannot', () => {
  assert.deepEqual(T.statusChip({ engine: 'model', label: 'Qwen 8B', hint: null }), { label: 'Qwen 8B', tone: 'success', hint: '', showHint: false });
  const cold = T.statusChip({ engine: 'model', label: 'Qwen 4B', hint: 'The first request loads the model, which takes a few seconds.' });
  assert.equal(cold.label, 'Qwen 4B');
  assert.equal(cold.showHint, false); // the model is answering: the hint stays in the tooltip
  assert.ok(cold.hint.includes('loads the model'));
  const down = T.statusChip({ engine: 'parser', label: 'Simple parser', hint: "Ollama isn't running, so the simple parser answers." });
  assert.deepEqual([down.label, down.tone, down.showHint], ['Simple parser', 'neutral', true]);
  assert.deepEqual(T.statusChip(null), { label: 'Simple parser', tone: 'neutral', hint: '', showHint: false });
  assert.equal(T.statusChip({ engine: 'parser' }).showHint, false);
});

test('a request that is coming soon is shown, never checked, never sent', () => {
  const soon = {
    key: '2', op: 'change_occurrence', said: 'skip todays lab', summary: 'Skip Lab hours on Fri 16 Oct',
    fields: { event_title: 'Lab hours', date: '2026-10-16', action: 'skip' }, warnings: [],
    notes: ["Changing a single day of a weekly event isn't available yet. It's coming soon."], error: null, checked: false, coming_soon: true,
  };
  const mood = { key: '1', op: 'set_mode', said: 'im wiped', summary: 'Make today a minimum day', fields: { mode: 'mvd' }, warnings: [], notes: [], error: null, checked: true };
  let rows = T.rowsFrom({ items: [mood, soon] });
  assert.deepEqual(rows.map((r) => [r.key, r.soon, r.checked]), [['1', false, true], ['2', true, false]]);
  assert.equal(T.rowState(rows[1]), 'off');
  assert.equal(T.canEdit(rows[1]), false);
  rows = T.setChecked(rows, '2', true);
  assert.equal(rows[1].checked, false);
  assert.equal(T.selectedCount(rows), 1);
  assert.equal(T.applyLabel(rows), 'Apply');
  assert.deepEqual(T.selections(rows), [{ key: '1', checked: true }]);
  const onlySoon = T.rowsFrom({ items: [soon] });
  assert.equal(T.selectedCount(onlySoon), 0);
  assert.deepEqual(T.selections(onlySoon), []);
});

test('tellkit: one-day changes refresh the calendar and attendance, and count as changes', () => {
  for (const op of ['skip_occurrence', 'move_occurrence', 'restore_occurrence']) {
    assert.deepEqual(T.topicsFor([{ op, fields: {} }]).sort(), ['attendance', 'events'], op);
    assert.ok(T.CHANGING_OPS.includes(op), op);
  }
});

test('editFields: the prayer-relative time is left out when prayer times are not in use', () => {
  const names = (lists) => T.editFields('add_task', lists).map((f) => f.name);
  assert.equal(names({ courses: [] }).includes('time_ref'), true);
  assert.equal(names({ courses: [], prayer: false }).includes('time_ref'), false);
  assert.equal(T.editFields('reschedule', { prayer: false }).some((f) => f.name === 'time_ref'), false);
});

test('the Tell box says what can be typed', () => {
  for (const words of ["'add task read chapter 3 by Friday'", "'I finished problem set 6'", "'what should I do now'"]) {
    assert.ok(T.TELL_EXAMPLES.includes(words), words);
  }
});

test('hasWinVoiceTyping: Win + H is offered on Windows only', () => {
  assert.equal(T.hasWinVoiceTyping('Win32'), true);
  for (const platform of ['MacIntel', 'Linux x86_64', 'iPhone', '', undefined]) assert.equal(T.hasWinVoiceTyping(platform), false, String(platform));
});
