// Courses: risk dashboard (#/courses) and the course detail page (#/courses/<id>). The page is named after the role
// (Courses, Teaching, Projects) and also lists taught courses, projects and areas, which show only what suits them.
// Detail of a course you take: class times (weekly lecture/lab events until settings.term_end), assessments,
// attendance log, resources from the course folder, an email draft for the instructor and a study prompt for your
// AI assistant. A course you teach has class times, office hours, exam dates with their writing and grading tasks,
// and its open tasks; a project or area has open tasks, the next deadline and weekly sessions.
// Data: GET /api/risk, /api/events, /api/assessments, /api/tasks, /api/attendance, /api/calendar,
// /api/resources/scan?course_id=, POST /api/teaching/assessments/<id>/plan, POST /api/open. Compass only copies
// drafts; it never sends anything.

import { api, asList, refreshCourses, saveSettings } from '../api.js';
import { readProfile, profilePatch } from '../profilekit.js';
import { archivedOnly, store, currentDay, weekStartDay } from '../store.js';
import {
  h, mount, button, iconButton, linkButton, chip, card, pageHeader, emptyState, asyncSection, toast, formDialog,
  confirmDialog, modal, segmented, selectEl, input, field, textarea, details, progressBar, riskChip, riskColor,
  assessmentDueChip, dueChip, icon, local, plural, labelFor, copyBlock, ASSESSMENT_TYPES, STANDINGS,
} from '../ui.js';
import { openTaskDialog, checkButton, taskMeta } from '../taskkit.js';
import { paperTasks, planValues, planBody, planHint, renames, openTasks, nextDeadline, isShared, sharedOfficeHours } from '../teachkit.js';
import * as D from '../dates.js';
import { absenceTone, markFromRecord, toneClass } from '../absences.js';
import { draftEmail, studyPrompt } from '../drafts.js';
import { CURRENT_GRADE_FIELD, EXAM_TYPES, SCORE_FIELDS, beforeTermWarning, showsDueChip, weightNote } from '../examkit.js';
import { words, roleOf, capital, kindsFor, isStudyKind, isWorkKind, courseName, ownTitle } from '../rolekit.js';
import { routeVisible } from '../modulekit.js';
import { classesStart, withTitle, duplicateCodeProblem, datedClasses } from '../setupcourses.js';

const STATUSES = [
  { value: 'upcoming', label: 'Upcoming' },
  { value: 'submitted', label: 'Submitted' },
  { value: 'graded', label: 'Graded' },
  { value: 'missed', label: 'Missed' },
  { value: 'excused', label: 'Excused' },
];
const RECOVERABLE = [
  { value: 'unknown', label: 'Not asked yet' },
  { value: 'pending', label: 'Asked, waiting' },
  { value: 'yes', label: 'Yes, can be made up' },
  { value: 'no', label: 'No' },
];
const STANDING_TONE = { good: 'success', ok: 'info', at_risk: 'warn', critical: 'danger' };
const ATTENDANCE = [
  { value: 'present', label: 'Present' },
  { value: 'late', label: 'Late' },
  { value: 'absent', label: 'Absent' },
  { value: 'excused', label: 'Excused' },
];
const CLASS_KINDS = new Set(['lecture', 'lab']);
/** What the weekly rows of each sort of container can be; the first is the default. */
const SESSION_KINDS = {
  study: [{ value: 'lecture', label: 'Lecture' }, { value: 'lab', label: 'Lab' }],
  teaching: [{ value: 'teaching', label: 'Class' }, { value: 'office_hours', label: 'Office hours' }],
  work: [{ value: 'work', label: 'Work session' }, { value: 'meeting', label: 'Meeting' }],
};
const groupOf = (kind) => (isStudyKind(kind) ? 'study' : isWorkKind(kind) ? 'work' : 'teaching');
/** The weekly rows a container's page shows. A taught course also shows lectures and labs left from before. */
const sessionKinds = (kind) => new Set([...SESSION_KINDS[groupOf(kind)].map((k) => k.value), ...(groupOf(kind) === 'teaching' ? CLASS_KINDS : [])]);
const shortDay = (due) => D.formatDate(due, 'short');
const roleWords = () => words(store.get('settings'));
const nameOfKind = (kind) => (kind === 'area' ? 'Ongoing area' : kind === 'project' ? 'Project' : 'Course you teach');
const REFRESH = ['courses', 'events', 'assessments', 'attendance', 'settings', 'tasks'];

export async function render(root, ctx) {
  if (ctx.params.id) return renderDetail(root, ctx, ctx.params.id);
  return renderDashboard(root, ctx);
}

// ---------------------------------------------------------------------------
// Shared pieces
// ---------------------------------------------------------------------------

const daysLabel = (days) => (days || []).map((d) => D.DOW_SHORT[d]).join(' ');

function classTimesText(events, courseId, kinds = CLASS_KINDS) {
  const mine = (events || []).filter((e) => String(e.course_id) === String(courseId) && kinds.has(e.kind));
  const dated = datedClasses(mine);
  const lines = mine.filter((e) => !dated.includes(e))
    .map((e) => `${daysLabel(e.days_of_week)} ${D.timePart(e.start)}–${D.timePart(e.end)}${e.location ? ` · ${e.location}` : ''}`);
  if (dated.length) lines.push(`${plural(dated.length, 'date')} from your calendar file`);
  return lines.join('  |  ');
}

function recoverChip(m) {
  switch (m.recoverable) {
    case 'yes': return chip('Can be made up', { tone: 'success' });
    case 'pending': return chip('Asked, waiting for a reply', { tone: 'info' });
    case 'no': return chip('Not recoverable');
    default: return chip('Worth asking about recovery', { tone: 'warn' });
  }
}

/** Absences, attendance warnings, standing, missed work and next deadline for one /api/risk item. */
function riskFacts(r) {
  const limit = r.absence_limit;
  const abs = Number(r.absences) || 0;
  const ratio = limit ? abs / limit : limit === 0 && abs ? 1 : 0;
  const tone = absenceTone(abs, limit, r);
  const absTone = toneClass(tone);
  const next = r.next_due;
  return h('div.stack-sm.course-facts',
    limit != null
      ? h('div', { class: ['course-abs', absTone] },
        h('div.row-between', h('span.small.muted', 'Absences'), h('span.small.strong.num', `${abs} of ${limit}`)),
        progressBar(abs, limit || abs, { label: 'Absences used' }),
        ratio >= 1 ? h('p.xs.muted', 'At the limit. Talking to your instructor early is the strongest move.')
          : tone === 'danger' ? h('p.xs.muted', 'Close to the limit. Each class matters from here.')
            : tone === 'warn' ? h('p.xs.muted', 'Halfway to the limit. Worth keeping an eye on.') : null)
      : h('div.row-between',
        h('span.small.muted', 'Absences'),
        h('span.small', `${abs} so far`, h('span.subtle', ' · limit not set'))),
    h('div.row',
      r.dn_warnings > 0 ? chip(plural(r.dn_warnings, 'attendance warning'), { tone: 'warn', icon: 'alert', title: 'Some universities call this DN or FA' }) : chip('No attendance warnings'),
      chip(labelFor(STANDINGS, r.standing || 'unknown'), { tone: STANDING_TONE[r.standing] || 'neutral' }),
      r.current_grade != null ? chip(`Grade ${r.current_grade}`) : null),
    r.standing_note ? h('p.small.muted', r.standing_note) : null,
    (r.missed || []).length ? h('div.stack-xs',
      h('span.small.muted', 'Missed work'),
      h('ul.list', r.missed.map((m) => h('li.list-item',
        h('div.list-item-main',
          h('span.list-item-title', m.title),
          h('div.list-item-meta', recoverChip(m), m.recovery_action ? h('span', m.recovery_action) : null)))))) : null,
    next ? h('div.course-next',
      h('span.small.muted', 'Next deadline'),
      h('div.row', assessmentDueChip({ ...next, status: 'upcoming' }), h('span.small.strong', next.title), next.weight != null ? h('span.small.muted', `${next.weight}%`) : null))
      : h('p.small.muted', 'No deadline entered yet.'));
}

