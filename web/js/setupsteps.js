// setupsteps.js: the setup wizard's steps that only some roles see (term, taught courses, projects, routines), the
// role question and the office hours rows. views/setup.js owns the wizard and passes itself in as `wiz`:
//   { draft, step(key), shell(step, lead, body, footer), nav({ onNext }), save(partial), stillOn(key) }

import { api, asList, refreshCourses } from './api.js';
import { store, currentDay, weekStartDay } from './store.js';
import * as D from './dates.js';
import { h, mount, button, field, input, selectEl, daysPicker, uid, toast } from './ui.js';
import { ROLE_CHOICES } from './rolekit.js';
import { coursesFromImport, wizardImportMessage } from './icskit.js';
import { blankRows, classesStart, courseRowsToPayloads, officeRowsToPayloads, routineRowsToPayloads } from './setupcourses.js';

/** "What will you use Compass for?": three radio buttons. */
export function roleQuestion(selected, onChange) {
  const name = uid('role');
  return h('fieldset.role-choices',
    h('legend.field-label', 'What will you use Compass for?'),
    ROLE_CHOICES.map((choice) => {
      const radio = h('input.role-radio', { type: 'radio', name, value: choice.value, checked: choice.value === selected });
      radio.addEventListener('change', () => { if (radio.checked) onChange(choice.value); });
      return h('label.role-choice', radio,
        h('span.stack-xs', h('span.strong', choice.label), h('span.small.muted', choice.hint)));
    }));
}

/** classesStart for this week and the term_start setting. */
export function classesFrom() {
  return classesStart(D.weekStart(currentDay(), weekStartDay()), store.setting('term_start', '') || '');
}

export function termStep(wiz) {
  const name = input({ value: store.setting('term_name', '') || '', maxlength: 80, placeholder: 'e.g. Spring' });
  const start = input({ type: 'date', value: store.setting('term_start', '') || '', style: 'max-width:190px' });
  const end = input({ type: 'date', value: store.setting('term_end', '') || '', style: 'max-width:190px' });
  wiz.shell(wiz.step('term'),
    'The term you are teaching now. All optional.',
    [field('Term name', name), h('div.setup-pair', field('First day', start), field('Last day', end, { hint: 'Repeating classes stop after this day.' }))],
    wiz.nav({
      onNext: async () => {
        if (start.value && end.value && end.value < start.value) throw new Error('The last day is before the first day.');
        await wiz.save({ term_name: name.value.trim(), term_start: start.value, term_end: end.value });
      },
    }));
}

const CONTAINER_TEXT = {
  teaching: {
    lead: 'The courses you teach. Only the code is needed; you can add them later under Teaching.',
    code: 'Code, e.g. CS 101', codeName: 'Course', missing: 'add a course code', another: 'Add another course',
  },
  projects: {
    lead: 'The things you are working on. A short name is enough, and tasks hang off each one.',
    code: 'Short name', codeName: 'Project', missing: 'add a short name', another: 'Add another row',
  },
};

/** `key` is 'teaching' or 'projects'. Rows are kept in wiz.draft[key] so Back keeps what was typed. */
export function containersStep(wiz, key) {
  const text = CONTAINER_TEXT[key];
  const rows = wiz.draft[key];
  const existing = store.courses().map((c) => c.code);
  const list = h('div.stack-sm');

  function drawRows() {
    mount(list, rows.map((row, i) => {
      const bind = (prop, attrs) => {
        const el = input({ value: row[prop], ...attrs });
        el.addEventListener('input', () => { row[prop] = el.value; });
        return el;
      };
      let type = null;
      if (key === 'projects') {
        type = selectEl([{ value: 'project', label: 'Project' }, { value: 'area', label: 'Ongoing area' }], row.kind || 'project', { 'aria-label': `${text.codeName} ${i + 1} type` });
        type.addEventListener('change', () => { row.kind = type.value; });
      }
      return h('div.setup-course-row.setup-container-row',
        bind('code', { placeholder: text.code, maxlength: 40, 'aria-label': `${text.codeName} ${i + 1} ${key === 'teaching' ? 'code' : 'short name'}` }),
        bind('title', { placeholder: 'Title', maxlength: 120, 'aria-label': `${text.codeName} ${i + 1} title` }),
        type);
    }));
  }
  drawRows();

  // A teaching timetable can stand in for the rows above and the class times of the next step.
  const fileIn = key === 'teaching'
    ? input({ type: 'file', accept: '.ics,text/calendar', 'aria-label': 'Choose an .ics calendar file', style: 'height:auto;padding:6px' })
    : null;
  let suggested = false;       // offer the file's courses once, so what is left over never holds the step

  async function importFile(file) {
    const res = await api.post('import/ics', { text: await file.text() });
    store.emit('assessments');
    if (res.classes) store.emit('events');
    const found = suggested ? [] : coursesFromImport(res.unmatched, 'instructor', store.courses().map((c) => c.code));
    if (found.length) {
      suggested = true;
      wiz.draft[key] = rows;
      rows.splice(0, rows.length, ...found.map(({ code, title }) => ({ ...blankRows(1)[0], code, title })));
      drawRows();
      throw new Error(`The file names ${found.length === 1 ? 'a course' : `${found.length} courses`} you have not added. `
        + 'Check the rows above, then press Continue to add them and import the file again.');
    }
    const { text: said, tone } = wizardImportMessage(res);
    toast(said, { tone, timeout: tone === 'success' ? undefined : 0 });
  }

  wiz.shell(wiz.step(key), text.lead,
    [
      existing.length ? h('p.small.muted', `Already added: ${existing.join(', ')}.`) : null,
      list,
      button(text.another, () => { rows.push(blankRows(1)[0]); drawRows(); }, { variant: 'ghost', size: 'sm' }),
      fileIn ? h('div.stack-xs',
        h('span.field-label', 'Or import your teaching timetable (.ics)'),
        fileIn,
        h('p.field-hint', 'From your university or calendar app. Courses it names that you have not added are filled in above for you to check.')) : null,
    ],
    wiz.nav({
      onNext: async () => {
        const { courses, errors } = courseRowsToPayloads(rows, store.courses().map((c) => c.code),
          { kind: key === 'teaching' ? 'teaching' : 'project', missing: text.missing });
        if (errors.length) throw new Error(errors.join('. '));
        let made = 0;
        try {
          for (const course of courses) { await api.post('courses', course); made += 1; }
        } finally {
          if (made) await refreshCourses();      // a retry after a failure must not add the same one twice
        }
        if (courses.length) { rows.splice(0, rows.length, ...blankRows()); drawRows(); }      // a retry must not add them again
        const file = fileIn && fileIn.files && fileIn.files[0];
        if (file) await importFile(file);
      },
    }));
}

