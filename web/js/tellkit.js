// tellkit.js: pure helpers behind the Tell box (no DOM, no fetch), so they can be unit-tested.
// tell.js builds the box, the preview card and the Undo toast from these.
//
// A "row" is one proposed change from POST /api/assistant/interpret:
//   { key, op, said, summary, fields, warnings, notes, error, checked, edits? }
// `checked` is whether the row will be applied; `edits` is the overlay sent to /apply when the row was edited.

import { courseName } from './rolekit.js';

export const MAX_TEXT = 500;      // a spoken or typed sentence
export const MAX_PASTE = 4000;    // a pasted email or announcement (V3-DESIGN 4.2)

/** Ops that change something. `what_now` only answers. */
export const CHANGING_OPS = [
  'add_assessment', 'add_task', 'add_event', 'mark_attendance', 'reschedule', 'set_mode', 'complete_task', 'mark_assessment',
  'skip_occurrence', 'move_occurrence', 'restore_occurrence',
];

const EDIT_KEYS = {
  add_assessment: ['course_id', 'type', 'title', 'date', 'time', 'time_ref', 'weight'],
  add_task: ['title', 'course_id', 'category', 'date', 'time', 'time_ref', 'estimate_min'],
  add_event: ['title', 'date', 'time', 'time_ref', 'end_time', 'all_day', 'kind'],
  mark_attendance: ['status', 'date'],
  reschedule: ['date', 'time', 'time_ref'],
  set_mode: ['mode', 'date'],
  mark_assessment: ['status'],
};

const PRAYERS = [['fajr', 'Fajr'], ['dhuhr', 'Dhuhr'], ['asr', 'Asr'], ['maghrib', 'Maghrib'], ['isha', 'Isha']];
export const TIME_REF_OPTIONS = [
  { value: '', label: 'Not prayer-relative' },
  ...['before', 'at', 'after'].flatMap((w) => PRAYERS.map(([k, name]) => ({ value: `${w}_${k}`, label: `${w} ${name}` }))),
];

// ------------------------------------------------------------------ text
/** The text to send: trimmed, spaces collapsed. Returns '' when there is nothing to send. */
export function cleanText(text) {
  return String(text ?? '').replace(/\s+/g, ' ').trim();
}

/** 'ok' | 'empty' | 'long' for what is in the box. */
export function textState(text) {
  const t = cleanText(text);
  if (!t) return 'empty';
  return t.length > MAX_PASTE ? 'long' : 'ok';
}

/** Whether the text is a pasted message rather than a sentence. */
export function isPaste(text) {
  return cleanText(text).length > MAX_TEXT;
}

/** "Pasted text, 1204 / 4000" for a message, "450 / 500" close to the sentence cap, else ''. */
export function countLabel(text) {
  const n = cleanText(text).length;
  if (n > MAX_TEXT) return `Pasted text, ${n} / ${MAX_PASTE}`;
  return n >= MAX_TEXT - 60 ? `${n} / ${MAX_TEXT}` : '';
}

/** When a question has no buttons, the box keeps the words so the answer can be added to them. */
export function prefillForQuestion(text) {
  const t = cleanText(text);
  return t ? `${t} ` : '';
}

/**
 * Should this key press open the Tell box? `t` alone, from anywhere the user is not typing and no dialog is open.
 * (`g t` is handled before this by the chord logic in app.js.)
 */
export function shouldOpenOnKey(e, { typing = false, dialogOpen = false } = {}) {
  if (!e || e.defaultPrevented || e.ctrlKey || e.metaKey || e.altKey || e.shiftKey) return false;
  if (typing || dialogOpen) return false;
  return e.key === 't';
}

/** Enter sends; Shift+Enter is a new line; Enter while an input method is composing is not a send. */
export function isSendKey(e) {
  return !!e && e.key === 'Enter' && !e.shiftKey && !e.ctrlKey && !e.metaKey && !e.altKey && !e.isComposing;
}