/** Only the fields that suit the kind picked in the form are shown. A project or area calls its code "Short name". */
function courseFields({ editing = false, kind } = {}) {
  const nonNeg = (v) => (v === null || v === undefined || v < 0 ? 'Use zero or a positive number.' : null);
  const study = (v) => isStudyKind(v.kind);
  const work = (v) => isWorkKind(v.kind);
  const noun = capital(roleWords().container);
  return [
    { name: 'code', label: 'Code', type: 'text', required: true, autofocus: !isWorkKind(kind), placeholder: 'e.g. CS 101', show: (v) => !work(v) },
    { name: 'short_name', label: 'Short name', type: 'text', required: true, autofocus: isWorkKind(kind), placeholder: 'e.g. Website', show: work },
    { name: 'title', label: 'Title', type: 'text', placeholder: 'Optional' },
    { name: 'kind', label: 'Type', type: 'select', options: kindsFor(store.get('settings'), editing ? kind : null) },
    { name: 'instructor', label: 'Instructor', type: 'text', show: study },
    { name: 'crn', label: 'CRN or class number', type: 'text', show: (v) => !work(v) },
    { name: 'credits', label: 'Credits', type: 'number', min: 0, max: 120, step: 'any', show: study },
    { name: 'color', label: 'Colour dot', type: 'color' },
    { name: 'folder_path', label: `${noun} folder`, type: 'text', full: true, placeholder: isStudyKind(kind) ? 'D:\\Courses\\CS 101' : 'D:\\Projects\\Website', hint: `Where ${isStudyKind(kind) ? 'your slides and study guides' : 'its files'} live. Compass lists the files and opens them for you.` },
    { name: 'standing_heading', type: 'heading', label: 'Where you stand', hint: 'Fill in what you know. Not sure yet is a fine answer.', show: study },
    { name: 'standing', label: 'Standing', type: 'select', options: STANDINGS, show: study },
    { ...CURRENT_GRADE_FIELD, show: study },
    { name: 'absences_baseline', label: 'Absences before tracking here', type: 'number', min: 0, hint: 'Compass adds the absences you mark from now on.', show: study },
    { name: 'absence_limit', label: 'Absence limit (classes you can miss)', type: 'number', min: 0, hint: 'A number of classes: where an attendance warning starts, from the syllabus. Some universities call this DN or FA.', show: study },
    { name: 'dn_warnings', label: 'Attendance warnings received', type: 'number', min: 0, parse: (v) => (v === null ? 0 : v), validate: nonNeg, show: study },
    { name: 'standing_note', label: 'Note', type: 'textarea', rows: 2, show: study },
    editing ? { name: 'archived', label: `Archive this ${roleWords().container} (hide it from the lists)`, type: 'checkbox', full: true } : null,
  ].filter(Boolean);
}

async function deleteCourse(course) {
  const { container } = roleWords();
  const ok = await confirmDialog({
    title: `Delete ${course.code}?`,
    message: `Its class times, ${isStudyKind(course.kind) ? 'exams and deadlines' : 'dates'} and folder links go with it. Your tasks and focus time stay, without a ${container}. To keep the history, archive it instead.`,
    confirmLabel: `Delete ${container}`, danger: true,
  });
  if (!ok) return;
  await api.remove('courses', course.id);      // asks once more when attendance was marked
  location.hash = '#/courses';
  await refreshCourses();
  for (const topic of ['events', 'assessments', 'tasks']) store.emit(topic);
  toast('Deleted.');
}

async function editCourseDialog(course) {
  const editing = !!course;
  const { container } = roleWords();
  const kind = editing ? course.kind || 'lecture' : kindsFor(store.get('settings'))[0].value;
  const saved = await formDialog({
    title: editing ? `Edit ${course.code}` : `Add a ${container}`,
    fields: courseFields({ editing, kind }),
    values: editing ? { ...course, short_name: course.code, archived: !!course.archived } : { kind, color: '#7c8aa5', standing: 'unknown', dn_warnings: 0 },
    submitLabel: editing ? 'Save' : `Add ${container}`,
    extraActions: editing ? (ctrl) => [
      button('Delete', async () => {
        ctrl.close(null);
        await deleteCourse(course);
      }, { variant: 'ghost', icon: 'trash' }),
    ] : null,
    size: 'lg',
    onSubmit: (v) => {
      const { short_name: shortName, ...body } = { ...v, archived: v.archived ? 1 : 0 };
      if (isWorkKind(v.kind)) body.code = shortName;
      if (!editing) delete body.archived;
      const full = withTitle(body);
      const problem = duplicateCodeProblem(full, store.courses(), course);
      if (problem) throw new Error(problem);
      return editing ? api.update('courses', course.id, full) : api.create('courses', full);
    },
  });
  if (saved) {
    await refreshCourses();
    toast(editing ? 'Saved.' : `${capital(container)} added.`, { tone: 'success' });
  }
  return saved;
}

// ---------------------------------------------------------------------------
// Dashboard
// ---------------------------------------------------------------------------

async function renderDashboard(root, ctx) {
  const board = asyncSection(async () => {
    const others = store.courses().some((c) => !c.archived && !isStudyKind(c.kind));
    const [risk, events, assessments, tasks] = await Promise.all([
      api.get('risk'),
      api.list('events').then((all) => all.filter((e) => e.recurrence === 'weekly' || e.source_uid)).catch(() => null),
      others ? api.list('assessments').catch(() => []) : [],
      others ? api.list('tasks').catch(() => []) : [],
    ]);
    return { risk: asList(risk), events, assessments, tasks };
  }, (d) => dashboardBody(d), { loadingLabel: `Loading ${roleWords().containers}`, lines: 5 });
  for (const t of REFRESH) store.on(t, () => board.reload({ quiet: true }), { signal: ctx.signal });

  mount(root,
    pageHeader({
      title: roleWords().page,
      subtitle: {
        student: 'Where each course stands, in one calm view. Risk is a signal to act early, not a verdict.',
        instructor: 'What you teach and what you run, in one view.',
        other: 'Your projects and ongoing areas, in one view.',
      }[roleOf(store.get('settings'))],
      actions: [button(roleWords().addContainer, () => editCourseDialog(null), { icon: 'plus', size: 'sm' })],
    }),
    board);
}