function timeRow(name) {
  return {
    days: daysPicker([], () => {}, { label: `${name} days` }),
    start: input({ type: 'time', 'aria-label': `${name} starts` }),
    end: input({ type: 'time', 'aria-label': `${name} ends` }),
  };
}

const typed = (r) => ({ days: r.days.getValue(), start: r.start.value, end: r.end.value });

/** A row that has been saved is emptied, so a retry after a failure cannot add it twice. */
export function clearRow(row) {
  row.days = { getValue: () => [] };
  row.start.value = row.end.value = '';
  if (row.location) row.location.value = '';
  if (row.title) row.title.value = '';
}

/** Office hours for the instructor's timetable step: { body, rows, read(from, until) }. */
export function officeHours(known) {
  if (known.some((e) => e.kind === 'office_hours')) {
    return { body: h('p.small.muted', 'Your office hours are already in the calendar.'), rows: [], read: () => ({ events: [], errors: [], sources: [] }) };
  }
  const rows = [1, 2].map((n) => ({ ...timeRow(`Office hours ${n}`), location: input({ placeholder: 'Room', maxlength: 80, 'aria-label': `Office hours ${n} room` }) }));
  return {
    rows,
    body: h('div.stack-sm',
      h('h2.h4', 'Office hours'),
      h('p.small.muted', 'Optional. Use the second line if another day has a different time.'),
      rows.map((r) => h('div.setup-class-row', r.days, h('div.setup-class-times', field('Starts', r.start), field('Ends', r.end), field('Room', r.location))))),
    read: (from, until) => officeRowsToPayloads(rows.map((r) => ({ ...typed(r), location: r.location.value })), { from, until }),
  };
}

export async function routinesStep(wiz) {
  let known = [];
  try { known = asList(await api.list('events', { recurrence: 'weekly' })); } catch { /* nothing to compare with */ }
  if (!wiz.stillOn('routines')) return;
  const mine = known.filter((e) => e.kind === 'work' || e.kind === 'personal');
  const rows = [1, 2, 3].map((n) => ({
    ...timeRow(`Routine ${n}`),
    title: input({ placeholder: 'Name, e.g. Team meeting', maxlength: 120, 'aria-label': `Routine ${n} name` }),
    kind: selectEl([{ value: 'work', label: 'Work' }, { value: 'personal', label: 'Personal' }], 'work', { 'aria-label': `Routine ${n} type` }),
  }));
  wiz.shell(wiz.step('routines'),
    'Things that happen every week, so Today plans around them. Leave this empty to skip it.',
    [
      mine.length ? h('p.small.muted', `Already weekly: ${mine.map((e) => e.title).join(', ')}.`) : null,
      rows.map((r) => h('div.setup-class-row', h('div.setup-routine-head', r.title, r.kind), r.days, h('div.setup-class-times', field('Starts', r.start), field('Ends', r.end)))),
    ],
    wiz.nav({
      onNext: async () => {
        const { events, errors, sources } = routineRowsToPayloads(
          rows.map((r) => ({ ...typed(r), title: r.title.value, kind: r.kind.value })), known,
          { from: D.weekStart(currentDay(), weekStartDay()) });
        if (errors.length) throw new Error(errors.join('. '));
        let made = 0;
        try {
          for (const event of events) {
            await api.create('events', event);
            known.push(event);
            clearRow(rows[sources[made]]);
            made += 1;
          }
        } finally {
          if (made) store.emit('events');
        }
      },
    }));
}
