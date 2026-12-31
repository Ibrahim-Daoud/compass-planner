// Setup: the first-run wizard. Shown automatically while the setup_done setting is false, and reopened from
// Settings > General ("Run setup again"). Every step is skippable; each step saves as you go on.
// Every step moves focus to its heading, so a keyboard or screen reader user lands in the right place.
//
// The first question is the role; rolekit.stepsFor(role) then picks the steps. A student sees: welcome (name,
// university, programme), week (week start, class days, wake and sleep, last day of term), courses (add rows or
// import an .ics calendar), timetable (class days and times), exams (midterm and final dates), modules (club,
// career, research, prayer), connections (Moodle address, Windows notifications, Start with Windows), done.
// The steps only other roles see are in ../setupsteps.js.

import { api, asList, saveSettings, refreshCourses } from '../api.js';
import { store, currentDay, weekStartDay } from '../store.js';
import {
  h, mount, button, linkButton, field, input, switchEl, daysPicker, icon, chip, toast, selectEl,
} from '../ui.js';
import * as A from '../alertskit.js';
import { modulesOf, MODULE_LABELS, prayerPatch } from '../modulekit.js';
import { navigate } from '../app.js';
import { blankRows, blankRow, courseRowsToPayloads, examsToAsk, examRowsToPayloads, classesToAsk, classRowsToPayloads, termEndProblem, doneScreen } from '../setupcourses.js';
import { roleOf, rolePatch, stepsFor, presetFor, words, isStudyKind, welcomeText } from '../rolekit.js';
import { suggestCourses, wizardImportMessage } from '../icskit.js';
import { roleQuestion, classesFrom, termStep, containersStep, routinesStep, officeHours, clearRow } from '../setupsteps.js';

const TITLES = {
  welcome: 'Welcome to Compass',
  week: 'Your week',
  term: 'This term',
  courses: 'Your courses',
  teaching: 'What you teach',
  projects: 'Your projects',
  timetable: 'Your timetable',
  routines: 'Your routines',
  exams: 'Your exams',
  modules: 'What to show',
  connections: 'Connections',
  done: 'You are set up',
};

const MODULE_HINTS = {
  club: 'Decisions, people and tasks for a student club or society you help run.',
  career: 'Certifications, applications and other study outside your degree.',
  research: 'Lab or research assistant work that repeats each week.',
  prayer: 'Prayer times kept free in your day. Set your location in Settings, under Meals and prayer.',
  work: 'Log the hours you work at a job or role, with a timer and a monthly timesheet.',
};

/** Where another role needs different words from MODULE_HINTS. */
const ROLE_HINTS = {
  instructor: { club: 'Decisions, people and tasks for a club or group you help run.', career: 'Certifications, applications and other learning.', research: 'Research work that repeats each week.' },
  other: { club: 'Decisions, people and tasks for a club or group you help run.', career: 'Certifications, applications and other learning.', research: 'Research work that repeats each week.' },
};

const stepOf = (key) => ({ key, title: TITLES[key] });