function dashboardBody({ risk, events, assessments, tasks }) {
  const others = store.courses().filter((c) => !c.archived && !isStudyKind(c.kind));
  const { container, containers, addContainer } = roleWords();
  const instructor = roleOf(store.get('settings')) === 'instructor';
  const office = instructor ? sharedOfficeHours(events, currentDay()) : [];
  const officeCard = office.length ? officeHoursCard(office) : null;
  // Archived ones are off every list, so this is the way back to them (Edit, then untick Archive).
  const archived = archivedOnly(store.courses({ includeArchived: true }));
  const archivedList = archived.length ? details({
    summary: `Archived ${containers} (${archived.length})`,
    body: h('ul.list', archived.map((c) => h('li.list-item',
      h('div.list-item-main',
        h('a.list-item-title', { href: `#/courses/${c.id}` }, c.code),
        ownTitle(c) ? h('div.list-item-meta', h('span', c.title)) : null)))),
  }) : null;
  if (!risk.length && !others.length) {
    const message = {
      student: 'Add this term\'s courses, then enter class times and deadlines.',
      instructor: 'Add the courses you teach, then their class times.',
      other: 'Add the things you are working on. Tasks and weekly sessions hang off them.',
    }[roleOf(store.get('settings'))];
    const none = emptyState({
      icon: 'book', title: `No ${containers} yet`, message,
      action: h('div.row', button(container === 'course' ? 'Add a course' : addContainer, () => editCourseDialog(null), { variant: 'primary', icon: 'plus' }),
        roleOf(store.get('settings')) !== 'other' ? linkButton('Import a timetable (.ics)', '#/settings?section=data', { variant: 'ghost', icon: 'upload' }) : null),
    });
    return officeCard || archivedList ? h('div.stack-lg', officeCard, none, archivedList) : none;
  }
  const unknown = risk.filter((r) => r.level === 'unknown').length;
  const attention = risk.filter((r) => r.level === 'critical' || r.level === 'high').length;
  const study = risk.length ? [
    unknown ? h('div.callout.callout-accent', icon('info'),
      h('div.stack-xs',
        h('p', `${plural(unknown, 'course')} still ${unknown === 1 ? 'needs' : 'need'} an audit.`),
        h('p.muted', 'Triage walks through grade, absences and deadlines one course at a time.'),
        routeVisible('triage', store.get('settings')) ? h('div', linkButton('Open triage', '#/triage', { size: 'sm', variant: 'secondary' })) : null)) : null,
    attention
      ? h('p.muted', `${plural(attention, 'course')} ${attention === 1 ? 'is' : 'are'} worth a closer look first. The most urgent are at the top.`)
      : (unknown < risk.length ? h('p.muted', 'Nothing is critical right now. Keep the small habits going.') : null),
    h('div.course-grid', risk.map((r) => courseCard(r, events))),
  ] : [];
  const shared = !instructor && events && others.some((c) => groupOf(c.kind) === 'teaching') ? classTimesText(events, null, new Set(['office_hours'])) : '';
  return h('div.stack-lg', study,
    shared ? h('p.small.muted.card-line', `Office hours for all your courses: ${shared}`) : null,
    officeCard,
    others.length ? h('div.course-grid', others.map((c) => otherCard(c, { events, assessments, tasks }))) : null,
    archivedList);
}

/** What is coming for a taught course (its next exam date) or a project (its next deadline). */
function nextLine(c, { assessments, tasks }) {
  const mine = (rows) => rows.filter((r) => String(r.course_id) === String(c.id));
  if (groupOf(c.kind) === 'teaching') {
    const today = currentDay();
    const next = mine(assessments).filter((a) => a.status === 'upcoming' && !a.postponed && a.due >= today)
      .sort((a, b) => D.compareISO(a.due, b.due))[0];
    return next ? `Next: ${next.title}, ${shortDay(next.due)}` : 'No exam date ahead';
  }
  const open = openTasks(mine(tasks));
  const next = nextDeadline(mine(tasks), D.now());
  return [plural(open.length, 'open task'), next ? `next: ${next.title}, ${shortDay(next.due)}` : 'no deadline ahead'].join(' · ');
}

/** A taught course, project or area: no absences or risk. */
function otherCard(c, data) {
  const times = (kinds) => (data.events ? classTimesText(data.events, c.id, kinds) : '');
  const teaching = groupOf(c.kind) === 'teaching';
  const classes = times(teaching ? new Set(['teaching', ...CLASS_KINDS]) : sessionKinds(c.kind));
  const office = teaching ? times(new Set(['office_hours'])) : '';
  return h('article', { class: 'course-card', style: { '--c': c.color || 'var(--text-3)' } },
    h('header.course-card-head',
      h('div.stack-xs.grow',
        h('a.course-card-title', { href: `#/courses/${c.id}` },
          h('span.course-dot', { style: { background: c.color || 'var(--text-3)' }, 'aria-hidden': 'true' }), c.code),
        ownTitle(c) ? h('p.small.muted', c.title) : null),
      chip(nameOfKind(c.kind))),
    h('p.small.card-line', nextLine(c, data)),
    office ? h('p.small.muted.card-line', `Office hours ${office}`) : null,
    h('footer.course-card-foot',
      h('span.small.muted.truncate', classes || (teaching ? 'No class times yet' : 'No weekly times yet')),
      linkButton('Open', `#/courses/${c.id}`, { size: 'sm', variant: 'secondary', iconRight: 'arrow-right' })));
}

function courseCard(r, events) {
  const times = events ? classTimesText(events, r.course_id) : null;
  return h('article', { class: 'course-card', style: { '--c': riskColor(r.level) } },
    h('header.course-card-head',
      h('div.stack-xs.grow',
        h('a.course-card-title', { href: `#/courses/${r.course_id}` },
          h('span.course-dot', { style: { background: r.color || 'var(--text-3)' }, 'aria-hidden': 'true' }), r.code),
        ownTitle(r) ? h('p.small.muted', r.title) : null),
      riskChip(r.level, { reasons: r.reasons })),
    (r.reasons || []).length ? h('ul.course-reasons', r.reasons.slice(0, 3).map((x) => h('li', x))) : null,
    riskFacts(r),
    h('footer.course-card-foot',
      times !== null ? h('span.small.muted.truncate', times || 'No class times yet') : h('span'),
      linkButton('Open', `#/courses/${r.course_id}`, { size: 'sm', variant: 'secondary', iconRight: 'arrow-right' })));
}

/** Office hours tied to no course (first-run setup adds them that way): editable here when no course page lists them. */
function officeHoursCard(rows) {
  const anyCourse = { id: null, kind: 'teaching' };
  return card({
    title: 'Office hours for all your courses',
    body: h('ul.list', rows.map((e) => h('li.list-item',
      h('div.list-item-main',
        h('span.list-item-title', `${daysLabel(e.days_of_week)} · ${D.timePart(e.start)}–${D.timePart(e.end)}`),
        e.location ? h('div.list-item-meta', chip(e.location, { icon: 'pin' })) : null),
      h('div.list-item-actions',
        iconButton('edit', `Edit ${e.title}`, () => classTimeDialog(anyCourse, e), { size: 'sm' }),
        iconButton('trash', `Delete ${e.title}`, () => deleteClassTime(anyCourse, e), { size: 'sm' }))))),
  });
}

