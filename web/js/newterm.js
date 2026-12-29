// The "Start a new term" dialog: old term, what to archive, new dates. Nothing changes until the last button.

import { courseName } from './rolekit.js';
import { api, serverText, refreshCourses, refreshSettings } from './api.js';
import { store } from './store.js';
import { h, mount, button, input, field, checkbox, modal, toast, errorMessage, uid, loading } from './ui.js';
import { navigate } from './app.js';
import { rolloverBody, validateRollover, errorField, workAhead, summaryLines } from './termkit.js';

const STEPS = ['Old term', 'What to archive', 'New term'];
const STEP_OF = { old_name: 0, old_end: 0, archive_ids: 1, end_event_ids: 1, name: 2, start: 2, end: 2 };

/** openNewTerm({ onDone }) — onDone runs after a rollover has happened. */
export function openNewTerm({ onDone } = {}) {
  let step = 0;
  let busy = false;
  let preview = null;
  const archive = new Map();       // course id -> ticked
  const stop = new Map();          // loose event id -> ticked

  const inputs = {
    old_name: input({ maxlength: 60 }),
    old_end: input({ type: 'date' }),
    name: input({ maxlength: 60, placeholder: 'e.g. Spring 2027' }),
    start: input({ type: 'date' }),
    end: input({ type: 'date' }),
  };
  const errors = {};
  const errorFor = (key) => (errors[key] = h('p.form-error', { role: 'alert', hidden: true }));
  const fieldFor = (key, label) => h('div.stack-xs', field(label, inputs[key]), errorFor(key));

  const lists = h('div.stack-sm');
  const summary = h('ul.small', { 'aria-live': 'polite' });
  const panels = [
    h('div.stack-sm', fieldFor('old_name', 'Name of the term that is ending'), fieldFor('old_end', 'Its last day')),
    h('div.stack-sm', lists, errorFor('archive_ids'), errorFor('end_event_ids')),
    h('div.stack-sm', fieldFor('name', 'Name of the new term'), fieldFor('start', 'First day'),
      fieldFor('end', 'Last day'), summary),
  ];
  const holder = h('div');
  const generalError = h('p.form-error', { role: 'alert', hidden: true });
  const form = h('form.stack-sm', { id: uid('newterm'), novalidate: true },
    loading('Looking at your courses', { lines: 3 }), holder, generalError);
  const stepLabel = h('p.small.muted', { 'aria-live': 'polite' });
  const back = button('Back', () => show(step - 1), { variant: 'ghost' });
  const nextLabel = h('span.btn-label', 'Next');
  const next = h('button.btn.btn-primary', { type: 'submit', form: form.id, disabled: true }, nextLabel);
  let footer;

  const ctrl = modal({
    title: 'Start a new term',
    body: h('div.stack-sm', stepLabel, form),
    footer: (c) => {
      footer = [button('Cancel', () => c.close(), { variant: 'ghost' }), back, next];
      return footer;
    },
  });
  back.hidden = true;

  const values = () => rolloverBody({
    oldName: inputs.old_name.value, oldEnd: inputs.old_end.value, name: inputs.name.value,
    start: inputs.start.value, end: inputs.end.value,
    archiveIds: [...archive].filter(([, on]) => on).map(([id]) => id),
    endEventIds: [...stop].filter(([, on]) => on).map(([id]) => id),
  });

  function setError(el, text) {
    el.textContent = text || '';
    el.hidden = !text;
  }

  function clearErrors() {
    for (const el of [generalError, ...Object.values(errors)]) setError(el, '');
  }

  function show(to) {
    step = to;
    stepLabel.textContent = `Step ${step + 1} of ${STEPS.length}: ${STEPS[step]}`;
    back.hidden = step === 0;
    nextLabel.textContent = step === STEPS.length - 1 ? 'Start new term' : 'Next';
    if (step === 2) mount(summary, summaryLines(preview, values()).map((line) => h('li', line)));
    mount(holder, panels[step]);
    const first = panels[step].querySelector('input');
    if (first) first.focus();
  }

  function showServerError(err) {
    const { field: key, text } = errorField(serverText(err) || errorMessage(err));
    if (key) {
      show(STEP_OF[key]);
      setError(errors[key], text);
    } else {
      setError(generalError, text);
    }
  }

  function tick(map, id, fallback, label, note, warning) {
    if (!map.has(id)) map.set(id, fallback);
    const box = checkbox(label, map.get(id));
    box.control.addEventListener('change', () => map.set(id, box.control.checked));
    return h('div.stack-xs', box, note ? h('span.small.muted', note) : null,
      warning ? h('span.small', { style: { color: 'var(--danger)' } }, warning) : null);
  }

  function drawLists() {
    mount(lists,
      preview.containers.length
        ? h('p.small.muted', 'Ticked courses are archived: hidden from your lists, never deleted.')
        : h('p.small.muted', 'There is no course to archive.'),
      preview.containers.map((c) => tick(archive, c.id, c.archive, courseName(c),
        workAhead(c), c.upcoming.length ? 'Has deadlines still ahead. Archiving hides them.' : null)),
      preview.loose_events.length ? h('p.small.muted', 'Weekly events without a course. Tick the ones that stop too.') : null,
      preview.loose_events.map((e) => tick(stop, e.id, false, e.title)));
  }

  async function load(oldEnd) {
    preview = await api.get('terms/preview', { old_end: oldEnd });
    drawLists();
  }

  async function finish(out) {
    try {
      await Promise.all([refreshSettings(), refreshCourses()]);
      for (const topic of ['tasks', 'events', 'assessments']) store.emit(topic);
    } catch (err) {
      toast(errorMessage(err), { tone: 'error' });
    }
    toast('New term started.', { tone: 'success' });
    if (onDone) onDone();
    stepLabel.textContent = '';
    mount(form, h('p', `${out.current.name} has started.`),
      h('p.small.muted.wrap-anywhere', `To undo, restore this backup in Settings > Data: ${out.backup}`));
    footer[0].hidden = true;
    back.hidden = true;
    next.replaceWith(
      button('Done', () => ctrl.close(), { variant: 'ghost' }),
      button('Add courses', () => { ctrl.close(); navigate('#/setup'); }, { variant: 'primary' }));
  }

  form.addEventListener('submit', async (e) => {
    e.preventDefault();
    if (busy || !preview) return;
    clearErrors();
    const body = values();
    const problems = Object.entries(validateRollover(body)).filter(([key]) => STEP_OF[key] === step);
    if (problems.length) {
      for (const [key, text] of problems) setError(errors[key], text);
      inputs[problems[0][0]].focus();
      return;
    }
    busy = true;
    next.disabled = true;
    try {
      if (step === 0) {
        await load(body.old_end);
        show(1);
      } else if (step === 1) {
        show(2);
      } else {
        await finish(await api.post('terms/rollover', body));
      }
    } catch (err) {
      showServerError(err);
    } finally {
      busy = false;
      next.disabled = false;
    }
  });

  api.get('terms/preview').then((out) => {
    preview = out;
    inputs.old_name.value = out.suggested.old_name;
    inputs.old_end.value = out.suggested.old_end;
    form.firstChild.remove();
    next.disabled = false;
    show(0);
  }).catch((err) => {
    form.firstChild.remove();
    setError(generalError, errorMessage(err));
  });
}