export async function render(root, ctx) {
  let s;
  try {
    s = await api.get('settings');
    store.set('settings', s);
  } catch {
    s = store.get('settings') || {};
  }
  if (ctx.signal.aborted) return undefined;

  let index = 0;
  const wasDone = s.setup_done === true;
  // What the user has typed so far. Written to the server when they press Continue.
  const draft = {
    profile_name: s.profile_name || '',
    university: s.university || '',
    programme: s.programme || '',
    class_days: Array.isArray(s.class_days) ? [...s.class_days] : [1, 2, 3, 4, 5],
    week_start: weekStartDay(s),
    wake_time: s.wake_time || '07:30',
    sleep_time: s.sleep_time || '23:30',
    modules: modulesOf(s),
    moodle_url: s.moodle_url || '',
    term_start: s.term_start || '',
    term_end: s.term_end || '',
    role: roleOf(s),
    courses: blankRows(),
    teaching: blankRows(),
    projects: blankRows(),
  };
  // The stored role is "student" before anyone has answered, so a first run starts with no answer shown.
  let rolePicked = wasDone || draft.role !== 'student';
  let alertsState = null;
  let alertsTried = false;
  const wrap = h('div.setup');
  mount(root, wrap);
  let progressEl = null;
  const steps = () => [...stepsFor(draft.role), 'done'];
  const currentKey = () => steps()[index];
  const stillOn = (key) => !ctx.signal.aborted && currentKey() === key;
  // The words of the role picked on this screen, which may not be saved yet.
  const say = () => words({ role: draft.role });

  // ------------------------------------------------------------- saving
  async function save(partial) {
    const merged = await saveSettings(partial);
    s = merged;
    return merged;
  }

  async function finish() {
    if (s.setup_done !== true) {
      try { await save({ setup_done: true }); } catch { /* the wizard can be opened again from Settings */ }
    }
    // Today's "Start here" card was read when the page loaded, before any of this was added.
    try { store.set('onboarding', (await api.get('bootstrap', undefined, { quiet: true })).onboarding); } catch { /* a reload shows it */ }
  }

  // The pages of a role are applied only when the role changes, so running setup again keeps your choices.
  const rolePick = () => (draft.role !== roleOf(s) ? rolePatch(s, draft.role) : null);

  async function skipAll() {
    // Skipping from the first step keeps the role just chosen. "Close" on a second run changes nothing.
    const picked = !wasDone && rolePick();
    if (picked) await save(picked);
    await finish();
    navigate('#/today');
  }

  function go(next) {
    index = Math.max(0, Math.min(steps().length - 1, next));
    draw();
  }

  // ------------------------------------------------------------- chrome
  function progress() {
    const all = steps();
    return h('div.setup-progress',
      h('ol.setup-dots', { 'aria-hidden': 'true' }, all.map((key, i) => h('li', { class: ['setup-dot', i === index && 'is-current', i < index && 'is-past'] }))),
      h('p.small.muted', { 'aria-live': 'polite' }, `Step ${index + 1} of ${all.length}`));
  }

  function nav({ nextLabel = 'Continue', onNext, last = false }) {
    const error = h('p.small.setup-error', { role: 'alert' });
    const next = button(nextLabel, async () => {
      error.textContent = '';
      try {
        const ok = onNext ? await onNext() : true;
        if (ok !== false) go(index + 1);
      } catch (err) {
        error.textContent = err.message || 'That did not save.';
        throw Object.assign(err, { handled: true });
      }
    }, { variant: 'primary' });
    return h('div.stack-sm',
      error,
      h('div.setup-nav',
        index > 0 && !last ? button('Back', () => go(index - 1), { variant: 'ghost' }) : h('span'),
        h('span.spacer'),
        last ? null : button(wasDone ? 'Close' : 'Skip setup', skipAll, { variant: 'quiet' }),
        last ? null : next));
  }

  function shell(step, lead, body, footer) {
    const heading = h('h1.setup-title', { id: 'setup-heading', tabindex: '-1' }, step.title);
    mount(wrap,
      h('div.setup-brand', h('img', { src: '/img/logo.png', alt: '', width: 28, height: 28 }), h('span', 'Compass')),
      h('section.setup-card', { 'aria-labelledby': 'setup-heading' },
        progressEl = progress(),
        heading,
        lead ? h('p.setup-lead', lead) : null,
        h('div.stack', body),
        footer));
    heading.focus({ preventScroll: true });
  }

  // -------------------------------------------------------------- steps
  function stepWelcome() {
    const name = input({ value: draft.profile_name, autocomplete: 'name', maxlength: 80, placeholder: 'Your name' });
    const rest = h('div.stack');
    let uni;
    let prog;
    const keep = () => {
      draft.profile_name = name.value;
      if (uni) draft.university = uni.value;
      if (prog) draft.programme = prog.value;
    };

    const text = () => welcomeText(rolePicked ? draft.role : null);

    function drawRest() {
      const { nameHint, orgLabel, orgPlaceholder, programme } = text();
      uni = input({ value: draft.university, maxlength: 120, placeholder: orgPlaceholder });
      prog = programme ? input({ value: draft.programme, maxlength: 120, placeholder: programme.placeholder }) : null;
      mount(rest,
        field('Your name', name, { hint: nameHint }),
        field(orgLabel, uni),
        prog ? field(programme.label, prog, { hint: programme.hint }) : null);
    }
    drawRest();

    const question = roleQuestion(rolePicked ? draft.role : null, (role) => {
      keep();
      draft.role = role;
      rolePicked = true;
      drawRest();
      wrap.querySelector('.setup-lead').textContent = text().lead;
      const fresh = progress();
      progressEl.replaceWith(fresh);
      progressEl = fresh;
    });

    return shell(stepOf('welcome'),
      text().lead,
      [question, rest, wasDone ? null : h('p.small.muted.row',
        'Already used Compass on another computer?',
        button('Restore a backup', () => navigate('#/settings?section=data'), { size: 'sm', variant: 'quiet', icon: 'upload' }))],
      nav({
        onNext: async () => {
          keep();
          const patch = { profile_name: draft.profile_name, university: draft.university, programme: draft.programme };
          Object.assign(patch, rolePick());
          await save(patch);
          draft.modules = modulesOf(s);
        },
      }));
  }

  function stepWeek() {
    const student = draft.role === 'student';
    const other = draft.role === 'other';
    const daysName = other ? 'Work days' : 'Class days';
    const days = daysPicker(draft.class_days, (v) => { draft.class_days = v; }, { label: other ? 'Days you work' : 'Days you have classes' });
    const wake = input({ type: 'time', value: draft.wake_time, style: 'max-width:150px' });
    const sleep = input({ type: 'time', value: draft.sleep_time, style: 'max-width:150px' });
    const termStart = input({ type: 'date', value: draft.term_start, style: 'max-width:190px' });
    const termEnd = input({ type: 'date', value: draft.term_end, style: 'max-width:190px' });
    const weekStartSel = selectEl([{ value: 1, label: 'Monday' }, { value: 6, label: 'Saturday' }, { value: 0, label: 'Sunday' }], draft.week_start, { 'aria-label': 'Week starts on', style: 'max-width:170px' });
    return shell(stepOf('week'),
      `Compass plans around your ${other ? 'work' : 'classes'} and your sleep. You can change all of this in Settings later.`,
      [
        field('Week starts on', weekStartSel, { hint: 'The first day of the week in the calendar, weekly review and weekly totals.' }),
        h('div.field', h('span.field-label', daysName), days, h('p.field-hint', other ? 'The days you usually work.' : student ? 'Days you have classes.' : 'Days you teach.')),
        h('div.setup-pair',
          field('I usually wake at', wake),
          field('I usually sleep at', sleep)),
        student ? h('div.setup-pair',
          field('First day of term', termStart, { hint: 'Optional. Classes start from this day.' }),
          field('Last day of term', termEnd, { hint: 'Optional. Classes stop after this day.' })) : null,
      ],
      nav({
        onNext: async () => {
          draft.wake_time = wake.value || draft.wake_time;
          draft.sleep_time = sleep.value || draft.sleep_time;
          draft.class_days = days.getValue();
          draft.week_start = Number(weekStartSel.value);
          if (student) {
            if (termStart.validity.badInput || termEnd.validity.badInput) throw new Error('Finish the term date or clear it.');
            if (termStart.value && termEnd.value && termEnd.value < termStart.value) throw new Error('The last day is before the first day.');
            draft.term_start = termStart.value;
            draft.term_end = termEnd.value;
          }
          await save({ week_start: draft.week_start, class_days: draft.class_days, wake_time: draft.wake_time, sleep_time: draft.sleep_time, ...(student ? { term_start: draft.term_start, term_end: draft.term_end } : {}) });
        },
      }));
  }

  function stepCourses() {
    const existing = store.courses().map((c) => c.code);
    const rows = draft.courses;
    const list = h('div.stack-sm');
    const fileIn = input({ type: 'file', accept: '.ics,text/calendar', 'aria-label': 'Choose an .ics calendar file', style: 'height:auto;padding:6px' });

    let suggested = false;       // offer the file's courses once, so what is left over never holds the step

    function drawRows() {
      mount(list, rows.map((row, i) => {
        const bind = (key, attrs) => {
          const el = input({ value: row[key], ...attrs });
          el.addEventListener('input', () => { row[key] = el.value; });
          return el;
        };
        return h('div.setup-course-row',
          bind('code', { placeholder: 'Code, e.g. CS 101', maxlength: 40, 'aria-label': `Course ${i + 1} code` }),
          bind('title', { placeholder: 'Title', maxlength: 120, 'aria-label': `Course ${i + 1} title` }),
          bind('instructor', { placeholder: 'Instructor', maxlength: 120, 'aria-label': `Course ${i + 1} instructor` }),
          bind('credits', { placeholder: 'Credits', inputmode: 'decimal', 'aria-label': `Course ${i + 1} credits` }),
          bind('absence_limit', { placeholder: 'Max absences', inputmode: 'numeric', 'aria-label': `Course ${i + 1} classes you can miss`, title: 'How many classes you can miss before an attendance warning (from the syllabus). Some universities call this DN or FA.' }));
      }));
    }
    drawRows();

    return shell(stepOf('courses'),
      'Add the courses you take this term now, or skip and add them later under Courses. Only the code is needed.',
      [
        existing.length ? h('p.small.muted', `Already added: ${existing.join(', ')}.`) : null,
        list,
        h('p.field-hint', 'Max absences is the number of classes you can miss before a warning, from the syllabus. Leave it empty if there is no limit.'),
        button('Add another row', () => { rows.push(blankRow()); drawRows(); }, { variant: 'ghost', size: 'sm' }),
        h('div.stack-xs',
          h('span.field-label', 'Or import a calendar (.ics)'),
          fileIn,
          h('p.field-hint', 'Your timetable or deadlines, from your university or calendar app (in Moodle: Calendar, then Export calendar). Courses it names that you have not added are filled in above for you to check.')),
      ],
      nav({
        onNext: async () => {
          const { courses, errors } = courseRowsToPayloads(rows, store.courses().map((c) => c.code));
          if (errors.length) throw new Error(errors.join('. '));
          let made = 0;
          try {
            for (const course of courses) { await api.post('courses', course); made += 1; }
          } finally {
            if (made) await refreshCourses();      // a retry after a failure must not add the same course twice
          }
          if (courses.length) draft.courses = blankRows();
          const file = fileIn.files && fileIn.files[0];
          if (file) {
            const res = await api.post('import/ics', { text: await file.text() });
            store.emit('assessments');
            if (res.classes) store.emit('events');
            const found = suggested ? [] : suggestCourses(res.unmatched);
            if (found.length) {
              suggested = true;
              draft.courses = rows;
              rows.splice(0, rows.length, ...found.map((course) => ({ ...blankRow(), ...course })));
              drawRows();
              throw new Error(`The file names ${found.length === 1 ? 'a course' : `${found.length} courses`} you have not added. `
                + 'Check the rows above, then press Continue to add them and import the file again.');
            }
            const { text, tone } = wizardImportMessage(res);
            toast(text, { tone, timeout: tone === 'success' ? undefined : 0 });      // a warning stays until closed
          }
        },
      }));
  }

  async function stepTimetable() {
    let known = [];
    try { known = asList(await api.list('events')).filter((e) => e.recurrence === 'weekly' || e.source_uid); } catch { /* ask for all of them */ }
    if (!stillOn('timetable')) return;
    const instructor = draft.role === 'instructor';
    const office = instructor ? officeHours(known) : null;
    const rows = classesToAsk(store.courses(), known).map((course) => {
      const name = `${course.code} ${course.kind === 'teaching' ? 'class' : course.kind}`;
      return {
        course,
        days: daysPicker([], () => {}, { label: `${name} days` }),
        start: input({ type: 'time', 'aria-label': `${name} starts` }),
        end: input({ type: 'time', 'aria-label': `${name} ends` }),
        location: input({ placeholder: 'Room', maxlength: 80, 'aria-label': `${name} room` }),
      };
    });
    shell(stepOf('timetable'),
      `When each class ${instructor ? 'you teach ' : ''}meets. Today plans around these. Pick no days to skip one; a second time slot can be added on the course page.`,
      [
        rows.length
          ? rows.map((r) => h('div.setup-class-row', h('span.strong', r.course.code), r.days, h('div.setup-class-times', field('Starts', r.start), field('Ends', r.end), field('Room', r.location))))
          : h('p.small.muted', store.courses().length
            ? 'Every course already has its class times.'
            : 'No courses yet. Add class times later on each course page, or go Back and add a course first.'),
        office ? office.body : null,
      ],
      nav({
        onNext: async () => {
          const from = classesFrom();
          const until = store.setting('term_end', '');
          const classes = classRowsToPayloads(
            rows.map((r) => ({ ...r.course, days: r.days.getValue(), start: r.start.value, end: r.end.value, location: r.location.value })),
            { from, until });
          const hours = office ? office.read(from, until) : { events: [], errors: [], sources: [] };
          const errors = [...classes.errors, ...hours.errors];
          if (errors.length) throw new Error(errors.join('. '));
          const late = termEndProblem({ from, until, step: TITLES[instructor ? 'term' : 'week'] });
          if (late && classes.events.length + hours.events.length) throw new Error(late);
          let made = 0;
          try {
            for (const event of classes.events) {
              await api.create('events', event);
              made += 1;
              clearRow(rows.find((r) => r.course.courseId === event.course_id));
            }
            for (const [i, event] of hours.events.entries()) {
              await api.create('events', event);
              made += 1;
              clearRow(office.rows[hours.sources[i]]);
            }
          } finally {
            if (made) store.emit('events');
          }
        },
      }));
  }

  // The courses' exams that are not known yet. Loaded when the step opens (a calendar import may have added some).
  async function stepExams() {
    let known = [];
    try { known = asList(await api.get('assessments')); } catch { /* ask for all of them */ }
    if (!stillOn('exams')) return;
    const asked = examsToAsk(store.courses(), known);
    const rows = asked.map((exam) => {
      const name = `${exam.code} ${exam.label.toLowerCase()}`;
      return { exam, date: input({ type: 'date', 'aria-label': `${name} date` }), time: input({ type: 'time', 'aria-label': `${name} time` }) };
    });
    shell(stepOf('exams'),
      'Dates you already know. Compass counts down to them and plans study sessions beforehand. Leave the rest empty; without a time, an exam counts as the end of that day.',
      rows.length
        ? rows.map((r) => h('div.setup-exam-row', h('span.strong', `${r.exam.code} ${r.exam.label}`), r.date, r.time))
        : h('p.small.muted', store.courses().some((c) => isStudyKind(c.kind))
          ? 'Every course already has its midterm and final.'
          : 'No courses yet. Add exams later on each course page, or go Back and add a course first.'),
      nav({
        onNext: async () => {
          const half = rows.find((r) => r.date.validity.badInput || r.time.validity.badInput);
          if (half) throw new Error(`${half.exam.code} ${half.exam.label.toLowerCase()}: finish the date and time, or clear them`);
          const { exams, errors } = examRowsToPayloads(rows.map((r) => ({ ...r.exam, date: r.date.value, time: r.time.value })), { today: currentDay() });
          if (errors.length) throw new Error(errors.join('. '));
          let made = 0;
          try {
            for (const exam of exams) {
              await api.post('assessments', exam);
              made += 1;
              const row = rows.find((r) => r.exam.courseId === exam.course_id && r.exam.type === exam.type);
              row.date.value = row.time.value = '';       // a retry after a failure must not add it twice
            }
          } finally {
            if (made) store.emit('assessments');
          }
        },
      }));
  }

  function stepModules() {
    const hints = { ...MODULE_HINTS, ...ROLE_HINTS[draft.role] };
    const rows = Object.keys(MODULE_LABELS).map((key) => switchEl(MODULE_LABELS[key], draft.modules[key], (on) => { draft.modules[key] = on; }, { hint: hints[key] }));
    const hidden = Array.isArray(s.hidden_pages) ? s.hidden_pages : presetFor(draft.role).hidden_pages;
    const pages = ['Today', 'Calendar', 'Tasks',
      !hidden.includes('courses') && say().page, !hidden.includes('study') && 'Study', !hidden.includes('review') && 'Review'].filter(Boolean);
    return shell(stepOf('modules'),
      `Compass starts simple: ${pages.slice(0, -1).join(', ')} and ${pages[pages.length - 1]}. Switch on anything else you want. Nothing is lost if you change your mind.`,
      h('div.setup-switches', rows),
      nav({ onNext: () => save(prayerPatch(s, { ...draft.modules })) }));
  }

  function connectionRow(label, view, onPress) {
    return h('div.setup-conn',
      h('div.stack-xs', h('span.strong', label), h('span.small.muted', view.text)),
      h('div.row',
        chip(view.chip, { tone: view.tone, dot: true }),
        view.action ? button(view.actionLabel, () => onPress(view.action === 'on'), { size: 'sm', variant: view.action === 'on' ? 'primary' : 'ghost' }) : null));
  }

  async function switchAlert(path, on) {
    try {
      alertsState = await api.post(`alerts/${path}`, { on });
    } catch (err) {
      toast(err.message || 'That did not work.', { tone: 'error' });
    }
    draw();
  }

  async function loadAlerts() {
    alertsTried = true;
    try { alertsState = await api.get('alerts', undefined, { quiet: true }); } catch { alertsState = null; }
    if (stillOn('connections')) draw();
  }

  function stepConnections() {
    const other = draft.role === 'other';
    const url = input({ type: 'url', value: draft.moodle_url, placeholder: 'https://moodle.your-university.edu', autocomplete: 'off', spellcheck: false });
    const names = A.hostLabels(alertsState);
    const alerts = alertsState
      ? [connectionRow(names.notifications, A.windowsView(alertsState.windows, alertsState.host), (on) => switchAlert('windows', on)),
        connectionRow(names.startup, A.startupView(alertsState.startup, alertsState.host), (on) => switchAlert('startup', on))]
      : [h('p.small.muted', `${names.notifications} and ${names.startup} are in Settings, under Alerts.`)];
    return shell(stepOf('connections'),
      'All optional, and all can wait. Compass asks GitHub once a day whether there is a new version; turn that off in Settings, under General, Updates. It makes no other network calls you have not switched on.',
      [
        other ? null : field('Moodle address', url, { hint: `Lets Compass read ${draft.role === 'student' ? 'deadlines and grades' : 'dates'} from your university Moodle. You connect your account later, in Settings.` }),
        h('div.stack-sm', alerts),
      ],
      nav({
        onNext: async () => {
          if (other) return;
          draft.moodle_url = url.value.trim();
          if (draft.moodle_url !== (s.moodle_url || '')) await save({ moodle_url: draft.moodle_url });
        },
      }));
  }

  function stepDone() {
    finish();
    const name = (draft.profile_name || '').trim();
    const { container, containers, page } = say();
    const first = {
      student: 'Code, title, and when its lectures meet. Everything else follows from that.',
      instructor: 'Code, title, and when its classes meet. Everything else follows from that.',
      other: 'A short name and a title. Its tasks and weekly sessions hang off it.',
    }[draft.role];
    const { added, lead } = doneScreen({ name, count: store.courses().length, containers });
    return shell(stepOf('done'),
      lead,
      h('div.setup-next',
        h('div.setup-next-item',
          icon('book', { size: 20 }),
          h('div.stack-xs', h('span.strong', added ? `See your ${containers}` : `Add your first ${container}`), h('span.small.muted', first)),
          linkButton(added ? `Open ${page}` : `Add a ${container}`, '#/courses', { variant: 'primary' })),
        h('div.setup-next-item',
          icon('today', { size: 20 }),
          h('div.stack-xs', h('span.strong', 'Or start from Today'), h('span.small.muted', 'See your day, and add a task with the New task button', h('span.setup-key', ' or the n key'), '.')),
          linkButton('Open Today', '#/today', { variant: 'secondary' }))),
      h('p.small.muted', 'Run this setup again any time from Settings, under General.'));
  }

  function draw() {
    const key = currentKey();
    const wiz = { draft, step: stepOf, shell, nav, save, stillOn };
    if (key === 'welcome') stepWelcome();
    else if (key === 'week') stepWeek();
    else if (key === 'term') termStep(wiz);
    else if (key === 'courses') stepCourses();
    else if (key === 'teaching' || key === 'projects') containersStep(wiz, key);
    else if (key === 'timetable') stepTimetable();
    else if (key === 'routines') routinesStep(wiz);
    else if (key === 'exams') stepExams();
    else if (key === 'modules') stepModules();
    else if (key === 'connections') { stepConnections(); if (!alertsState && !alertsTried) loadAlerts(); }
    else stepDone();
  }

  draw();
  return undefined;
}