async function classTimeDialog(course, event, newKind) {
  const termEnd = store.setting('term_end', '') || '';
  const editing = !!event;
  const values = editing ? {
    kind: event.kind, days: event.days_of_week || [], start_time: D.timePart(event.start), end_time: D.timePart(event.end),
    location: event.location || '', from: D.datePart(event.start), until: event.repeat_until || termEnd, required: !!event.required,
  } : {
    kind: newKind || (course.kind === 'lab' ? 'lab' : SESSION_KINDS[groupOf(course.kind)][0].value), days: [], start_time: '10:00', end_time: '11:15', location: '',
    from: classesStart(D.weekStart(currentDay(), weekStartDay()), store.setting('term_start', '') || ''), until: termEnd, required: true,
  };
  const saved = await formDialog({
    title: `${editing ? 'Edit' : 'Add'} ${isWorkKind(course.kind) ? 'weekly session' : values.kind === 'office_hours' ? 'office hours' : 'class time'}`,
    description: `${editing && isShared(event) ? 'All your courses' : course.code}. One row per meeting pattern; add another row if the time differs on some days.`,
    fields: [
      { name: 'kind', label: 'Type', type: 'select', options: SESSION_KINDS[groupOf(course.kind)].filter((k) => !(editing && isShared(event)) || k.value === 'office_hours') },
      { name: 'location', label: 'Room', type: 'text', placeholder: 'e.g. Room 12' },
      { name: 'days', label: 'Days', type: 'days', required: true },
      { name: 'start_time', label: 'Starts', type: 'time', required: true },
      { name: 'end_time', label: 'Ends', type: 'time', required: true },
      { name: 'from', label: isStudyKind(course.kind) ? 'First class on' : 'Starts on', type: 'date', required: true, hint: isStudyKind(course.kind) ? 'Classes before this date are not tracked. Use the absence count on the course for earlier ones.' : null },
      { name: 'until', label: 'Repeats until', type: 'date', hint: termEnd ? `Defaults to the end of term (${D.formatDate(termEnd, 'dmy')}).` : isWorkKind(course.kind) ? 'Leave empty to keep repeating.' : 'Set the end of term in Settings.' },
      isStudyKind(course.kind) ? { name: 'required', label: 'Attendance counts toward the absence limit', type: 'checkbox', full: true } : null,
    ].filter(Boolean),
    values,
    submitLabel: editing ? 'Save' : 'Add',
    size: 'lg',
    onSubmit: async (v) => {
      if (!v.days.length) throw new Error('Pick at least one day.');
      if (v.end_time <= v.start_time) throw new Error('The end time must be after the start time.');
      if (v.until && v.until < v.from) throw new Error('"Repeats until" is before the first class.');
      const named = (kind) => `${course.code} ${labelFor(SESSION_KINDS[groupOf(course.kind)], kind)}`;
      // A title typed by the user stays; the automatic one of a taught course follows a change of type.
      const keepTitle = editing && (isStudyKind(course.kind) || event.title !== named(event.kind));
      const body = {
        title: keepTitle ? event.title : named(v.kind),
        kind: v.kind,
        category: 'academic',
        course_id: editing && isShared(event) ? null : course.id,
        start: `${v.from}T${v.start_time}`,
        end: `${v.from}T${v.end_time}`,
        all_day: 0,
        recurrence: 'weekly',
        days_of_week: v.days,
        repeat_until: v.until || null,
        location: v.location || '',
        notes: editing ? (event.notes || '') : '',
        confirmed: 1,
        required: isStudyKind(course.kind) && v.required ? 1 : 0,
      };
      return editing ? api.update('events', event.id, body) : api.create('events', body);
    },
  });
  if (saved) {
    store.emit('events');
    toast(editing ? 'Saved.' : 'Added. It now shows on Today and the calendar.', { tone: 'success' });
  }
}

async function deleteClassTime(course, e) {
  const ok = await confirmDialog({
    title: isWorkKind(course.kind) ? 'Delete this weekly session?' : e.kind === 'office_hours' ? 'Delete these office hours?' : 'Delete this class time?',
    message: isShared(e) ? 'Every week of them goes, for all your courses.'
      : isStudyKind(course.kind) ? 'Every week of it goes, along with the attendance you marked for it.' : 'Every week of it goes.',
    confirmLabel: 'Delete', danger: true,
  });
  if (!ok) return;
  await api.remove('events', e.id);
  store.emit('events');
  toast('Deleted.');
}

// ---------------------------------------------------------------------------
// Detail
// ---------------------------------------------------------------------------