// ------------------------------------------------------------------ rows
/** Rows to show for a response: the changes only ("what now" is an answer, not a row). */
export function rowsFrom(response) {
  const items = (response && Array.isArray(response.items)) ? response.items : [];
  return items
    .filter((it) => CHANGING_OPS.includes(it.op) || it.coming_soon)
    .map((it) => ({
      key: String(it.key),
      op: it.op,
      said: it.said || '',
      summary: it.summary || '',
      fields: it.fields || {},
      warnings: it.warnings || [],
      notes: it.notes || [],
      error: it.error || null,
      soon: !!it.coming_soon, // a request Compass cannot do yet: shown, never applied
      checked: !it.error && !it.coming_soon && it.checked !== false,
    }));
}

/** 'error' (cannot be applied) | 'off' (unchecked) | 'warn' (will apply, with a note) | 'ready'. */
export function rowState(row) {
  if (row.error) return 'error';
  if (row.soon || !row.checked) return 'off';
  return row.warnings && row.warnings.length ? 'warn' : 'ready';
}

/** A row with an error, or one that is coming soon, can never be checked. */
export function setChecked(rows, key, checked) {
  return rows.map((r) => (r.key === key ? { ...r, checked: !!checked && !r.error && !r.soon } : r));
}

export function toggleRow(rows, key) {
  const row = rows.find((r) => r.key === key);
  return row ? setChecked(rows, key, !row.checked) : rows;
}

export function selectedRows(rows) {
  return rows.filter((r) => r.checked && !r.error && !r.soon);
}

export function selectedCount(rows) {
  return selectedRows(rows).length;
}

/** "Apply" for one change, "Apply 2" for more. */
export function applyLabel(rows) {
  const n = selectedCount(rows);
  return n > 1 ? `Apply ${n}` : 'Apply';
}

/** Body of POST /api/assistant/apply `items`. Edited rows carry their overlay. */
export function selections(rows) {
  return rows.filter((r) => !r.soon).map((r) => {
    const on = r.checked && !r.error;
    return on && r.edits ? { key: r.key, checked: true, fields: r.edits } : { key: r.key, checked: on };
  });
}

/** Whether a row has an Edit button. */
export function canEdit(row) {
  return Object.prototype.hasOwnProperty.call(EDIT_KEYS, row.op);
}

export function editKeys(op) {
  return EDIT_KEYS[op] || [];
}

// ------------------------------------------------------------------ editing
const blank = (v) => v === undefined || v === null || v === '' || (typeof v === 'number' && Number.isNaN(v));

/**
 * What a row's Edit dialog starts with. A prayer-relative time shows in its own field and leaves `time` empty.
 */
export function editValues(row) {
  const f = row.fields || {};
  const values = {};
  for (const key of editKeys(row.op)) values[key] = f[key] === undefined ? null : f[key];
  if (values.all_day === null) values.all_day = false;
  return values;
}

/**
 * The fields to send to /validate after the dialog: the row's own fields with the form laid over them.
 * Empty inputs become null (which clears the field). A time and a prayer-relative time are never sent together.
 */
export function formToEdits(op, values) {
  const edits = {};
  for (const key of editKeys(op)) {
    const v = values[key];
    edits[key] = blank(v) || v === false ? null : v;
  }
  if ('time' in edits) {
    if (edits.all_day) {
      edits.time = null; edits.time_ref = null; edits.end_time = null;
    } else if (edits.time) {
      edits.time_ref = null;
    } else if (edits.time_ref) {
      edits.time = null;
    }
  }
  return edits;
}

export function mergedFields(row, edits) {
  return { ...(row.fields || {}), ...edits };
}

/** After a successful /validate: the overlay to send on Apply. Every editable key is listed, so a cleared one stays cleared. */
export function overlayFromNormalized(op, normalized) {
  const overlay = {};
  for (const key of editKeys(op)) overlay[key] = normalized[key] === undefined ? null : normalized[key];
  return overlay;
}

/** Put a /validate result into a row. A row that does not validate keeps its last good state and shows no change. */
export function replaceRow(rows, key, result) {
  return rows.map((r) => {
    if (r.key !== key) return r;
    if (!result || !result.ok) return { ...r, error: (result && result.error) || r.error };
    return {
      ...r,
      fields: result.normalized,
      summary: result.summary,
      warnings: result.warnings || [],
      notes: result.notes || [],
      error: null,
      checked: result.checked !== false,
      edits: overlayFromNormalized(r.op, result.normalized),
    };
  });
}

/** Field definitions for `buildForm` for a row's Edit dialog. `lists` holds the option lists from ui.js. */
export function editFields(op, lists = {}) {
  const courses = (lists.courses || []).map((c) => ({ value: c.id, label: courseName(c, ' ') }));
  const opt = (arr) => (arr || []).map((o) => (typeof o === 'string' ? { value: o, label: o } : o));
  const container = lists.container || 'course'; // rolekit words(): "project" for the other role
  const course = (required) => ({
    name: 'course_id', label: container.charAt(0).toUpperCase() + container.slice(1), type: 'select', required,
    options: required ? courses : [{ value: '', label: `No ${container}` }, ...courses], parse: (v) => (v === '' || v == null ? null : Number(v)),
  });
  const date = (required = true) => ({ name: 'date', label: 'Day', type: 'date', required });
  const time = { name: 'time', label: 'Time', type: 'time' };
  // `lists.prayer` false: prayer times are not in use, so no time is offered relative to them.
  const timeRef = lists.prayer === false ? [] : [{ name: 'time_ref', label: 'Or relative to a prayer', type: 'select', options: TIME_REF_OPTIONS }];
  switch (op) {
    case 'add_assessment':
      return [course(true), { name: 'type', label: 'Type', type: 'select', required: true, options: opt(lists.assessmentTypes) },
        { name: 'title', label: 'Title', type: 'text', required: true, full: true }, date(), time, ...timeRef,
        { name: 'weight', label: 'Weight (%)', type: 'number', min: 0, max: 100, step: 'any' }];
    case 'add_task':
      return [{ name: 'title', label: 'Task', type: 'text', required: true, full: true }, course(false),
        { name: 'category', label: 'Category', type: 'select', options: opt(lists.categories) }, date(false), time, ...timeRef,
        { name: 'estimate_min', label: 'Minutes', type: 'number', min: 1, max: 1440 }];
    case 'add_event':
      return [{ name: 'title', label: 'Title', type: 'text', required: true, full: true }, date(),
        { name: 'all_day', label: 'All day', type: 'checkbox' }, time, ...timeRef,
        { name: 'end_time', label: 'Ends', type: 'time' }, { name: 'kind', label: 'Kind', type: 'select', options: opt(lists.eventKinds) }];
    case 'mark_attendance':
      return [{ name: 'status', label: 'Mark', type: 'select', required: true, options: opt(['present', 'absent', 'late', 'excused']) }, date()];
    case 'reschedule':
      return [date(), time, ...timeRef];
    case 'set_mode':
      return [{ name: 'mode', label: 'Day type', type: 'select', required: true,
        options: [{ value: 'mvd', label: 'Minimum day' }, { value: 'normal', label: 'Normal day' }] }, date(false)];
    case 'mark_assessment':
      return [{ name: 'status', label: 'Mark as', type: 'select', required: true, options: opt(['submitted', 'missed']) }];
    default:
      return [];
  }
}

// ------------------------------------------------------------------ after Apply
/** Store topics to emit so open views reload what they show. */
export function topicsFor(rows) {
  const topics = new Set();
  for (const r of rows) {
    const source = r.fields && r.fields.target && r.fields.target.source;
    switch (r.op) {
      case 'add_assessment': case 'mark_assessment': topics.add('assessments'); topics.add('tasks'); break; // the engine task follows
      case 'add_task': case 'complete_task': topics.add('tasks'); break;
      case 'add_event': topics.add('events'); break;
      case 'mark_attendance': topics.add('attendance'); break;
      case 'set_mode': topics.add('dayplan'); break;
      case 'skip_occurrence': case 'move_occurrence': case 'restore_occurrence': topics.add('events'); topics.add('attendance'); break;
      case 'reschedule':
        topics.add(source === 'assessment' ? 'assessments' : source === 'event' ? 'events' : 'tasks');
        if (source === 'assessment') topics.add('tasks');
        break;
      default: break;
    }
  }
  return [...topics];
}