async function renderDetail(root, ctx, id) {
  let course = store.courseById(id);
  if (!course) {
    try { course = await api.one('courses', id, { signal: ctx.signal, quiet: true }); } catch { course = null; }
  }
  if (ctx.signal.aborted) return undefined;
  if (!course) {
    mount(root,
      pageHeader({ title: `${capital(roleWords().container)} not found`, subtitle: 'It may have been removed.' }),
      card({ body: emptyState({ icon: 'book', title: `No ${roleWords().container} with that link`, action: linkButton(`All ${roleWords().containers}`, '#/courses', { variant: 'primary', size: 'sm' }) }) }));
    return undefined;
  }

  let drawCtl = null;
  let logOpen = false;
  function drawAll() {
    course = store.courseById(id) || course;
    if (drawCtl) drawCtl.abort();
    drawCtl = new AbortController();
    const signal = drawCtl.signal;
    const own = (topics, section) => { for (const t of topics) store.on(t, () => section.reload({ quiet: true }), { signal }); return section; };

    // Attendance, risk, study help and grades belong to courses you take; a taught course also keeps its dates.
    const group = groupOf(course.kind);
    const times = own(['events', 'settings'], classTimesSection());
    const files = own(['courses'], resourcesSection());
    const dates = group === 'study' ? own(['assessments'], assessmentsSection())
      : group === 'teaching' ? own(['assessments', 'tasks'], teachingDatesSection()) : null;
    const tasks = group === 'study' ? null : own(['tasks'], tasksSection());
    const risk = group === 'study' ? own(['courses', 'assessments', 'attendance', 'events'], riskSection()) : null;
    const attend = group === 'study' ? own(['attendance', 'events'], attendanceSection()) : null;
    const timesTitle = { study: 'Class times', teaching: 'Class times and office hours', work: 'Weekly sessions' }[group];
    const timesText = {
      study: 'Your weekly classes. They repeat until the end of term.',
      teaching: 'Classes and office hours. They repeat until the end of term.',
      work: 'Time set aside for it each week.',
    }[group];
    const addTime = (label, kind) => button(label, () => classTimeDialog(course, null, kind), { size: 'sm', icon: 'plus' });
    const timesCard = card({
      title: timesTitle,
      subtitle: timesText,
      actions: group === 'teaching' ? [addTime('Add class time', 'teaching'), addTime('Add office hours', 'office_hours')]
        : [addTime(group === 'work' ? 'Add weekly session' : 'Add class time')],
      body: times,
    });
    const tasksCard = tasks ? card({
      title: 'Open tasks',
      actions: [
        button('Add task', () => openTaskDialog(null, { defaults: { category: 'academic', course_id: course.id, kind: 'other' } }), { size: 'sm', icon: 'plus' }),
        linkButton('All tasks', `#/tasks?course=${course.id}`, { size: 'sm', variant: 'ghost', iconRight: 'arrow-right' }),
      ],
      body: tasks,
    }) : null;

    mount(root,
      pageHeader({
        eyebrow: group === 'study' ? 'Course' : nameOfKind(course.kind),
        title: courseName(course),
        subtitle: [course.instructor, course.crn ? `CRN ${course.crn}` : null, course.credits != null ? `${plural(course.credits, 'credit')}` : null].filter(Boolean).join(' · ') || null,
        actions: [
          linkButton(`All ${roleWords().containers}`, '#/courses', { size: 'sm', variant: 'ghost', icon: 'chevron-left' }),
          button(`Edit ${roleWords().container}`, () => editCourseDialog(course), { size: 'sm', icon: 'edit' }),
        ],
      }),
      h('div.layout-split',
        h('div.stack-lg',
          group === 'work' ? tasksCard : null,
          timesCard,
          group === 'study' ? card({ title: 'Assessments', subtitle: 'Quizzes, assignments, exams and what they are worth.', actions: [button('Add assessment', () => assessmentDialog(null), { size: 'sm', icon: 'plus' })], body: dates }) : null,
          group === 'teaching' ? card({ title: 'Exam and submission dates', subtitle: 'When your students sit or hand in work.', actions: [button('Add date', () => taughtDateDialog(null), { size: 'sm', icon: 'plus' })], body: dates }) : null,
          attend ? card({ title: 'Attendance', subtitle: 'Mark classes as they happen. Absent is data, not a verdict.', body: attend }) : null),
        h('div.stack-lg',
          risk ? card({ title: 'Where it stands', body: risk }) : null,
          group === 'study' ? card({ title: 'Write and study', body: helpersBody() }) : null,
          group === 'teaching' ? tasksCard : null,
          card({ title: 'Resources', subtitle: course.folder_path || 'No folder linked yet', actions: course.folder_path ? [button('Open folder', () => openPath(course.folder_path), { size: 'sm', variant: 'ghost', icon: 'external' })] : null, body: files }))));
  }

  store.on('courses', () => { if (store.courseById(id)) drawAll(); }, { signal: ctx.signal });
  drawAll();
  return () => { if (drawCtl) drawCtl.abort(); };

  // ------------------------------------------------------------ risk
  function riskSection() {
    return asyncSection(() => api.get('risk').then(asList), (rows) => {
      const r = rows.find((x) => String(x.course_id) === String(course.id));
      if (!r) return emptyState({ icon: 'info', compact: true, title: 'Not in the risk list', message: 'Archived courses are left out.' });
      return h('div.stack',
        h('div.row-between', riskChip(r.level), r.level === 'unknown' && routeVisible('triage', store.get('settings')) ? linkButton('Audit in triage', '#/triage', { size: 'sm', variant: 'quiet' }) : null),
        (r.reasons || []).length ? h('ul.course-reasons', r.reasons.map((x) => h('li', x))) : null,
        riskFacts(r));
    }, { lines: 3 });
  }

  // ------------------------------------------------------------ class times
  function classTimesSection() {
    return asyncSection(async () => {
      // A taught course also lists the office hours tied to no course (first-run setup adds them that way).
      const teaching = groupOf(course.kind) === 'teaching';
      const all = await api.list('events', teaching ? {} : { course_id: course.id });
      const mine = sessionKinds(course.kind);
      return all.filter((e) => (e.recurrence === 'weekly' || e.source_uid)
        && mine.has(e.kind) && (String(e.course_id) === String(course.id) || isShared(e)));
    }, (found) => {
      const dated = datedClasses(found);
      const rows = found.filter((e) => !dated.includes(e));
      const fromFile = dated.length
        ? h('p.small.muted', `${plural(dated.length, 'class date')} from your calendar file. `, h('a', { href: '#/calendar' }, 'See them in Calendar'))
        : null;
      if (!rows.length) {
        if (fromFile) return fromFile;
        return emptyState({
          icon: 'calendar', compact: true, title: isWorkKind(course.kind) ? 'No weekly sessions yet' : 'No class times yet',
          message: 'Pick the days, the time and the room once. Today and the calendar fill in from there.',
          action: button(isWorkKind(course.kind) ? 'Add weekly session' : 'Add class time', () => classTimeDialog(course, null), { variant: 'primary', size: 'sm', icon: 'plus' }),
        });
      }
      const termEnd = store.setting('term_end', null);
      return h('div.stack-sm', fromFile, h('ul.list', rows.map((e) => h('li.list-item',
        h('div.list-item-main',
          h('span.list-item-title', `${daysLabel(e.days_of_week)} · ${D.timePart(e.start)}–${D.timePart(e.end)}`),
          h('div.list-item-meta',
            chip(labelFor(SESSION_KINDS[groupOf(course.kind)], e.kind)),
            isShared(e) ? chip('All courses') : null,
            e.location ? chip(e.location, { icon: 'pin' }) : chip('No room yet'),
            e.repeat_until || termEnd ? h('span', `until ${D.formatDate(e.repeat_until || termEnd, 'dm')}`) : null,
            isStudyKind(course.kind) ? chip(e.required ? 'Attendance counts' : 'Attendance optional') : null,
            !e.confirmed ? chip('Tentative') : null)),
        h('div.list-item-actions',
          iconButton('edit', `Edit ${e.title}`, () => classTimeDialog(course, e), { size: 'sm' }),
          iconButton('trash', `Delete ${e.title}`, () => deleteClassTime(course, e), { size: 'sm' }))))));
    }, { lines: 2 });
  }

  // ------------------------------------------------------------ assessments
  function assessmentsSection() {
    return asyncSection(() => api.list('assessments', { course_id: course.id, order: 'due' }), (rows) => {
      if (!rows.length) {
        return emptyState({
          icon: 'clipboard', compact: true, title: 'No assessments yet',
          message: 'Add the next deadline you know about. Importing a calendar file (.ics) in Settings adds them in bulk.',
          action: button('Add assessment', () => assessmentDialog(null), { variant: 'primary', size: 'sm', icon: 'plus' }),
        });
      }
      const open = rows.filter((a) => a.status === 'upcoming').sort((a, b) => D.compareISO(a.due, b.due));
      const rest = rows.filter((a) => a.status !== 'upcoming').sort((a, b) => D.compareISO(b.due, a.due));
      const weights = weightNote(rows);
      return h('div.stack-sm',
        h('div.table-wrap', h('table.table.course-table',
          h('thead', h('tr', ['Assessment', 'Due', 'Weight', 'Status', ''].map((t, i) => h('th', { scope: 'col' }, i === 4 ? h('span.visually-hidden', 'Actions') : t)))),
          h('tbody', [...open, ...rest].map(assessmentRow)))),
        weights ? h('p.xs.subtle', weights) : null);
    }, { lines: 3 });
  }

  function assessmentRow(a) {
    const sel = selectEl(STATUSES, a.status, { 'aria-label': `Status of ${a.title}`, class: 'input-sm' });
    sel.style.width = 'auto';
    sel.addEventListener('change', async () => {
      const prev = a.status;
      try {
        await api.update('assessments', a.id, { status: sel.value });
        a.status = sel.value;
        store.emit('assessments');
        toast(sel.value === 'missed' ? 'Marked as missed. Asking about recovery early helps most.' : 'Saved.', { tone: sel.value === 'missed' ? 'info' : 'success' });
      } catch (err) {
        sel.value = prev;
        toast(err.message, { tone: 'error' });
      }
    });
    return h('tr',
      h('td',
        h('div.strong', a.title),
        a.postponed || a.confirmed === 0 ? h('div.row-tight.xs', a.postponed ? chip('Postponed, date to come', { tone: 'warn' }) : chip('Not confirmed', { tone: 'warn' }), a.source_note ? h('span.muted', `\u201c${a.source_note}\u201d`) : null) : null,
        h('div.row-tight.xs.muted', labelFor(ASSESSMENT_TYPES, a.type),
          a.status === 'missed' ? [' · ', recoverChip(a)] : null,
          a.score != null ? ` · ${a.score}${a.max_score != null ? `/${a.max_score}` : ''}` : null)),
      h('td.nowrap', h('div.num', D.formatDate(a.due, 'short')), a.status === 'upcoming' && showsDueChip(course, a, D.now()) ? h('div', assessmentDueChip(a)) : null),
      h('td.num', a.weight != null ? `${a.weight}%` : '–'),
      h('td', sel),
      h('td', h('div.row-tight.nowrap',
        iconButton('edit', `Edit ${a.title}`, () => assessmentDialog(a), { size: 'sm' }),
        iconButton('trash', `Delete ${a.title}`, async () => {
          const ok = await confirmDialog({ title: 'Delete this assessment?', message: `"${a.title}" will be removed.`, confirmLabel: 'Delete', danger: true });
          if (!ok) return;
          await api.remove('assessments', a.id);
          store.emit('assessments');
          toast('Deleted.');
        }, { size: 'sm' }))));
  }

  async function assessmentDialog(a) {
    const editing = !!a;
    const saved = await formDialog({
      title: editing ? 'Edit assessment' : 'Add assessment',
      description: course.code,
      fields: [
        { name: 'title', label: 'Title', type: 'text', required: true, full: true, autofocus: true, placeholder: 'e.g. Midterm 1' },
        { name: 'type', label: 'Type', type: 'select', options: ASSESSMENT_TYPES },
        { name: 'status', label: 'Status', type: 'select', options: STATUSES },
        { name: 'due', label: 'Due', type: 'datetime', required: true },
        { name: 'duration_min', label: 'Exam length (minutes)', type: 'number', min: 1, max: 1440, show: (v) => EXAM_TYPES.includes(v.type), hint: 'Due is the start time. Empty means 2 hours.' },
        { name: 'weight', label: 'Weight (% of course)', type: 'number', min: 0, max: 100, step: 0.5 },
        ...SCORE_FIELDS,
        { name: 'recoverable', label: 'Can it be made up?', type: 'select', options: RECOVERABLE, show: (v) => v.status === 'missed' },
        { name: 'recovery_action', label: 'What was agreed or the next step', type: 'text', full: true, show: (v) => v.status === 'missed' },
        { name: 'notes', label: 'Notes', type: 'textarea', rows: 2 },
      ],
      values: editing ? a : { type: 'quiz', status: 'upcoming', recoverable: 'unknown' },
      submitLabel: editing ? 'Save' : 'Add',
      size: 'lg',
      onSubmit: (v) => {
        const body = {
          title: v.title.trim(), type: v.type, status: v.status, due: v.due, weight: v.weight, duration_min: v.duration_min,
          score: v.status === 'graded' ? v.score : null, max_score: v.status === 'graded' ? v.max_score : null,
          recoverable: v.status === 'missed' ? v.recoverable : (editing ? a.recoverable : 'unknown'),
          recovery_action: v.status === 'missed' ? v.recovery_action : (editing ? a.recovery_action || '' : ''),
          notes: v.notes || '',
        };
        return editing ? api.update('assessments', a.id, body) : api.create('assessments', { ...body, course_id: course.id });
      },
    });
    if (saved) {
      store.emit('assessments');
      const early = beforeTermWarning(saved, store.setting('term_start', ''));
      toast(early || (editing ? 'Saved.' : 'Added.'), { tone: early ? 'info' : 'success' });
    }
  }

  // ------------------------------------------------------------ taught courses: exam dates
  function teachingDatesSection() {
    return asyncSection(() => Promise.all([
      api.list('assessments', { course_id: course.id, order: 'due' }),
      api.list('tasks', { course_id: course.id }),
    ]), ([rows, tasks]) => {
      if (!rows.length) {
        return emptyState({
          icon: 'clipboard', compact: true, title: 'No exam dates yet', message: 'Add the next exam or submission date you know about.',
          action: button('Add date', () => taughtDateDialog(null), { variant: 'primary', size: 'sm', icon: 'plus' }),
        });
      }
      const today = currentDay();
      const ahead = rows.filter((a) => a.due >= today).sort((a, b) => D.compareISO(a.due, b.due));
      const past = rows.filter((a) => a.due < today).sort((a, b) => D.compareISO(b.due, a.due));
      return h('ul.list', [...ahead, ...past].map((a) => taughtDateRow(a, tasks)));
    }, { lines: 3 });
  }

  function taughtDateRow(a, tasks) {
    const found = paperTasks(tasks, a);
    const line = (job, label) => {
      const { open, done } = found[job];
      if (open) return h('span', open.due ? `${label} by ${shortDay(open.due)}` : `${label}: no date`);
      return done ? h('span', `${label}: done`) : null;
    };
    const planned = [line('write', 'Write'), line('grade', 'Grade')].filter(Boolean);
    return h('li.list-item',
      h('div.list-item-main',
        h('span.list-item-title', a.title),
        h('div.list-item-meta',
          h('span', labelFor(ASSESSMENT_TYPES, a.type)),
          h('span.num', D.formatDateTime(a.due)),
          showsDueChip(course, a, D.now()) ? assessmentDueChip(a) : null,
          a.postponed ? chip('Postponed, date to come', { tone: 'warn' }) : a.confirmed === 0 ? chip('Not confirmed', { tone: 'warn' }) : null),
        planned.length ? h('div.list-item-meta', planned) : null,
        h('div.date-plan', button('Plan writing and grading', () => planDialog(a, tasks), { size: 'sm', icon: 'clipboard', title: `Plan writing and grading for ${a.title}` }))),
      h('div.list-item-actions',
        iconButton('edit', `Edit ${a.title}`, () => taughtDateDialog(a, tasks), { size: 'sm' }),
        iconButton('trash', `Delete ${a.title}`, async () => {
          const ok = await confirmDialog({ title: 'Delete this date?', message: `"${a.title}" will be removed. Its writing and grading tasks stay.`, confirmLabel: 'Delete', danger: true });
          if (!ok) return;
          await api.remove('assessments', a.id);
          store.emit('assessments');
          toast('Deleted.');
        }, { size: 'sm' })));
  }

  async function planDialog(a, tasks) {
    const hint = (job) => planHint(job, a, tasks, currentDay());
    const saved = await formDialog({
      title: 'Plan writing and grading',
      description: `${course.code} · ${a.title}, ${a.postponed ? 'postponed' : shortDay(a.due)}. If the date moves later on, these two tasks do not: enter new dates here to move them.`,
      fields: [
        { name: 'write_by', label: 'Write it by', type: 'date', hint: hint('write') },
        { name: 'write_min', label: 'Writing time (minutes)', type: 'number', min: 1, max: 1440 },
        { name: 'grade_by', label: 'Grade it by', type: 'date', hint: hint('grade') },
        { name: 'grade_min', label: 'Grading time (minutes)', type: 'number', min: 1, max: 1440 },
      ],
      values: planValues(a, tasks, currentDay()),
      submitLabel: 'Save plan',
      onSubmit: (v) => api.post(`teaching/assessments/${a.id}/plan`, planBody(v, a, tasks)),
    });
    if (saved) {
      store.emit('tasks');
      toast('Planned. The tasks show on Today and the calendar.', { tone: 'success' });
    }
  }

  /** A date your students sit or hand in work: no grade, weight or status of your own. */
  async function taughtDateDialog(a, tasks = []) {
    const editing = !!a;
    let renamed = [];
    const saved = await formDialog({
      title: editing ? 'Edit date' : 'Add exam or submission date',
      description: course.code,
      fields: [
        { name: 'title', label: 'Title', type: 'text', required: true, full: true, autofocus: true, placeholder: 'e.g. Midterm 1' },
        { name: 'type', label: 'Type', type: 'select', options: ASSESSMENT_TYPES },
        { name: 'due', label: 'Date and time', type: 'datetime', required: true },
        { name: 'duration_min', label: 'Exam length (minutes)', type: 'number', min: 1, max: 1440, show: (v) => EXAM_TYPES.includes(v.type), hint: 'Empty means 2 hours.' },
        { name: 'notes', label: 'Notes', type: 'textarea', rows: 2 },
      ],
      values: editing ? a : { type: 'exam' },
      submitLabel: editing ? 'Save' : 'Add',
      size: 'lg',
      onSubmit: async (v) => {
        const body = { title: v.title.trim(), type: v.type, due: v.due, duration_min: v.duration_min, notes: v.notes || '' };
        if (!editing) return api.create('assessments', { ...body, course_id: course.id });
        const saved = await api.update('assessments', a.id, body);
        renamed = renames(tasks, a, body.title);
        for (const t of renamed) await api.update('tasks', t.id, { title: t.title });
        return saved;
      },
    });
    if (saved) {
      store.emit('assessments');
      if (renamed.length) store.emit('tasks');
      toast(editing ? 'Saved.' : 'Added.', { tone: 'success' });
    }
  }

  // ------------------------------------------------------------ open tasks (taught courses, projects, areas)
  function tasksSection() {
    return asyncSection(() => api.list('tasks', { course_id: course.id }), (rows) => {
      const open = openTasks(rows);
      if (!open.length) return emptyState({ icon: 'leaf', compact: true, title: 'No open tasks', message: 'Add the next thing to do.' });
      const next = nextDeadline(rows, D.now());
      return h('div.stack-sm',
        next ? h('div.course-next',
          h('span.small.muted', 'Next deadline'),
          h('div.row', dueChip(next.due, D.now()), h('span.small.strong', next.title), h('span.small.muted', shortDay(next.due)))) : null,
        h('ul.list', open.map((t) => h('li.list-item',
          checkButton(t),
          h('div.list-item-main',
            h('button.task-title-btn', { type: 'button', onClick: () => openTaskDialog(t) }, t.title),
            h('div.list-item-meta', taskMeta(t, { now: D.now(), showCategory: false, showCourse: false })))))));
    }, { lines: 3 });
  }

  // ------------------------------------------------------------ attendance
  function attendanceSection() {
    return asyncSection(async () => {
      const to = currentDay();
      const from = D.addDays(to, -28);
      const [cal, log, classes] = await Promise.all([
        api.get('calendar', { from, to }).then(asList),
        api.list('attendance', { course_id: course.id }),
        api.list('events', { course_id: course.id }),
      ]);
      const hasClassTimes = classes.some((e) => CLASS_KINDS.has(e.kind));
      const nowStr = D.now();
      const occ = cal.filter((r) => r.source === 'event' && String(r.course_id) === String(course.id) && CLASS_KINDS.has(r.kind) && r.start <= nowStr)
        .sort((a, b) => b.start.localeCompare(a.start));
      return { occ, log, hasClassTimes };
    }, ({ occ, log, hasClassTimes }) => {
      const counts = { present: 0, late: 0, absent: 0, excused: 0 };
      for (const r of log) if (counts[r.status] !== undefined) counts[r.status] += 1;
      const baseline = Number(course.absences_baseline) || 0;
      const limit = course.absence_limit;
      const absTotal = baseline + counts.absent;
      const sorted = log.slice().sort((a, b) => (b.date || '').localeCompare(a.date || ''));
      return h('div.stack',
        h('div.row-loose',
          h('div.stat', h('span.stat-value', limit != null ? `${absTotal} / ${limit}` : absTotal), h('span.stat-label', baseline ? `absences (${baseline} from before tracking)` : 'absences')),
          h('div.stat', h('span.stat-value', counts.present + counts.late), h('span.stat-label', 'attended')),
          counts.excused ? h('div.stat', h('span.stat-value', counts.excused), h('span.stat-label', 'excused')) : null),
        occ.length ? h('div.stack-xs',
          h('span.small.muted', 'Recent classes'),
          h('ul.list', occ.slice(0, 10).map((o) => h('li.list-item',
            h('div.list-item-main',
              h('span.list-item-title', D.formatDate(o.date || o.start, 'short')),
              h('div.list-item-meta', h('span.num', D.formatRange(o.start, o.end)), chip(labelFor([{ value: 'lecture', label: 'Lecture' }, { value: 'lab', label: 'Lab' }], o.kind)), o.required ? null : chip('Optional'))),
            h('div.list-item-actions', attendanceControl(o))))))
          : emptyState({
            icon: 'calendar', compact: true, title: 'No classes to mark yet',
            message: hasClassTimes
              ? 'Each class shows up here once it has started, so you can mark it.'
              : 'Once class times are added, each class from the last four weeks shows up here.',
          }),
        sorted.length ? logDisclosure(details({
          summary: `Full log (${sorted.length})`,
          open: logOpen,
          body: h('ul.list', sorted.map((r) => h('li.list-item',
            h('div.list-item-main',
              h('span.list-item-title', D.formatDate(r.date, 'short')),
              h('div.list-item-meta', h('span', r.title || ''), r.note ? h('span', r.note) : null)),
            h('div.list-item-actions', attendanceControl(markFromRecord(r)))))),
        })) : null);
    }, { lines: 3 });
  }

  /** Marking inside the full log reloads the section: keep the log open across that. */
  function logDisclosure(el) {
    el.addEventListener('toggle', () => { logOpen = el.open; });
    return el;
  }

  function attendanceControl(o) {
    let current = o.attendance || null;
    const date = o.date || D.datePart(o.start);
    const group = h('div.attendance', { role: 'group', 'aria-label': `Attendance for ${D.formatDate(date, 'short')}` });
    const btns = ATTENDANCE.map((opt) => {
      const b = button(opt.label, async () => {
        const prev = current;
        const clearing = current === opt.value;
        current = clearing ? null : opt.value;
        sync();
        try {
          if (clearing) await api.del(`attendance?event_id=${o.ref_id}&date=${date}`);
          else await api.put('attendance', { event_id: o.ref_id, date, status: opt.value });
          store.emit('attendance');
          if (!clearing && opt.value === 'absent') toast('Logged as absent. It is data, not a verdict.');
          else if (!clearing) toast('Logged.', { tone: 'success' });
        } catch (err) {
          current = prev;
          sync();
          throw err;
        }
      }, { size: 'sm', variant: 'ghost', attrs: { 'aria-pressed': 'false' } });
      b.dataset.value = opt.value;
      return b;
    });
    function sync() {
      for (const b of btns) {
        const on = b.dataset.value === current;
        b.setAttribute('aria-pressed', String(on));
        b.classList.toggle('btn-ghost', !on);
        b.classList.toggle('btn-secondary', on);
      }
    }
    sync();
    group.append(...btns);
    return group;
  }

  // ------------------------------------------------------------ resources
  function resourcesSection() {
    return asyncSection(async () => {
      if (!course.folder_path) return null;
      return api.get('resources/scan', { course_id: course.id }).then(asList);
    }, (files) => {
      if (files === null) {
        return emptyState({
          icon: 'book', compact: true, title: 'No folder linked',
          message: isStudyKind(course.kind) ? 'Link the folder where this course\'s slides and study guides live.' : 'Link the folder where its files live.',
          action: button('Link a folder', () => editCourseDialog(course), { size: 'sm', variant: 'primary', icon: 'edit' }),
        });
      }
      if (!files.length) {
        return emptyState({
          icon: 'inbox', compact: true, title: 'No study files found',
          message: 'Compass looks three folders deep for .html, .pdf, .docx, .pptx, .ppt and .md files. Check the folder path if this looks wrong.',
        });
      }
      return resourceList(files);
    }, { lines: 3 });
  }

  function resourceList(files) {
    const guides = files.filter((f) => f.ext === 'html');
    const state = { filter: guides.length ? 'guides' : 'all', q: '', all: false };
    const listEl = h('div.stack-sm');
    const draw = () => {
      const q = state.q.trim().toLowerCase();
      const rows = files.filter((f) => (state.filter === 'all' || (state.filter === 'guides') === (f.ext === 'html')) && (!q || f.rel.toLowerCase().includes(q)));
      const shown = state.all ? rows : rows.slice(0, 8);
      mount(listEl,
        rows.length ? h('ul.list', shown.map((f) => h('li.list-item',
          h('div.list-item-main',
            h('span.list-item-title.wrap-anywhere', f.name),
            h('div.list-item-meta',
              f.ext === 'html' ? chip('Study guide', { tone: 'accent' }) : chip(f.ext.toUpperCase()),
              f.rel.includes('/') ? h('span.truncate', f.rel.slice(0, f.rel.lastIndexOf('/'))) : null,
              h('span', D.formatDate(f.modified, 'dm')))),
          h('div.list-item-actions', button('Open', () => openPath(f.path), { size: 'sm', variant: 'secondary' })))))
          : h('p.small.muted', 'Nothing matches.'),
        rows.length > shown.length ? button(`Show all ${rows.length}`, () => { state.all = true; draw(); }, { size: 'sm', variant: 'ghost' }) : null);
    };
    const search = input({ type: 'search', placeholder: 'Search files', 'aria-label': `Search ${roleWords().container} files`, class: 'input-sm' });
    search.addEventListener('input', () => { state.q = search.value; state.all = false; draw(); });
    const seg = segmented({
      label: 'Show', size: 'sm', value: state.filter,
      options: [{ value: 'guides', label: `Study guides (${guides.length})` }, { value: 'other', label: `Slides and notes (${files.length - guides.length})` }, { value: 'all', label: 'All' }],
      onChange: (v) => { state.filter = v; state.all = false; draw(); },
    });
    draw();
    return h('div.stack-sm', seg, search, listEl);
  }

  // ------------------------------------------------------------ drafts
  function helpersBody() {
    return h('div.stack-sm',
      h('p.small.muted', 'Compass writes the text. You read it, edit it and send it yourself.'),
      button('Draft email to instructor', () => emailDialog(), { icon: 'mail', className: 'btn-block' }),
      button('Copy study prompt for your AI assistant', () => promptDialog(), { icon: 'copy', className: 'btn-block' }),
      linkButton('Study cards and guides', '#/study', { variant: 'ghost', icon: 'layers', className: 'btn-block' }));
  }

  async function emailDialog() {
    let missed = [];
    try { missed = (await api.list('assessments', { course_id: course.id, status: 'missed' })); } catch { missed = []; }
    const profile = readProfile(store.get('settings'), local.get('profile', null));
    const kinds = [{ value: 'dn', label: 'Attendance warning' }, { value: 'missed', label: 'Missed assessment' }, { value: 'standing', label: 'Check my standing' }];
    let kind = (Number(course.dn_warnings) || 0) > 0 ? 'dn' : missed.length ? 'missed' : 'standing';
    let itemId = missed[0] ? String(missed[0].id) : '';
    const nameIn = input({ value: profile.name || '', placeholder: 'Your full name', 'aria-label': 'Your name' });
    const idIn = input({ value: profile.student_id || '', placeholder: roleWords().idLabel, 'aria-label': roleWords().idLabel, inputmode: 'numeric' });
    const itemSel = selectEl(missed.map((m) => ({ value: m.id, label: m.title })), itemId, { 'aria-label': 'Which assessment' });
    const out = h('div');
    const itemField = field('Which one', itemSel);
    const redraw = () => {
      itemField.hidden = !(kind === 'missed' && missed.length);
      const text = draftEmail(course, kind, missed.find((m) => String(m.id) === String(itemId)) || null, { name: nameIn.value.trim(), student_id: idIn.value.trim() });
      mount(out, copyBlock(text, { label: 'Copy email', rows: 13, success: 'Draft copied. Paste it into Outlook, check it, then send.' }));
    };
    const save = () => { const p = { name: nameIn.value.trim(), student_id: idIn.value.trim() }; local.set('profile', p); saveSettings(profilePatch(p)).catch(() => {}); redraw(); };
    nameIn.addEventListener('change', save);
    idIn.addEventListener('change', save);
    itemSel.addEventListener('change', () => { itemId = itemSel.value; redraw(); });
    const seg = segmented({ label: 'What is it about', options: kinds, value: kind, onChange: (v) => { kind = v; redraw(); } });
    redraw();
    modal({
      title: 'Draft email to instructor',
      description: `${course.instructor || 'Your instructor'} · ${course.code}. Compass never sends email.`,
      size: 'lg',
      body: h('div.stack', seg, itemField,
        h('div.form-grid', field('Your name', nameIn), field(roleWords().idLabel, idIn)),
        out),
    });
  }

  async function promptDialog() {
    const [assessments, files] = await Promise.all([
      api.list('assessments', { course_id: course.id, status: 'upcoming', order: 'due' }).catch(() => []),
      course.folder_path ? api.get('resources/scan', { course_id: course.id }, { quiet: true }).then(asList).catch(() => []) : [],
    ]);
    const next = assessments[0] || null;
    const topics = textarea({ rows: 2, placeholder: 'Optional: the chapters or ideas you want to cover', 'aria-label': 'Topics' });
    const out = h('div');
    const redraw = () => mount(out, copyBlock(studyPrompt({ course, next, topics: topics.value, files: files.map((f) => f.name) }),
      { label: 'Copy prompt', rows: 12, success: 'Prompt copied. Paste it into your AI assistant.' }));
    topics.addEventListener('input', redraw);
    redraw();
    modal({
      title: 'Study prompt for your AI assistant',
      description: next ? `Built around ${next.title}, ${D.formatDate(next.due, 'short')}.` : 'No dated assessment yet, so this one is general.',
      size: 'lg',
      body: h('div.stack', field('Topics (optional)', topics), out),
    });
  }

  async function openPath(path) {
    await api.post('open', { path });
    toast('Opening in your default app.', { tone: 'success' });
  }
}