export function changeCount(n) {
  return n === 1 ? '1 change made.' : `${n} changes made.`;
}

/** The toast after Apply. Calm, no exclamation marks. */
export function doneMessage(rows) {
  if (rows.length === 1 && rows[0].op === 'mark_attendance' && rows[0].fields && rows[0].fields.status === 'absent') {
    return 'Logged as absent. It is data, not a verdict.';
  }
  return changeCount(rows.length);
}

/** The toast after Undo. `kept` is [{key, reason}] from /undo. */
export function undoMessage(result) {
  const undone = (result && result.undone) ? result.undone.length : 0;
  const kept = (result && result.kept) ? result.kept : [];
  if (kept.length && !undone) return kept.map((k) => k.reason).join(' ');
  const base = undone === 1 ? 'Undone.' : `Undone: ${undone} changes.`;
  return kept.length ? `${base} ${kept.map((k) => k.reason).join(' ')}` : base;
}

// ------------------------------------------------------------------ what now
export function focusHref(taskId, minutes) {
  return `#/focus?task=${encodeURIComponent(taskId)}&minutes=${encodeURIComponent(minutes || 25)}`;
}

/** Lines of the "what now" card: Next, then Then. */
export function pickLines(answer) {
  const picks = (answer && answer.picks) || [];
  return picks.map((p, i) => ({
    label: i === 0 ? 'Next' : 'Then',
    taskId: p.task_id,
    title: p.title,
    course: p.course_code || null,
    category: p.category,
    due: p.due || null,
    reasons: p.reasons || [],
    minutes: p.minutes || 25,
    href: focusHref(p.task_id, p.minutes || 25),
    start: i === 0,
  }));
}

/** Short line under the what-now card when nothing is queued. */
export function emptyWhatNow(answer) {
  return answer && answer.mode === 'mvd'
    ? 'It is a minimum day. Nothing is pinned, so rest is a fine plan.'
    : 'Nothing is pinned or due. You can stop here.';
}

// ------------------------------------------------------------------ which engine
/** The chip under the card: which engine understood, and how long it took. */
export function engineLine(response) {
  if (!response) return '';
  const label = response.label || (response.engine === 'model' ? 'Qwen' : 'Simple parser');
  const ms = Number.isFinite(response.ms) ? response.ms : null;
  const time = ms === null ? '' : ms >= 1000 ? ` (${(ms / 1000).toFixed(1)} s)` : ` (${ms} ms)`;
  const why = response.fallback ? `. ${response.fallback}` : ''; // after a fallback: why the model did not answer
  return `Understood by ${label}${time}${why}`;
}

// ------------------------------------------------------------------ the engine chip
/** The chip next to Send, from GET /api/assistant/status: `{label, tone, hint}`. `hint` is a short note when the
 *  model is not the one answering (Ollama off, not installed, switched off) and a quiet one while it is cold. */
export function statusChip(status) {
  const model = !!status && status.engine === 'model';
  const label = (status && status.label) || 'Simple parser';
  const hint = status && status.hint ? String(status.hint) : '';
  return { label, tone: model ? 'success' : 'neutral', hint, showHint: !model && !!hint };
}

/** Question buttons: the labels, shortened for narrow screens. */
export function choiceLabel(choice, max = 90) {
  const label = String(choice.label || '');
  return label.length > max ? `${label.slice(0, max - 1)}…` : label;
}

/** Shown under the box: what a sentence can do, with no model needed. */
export const TELL_EXAMPLES = "Try 'add task read chapter 3 by Friday', 'I finished problem set 6' or 'what should I do now'.";

/** Win + H is Windows voice typing; other systems are not told to press it. */
export function hasWinVoiceTyping(platform) {
  return /^win/i.test(String(platform || ''));
}
