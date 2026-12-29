// Triage: the academic audit wizard, one course at a time.
//   1. Audit each course (standing, attendance, DN, missed work, next deadline, next action)
//   2. Instructor contact list with email drafts (copy only, never sends)
//   3. Deadline review
//   4. Pick one high-impact task and start a focus session
// Progress (current step, emails marked sent, your name for drafts) lives in localStorage;
// everything else is saved to the server.

import { courseName, ownTitle } from '../rolekit.js';
import { api, asList, refreshCourses, saveSettings } from '../api.js';
import { readProfile, profilePatch } from '../profilekit.js';
import { store, currentDay, weekStartDay, withoutArchived } from '../store.js';
import {
  h, mount, button, linkButton, chip, card, pageHeader, emptyState, errorState, loading, toast,
  buildForm, formDialog, icon, riskChip, courseChip, assessmentDueChip, segmented, field, input, selectEl,
  iconButton, copyText, textarea, local, plural, labelFor, STANDINGS, ASSESSMENT_TYPES, progressBar,
} from '../ui.js';
import * as D from '../dates.js';
import { CURRENT_GRADE_FIELD, isInProgress, studyOnly, takenCourses } from '../examkit.js';
import { saveDayPlan, focusHref, reasonsList, scorePill, taskMeta } from '../taskkit.js';

const STEPS = [
  { n: 1, label: 'Audit courses' },
  { n: 2, label: 'Contact instructors' },
  { n: 3, label: 'Review deadlines' },
  { n: 4, label: 'Start one task' },
];

const RECOVERABLE = [
  { value: 'unknown', label: 'Not sure' },
  { value: 'pending', label: 'Asked, waiting' },
  { value: 'yes', label: 'Yes' },
  { value: 'no', label: 'No' },
];

const EXAM_TYPES = new Set(['exam', 'midterm', 'final', 'quiz']);

function loadProgress() {
  const p = local.get('triage', {}) || {};
  return {
    step: [1, 2, 3, 4].includes(p.step) ? p.step : 1,
    contacted: p.contacted || {},
    audited: p.audited || [],
    deadlinesReviewed: !!p.deadlinesReviewed,
    started: !!p.started,
    courseId: p.courseId ?? null,
  };
}

export async function render(root, ctx) {
  const progress = loadProgress();
  // Email drafts the user has edited, kept across redraws (typing a name must not wipe them).
  const draftEdits = new Map(); // `${courseId}|${template}` -> text
  const draftChoice = new Map(); // courseId -> chosen template value
  const qStep = Number(ctx.query.get('step'));
  if ([1, 2, 3, 4].includes(qStep)) progress.step = qStep;
  const save = () => local.set('triage', progress);

  let risk = [];
  let assessments = [];
  let tasks = [];
  let loadError = null;

  async function loadAll() {
    const results = await Promise.allSettled([
      refreshCourses(),
      api.get('risk').then(asList),
      api.list('assessments'),
      api.list('tasks'),
    ]);
    const [, r, a, t] = results;
    risk = r.status === 'fulfilled' ? r.value : risk;
    assessments = a.status === 'fulfilled' ? a.value : assessments;
    tasks = t.status === 'fulfilled' ? t.value : tasks;
    const failed = results.find((x) => x.status === 'rejected');
    loadError = failed ? failed.reason : null;
  }

  const courses = () => takenCourses(store.courses());
  const riskOf = (id) => risk.find((r) => String(r.course_id) === String(id)) || null;
  const isAudited = (c) => progress.audited.includes(c.id) || c.standing !== 'unknown'
    || c.absences_baseline != null || c.current_grade != null;

  function header() {
    const list = courses();
    const audited = list.filter(isAudited).length;
    return h('div.stack',
      pageHeader({
        eyebrow: 'Course by course',
        title: 'Triage',
        subtitle: 'Go course by course. "Not sure yet" is a fine answer. Write what you know and move on.',
        actions: [h('div.stack-xs', { style: { minWidth: '180px' } },
          h('span.small.muted.num', `${audited} of ${list.length} courses audited`),
          progressBar(audited, list.length || 1, { label: 'Courses audited' }))],
      }),
      h('nav.stepper', { 'aria-label': 'Triage steps' }, STEPS.map((s) => {
        const done = (s.n === 1 && list.length && audited === list.length)
          || (s.n === 2 && progress.step > 2 && contactsPending().length === 0)
          || (s.n === 3 && progress.deadlinesReviewed)
          || (s.n === 4 && progress.started);
        return h('button', {
          type: 'button',
          class: ['step-btn', done && 'is-done'],
          'aria-current': progress.step === s.n ? 'step' : null,
          onClick: () => go(s.n),
        }, h('span.step-num', done && progress.step !== s.n ? icon('check', { size: 12 }) : String(s.n)), s.label);
      })));
  }

  function go(n) {
    progress.step = n;
    save();
    draw();
    window.scrollTo(0, 0);
  }

  function draw() {
    const body = progress.step === 1 ? stepAudit()
      : progress.step === 2 ? stepContacts()
        : progress.step === 3 ? stepDeadlines()
          : stepStart();
    mount(root, header(),
      loadError ? h('div', { style: { marginBottom: 'var(--s-16)' } }, errorState(loadError, async () => { await loadAll(); draw(); }, { title: 'Some triage data did not load.' })) : null,
      body);
  }

  mount(root, pageHeader({ title: 'Triage', eyebrow: 'Course by course' }), loading('Loading courses', { lines: 6 }));
  await loadAll();
  if (ctx.signal.aborted) return undefined;
  draw();
  return undefined;

  // =============================================================== STEP 1
  function stepAudit() {
    const list = courses();
    if (!list.length) {
      return emptyState({ icon: 'book', title: 'No courses to audit', message: 'Triage covers courses you take. Add one on the Courses page.', action: linkButton('Open Courses', '#/courses') });
    }
    let current = list.find((c) => String(c.id) === String(progress.courseId));
    if (!current) current = list.find((c) => !isAudited(c)) || list[0];
    progress.courseId = current.id;
    save();

    const picker = h('div.course-picker', { role: 'list', 'aria-label': 'Courses' }, list.map((c) => {
      const r = riskOf(c.id);
      return h('button.course-pick', {
        type: 'button',
        role: 'listitem',
        'aria-current': String(c.id === current.id),
        onClick: () => { progress.courseId = c.id; save(); draw(); },
      },
      h('span.course-dot', { style: { background: c.color || 'var(--text-3)' }, 'aria-hidden': 'true' }),
      h('span.course-pick-main',
        h('span.course-pick-code', c.code),
        ownTitle(c) ? h('span.course-pick-sub', c.title) : null),
      isAudited(c) ? h('span.course-pick-state', { title: 'Audited' }, icon('check', { size: 14, label: 'Audited' }))
        : (r && r.level !== 'unknown' ? riskChip(r.level) : null));
    }));

    return h('div.triage-layout', picker, auditCard(current, list));
  }

  function auditCard(course, list) {
    const r = riskOf(course.id);
    const missed = assessments.filter((a) => a.course_id === course.id && a.status === 'missed');
    const upcoming = assessments
      .filter((a) => a.course_id === course.id && a.status === 'upcoming' && (a.due >= D.now() || isInProgress(a, D.now())))
      .sort((a, b) => D.compareISO(a.due, b.due));

    const standingForm = buildForm([
      { name: 'standing', label: 'How is it going?', type: 'select', options: STANDINGS },
      { ...CURRENT_GRADE_FIELD, placeholder: 'If you know it' },
      { name: 'standing_note', label: 'What you know', type: 'textarea', rows: 2, placeholder: 'e.g. "Missed 2 labs, midterm went OK"' },
    ], course);
    const attendanceForm = buildForm([
      { name: 'absences_baseline', label: 'Absences so far', type: 'number', min: 0, step: 1, hint: 'Before Compass started tracking. Leave empty if unsure.' },
      { name: 'absence_limit', label: 'Absence limit (classes you can miss)', type: 'number', min: 0, step: 1, hint: 'From the syllabus (where an attendance warning starts). Some universities call this DN or FA.' },
      { name: 'dn_warnings', label: 'Attendance warnings received', type: 'number', min: 0, step: 1 },
    ], course);

    // Missed work rows (new ones). Existing missed items are listed above them.
    const missedRows = [];
    const missedWrap = h('div.stack-sm');
    function addMissedRow(values = {}) {
      const row = {
        title: input({ placeholder: 'e.g. Online quiz 2', 'aria-label': 'Missed item' }),
        type: selectEl(ASSESSMENT_TYPES, values.type || 'quiz', { 'aria-label': 'Type' }),
        due: input({ type: 'date', value: values.due || currentDay(), 'aria-label': 'Was due' }),
        recoverable: selectEl(RECOVERABLE, 'unknown', { 'aria-label': 'Can it be recovered?' }),
      };
      const el = h('div.missed-row',
        field('Missed item', row.title),
        field('Type', row.type),
        field('Was due', row.due),
        field('Recoverable?', row.recoverable),
        iconButton('x', 'Remove this row', () => {
          el.remove();
          missedRows.splice(missedRows.indexOf(row), 1);
        }, { size: 'sm' }));
      row.el = el;
      missedRows.push(row);
      missedWrap.append(el);
      row.title.focus();
    }

    const deadlineForm = buildForm([
      { name: 'title', label: 'Next deadline', type: 'text', placeholder: 'e.g. Assignment 3', full: true },
      { name: 'type', label: 'Type', type: 'select', options: ASSESSMENT_TYPES, default: 'assignment' },
      { name: 'due', label: 'Due', type: 'datetime' },
      { name: 'weight', label: 'Weight (% of course)', type: 'number', min: 0, max: 100, step: 0.5 },
    ], {});
    const actionForm = buildForm([
      { name: 'title', label: 'Next action', type: 'text', placeholder: 'e.g. Email Dr. about the missed quiz', full: true },
      { name: 'due', label: 'Do it by', type: 'datetime', default: `${D.addDays(currentDay(), 1)}T23:59` },
      { name: 'estimate_min', label: 'Time it needs', type: 'select', options: [10, 15, 25, 50, 90].map((m) => ({ value: m, label: D.durationLabel(m) })), default: 25, parse: Number },
    ], {});
    for (const f of [standingForm, attendanceForm, deadlineForm, actionForm]) {
      f.el.addEventListener('submit', (e) => e.preventDefault());
    }

    const idx = list.findIndex((c) => c.id === course.id);
    const nextCourse = list.slice(idx + 1).find((c) => !isAudited(c)) || list.find((c) => !isAudited(c) && c.id !== course.id);

    // What has already been written by an earlier (partly failed) save, so saving again never duplicates it.
    let deadlineSaved = false;
    let actionSaved = false;

    async function saveAudit({ advance }) {
      // 1. Check everything before writing anything.
      for (const f of [standingForm, attendanceForm]) {
        const problem = f.validate(f.read());
        if (problem) throw new Error(problem);
      }
      const dl = deadlineForm.read();
      const act = actionForm.read();
      if (!deadlineSaved && dl.title && !dl.due) throw new Error('The next deadline needs a due date (or clear its title).');
      if (!deadlineSaved && dl.title) {
        const problem = deadlineForm.validate(dl);
        if (problem) throw new Error(problem);
      }
      if (!actionSaved && act.title) {
        const problem = actionForm.validate(act);
        if (problem) throw new Error(problem);
      }

      // 2. Write. Each piece is marked as saved the moment it is, so a retry only does what is left.
      const a = standingForm.read();
      const b = attendanceForm.read();
      const patch = {
        standing: a.standing || 'unknown',
        current_grade: a.current_grade,
        standing_note: a.standing_note || '',
        absences_baseline: b.absences_baseline,
        absence_limit: b.absence_limit,
        dn_warnings: b.dn_warnings ?? 0,
      };
      await api.update('courses', course.id, patch);

      let created = 0;
      for (const row of [...missedRows]) {
        const title = row.title.value.trim();
        if (!title || row.saved) continue;
        await api.create('assessments', {
          course_id: course.id, title, type: row.type.value, due: `${row.due.value || currentDay()}T23:59`,
          status: 'missed', recoverable: row.recoverable.value,
        });
        row.saved = true;
        created += 1;
      }
      if (!deadlineSaved && dl.title && dl.due) {
        await api.create('assessments', {
          course_id: course.id, title: dl.title, type: dl.type || 'other', due: dl.due, weight: dl.weight, status: 'upcoming',
        });
        deadlineSaved = true;
        created += 1;
      }
      if (!actionSaved && act.title) {
        await api.create('tasks', {
          title: act.title, category: 'academic', course_id: course.id, kind: 'recovery',
          consequence: 5, due: act.due || null, estimate_min: act.estimate_min || 25, source: 'manual', status: 'todo',
        });
        actionSaved = true;
      }
      // Saved: clear the missed rows that were created so they are not written twice.
      for (const row of [...missedRows]) {
        if (!row.saved) continue;
        row.el.remove();
        missedRows.splice(missedRows.indexOf(row), 1);
      }
      if (!progress.audited.includes(course.id)) progress.audited.push(course.id);
      save();
      await loadAll();
      store.emit('assessments');
      store.emit('tasks');
      toast(`${course.code} audited. One less unknown.${created ? ` ${plural(created, 'item')} added.` : ''}`, { tone: 'success' });
      if (advance) {
        if (nextCourse) progress.courseId = nextCourse.id;
        else {
          toast('Every course has been looked at. Next: who to contact.', { tone: 'success' });
          progress.step = 2;
        }
        save();
      }
      draw();
      window.scrollTo(0, 0);
    }

    return card({
      title: courseName(course),
      subtitle: [course.instructor, course.crn ? `CRN ${course.crn}` : null, course.kind === 'lab' ? 'Lab' : null].filter(Boolean).join(' · ') || null,
      actions: r ? [riskChip(r.level, { reasons: r.reasons })] : null,
      body: h('div.stack-lg',
        r && r.reasons && r.reasons.length && r.level !== 'unknown'
          ? h('div.callout', icon('info'), h('div.stack-xs', h('span.strong', 'What Compass sees now'), reasonsList(r.reasons))) : null,
        h('section.audit-section',
          h('div.audit-section-title', h('h3.h4', 'Grade and standing')),
          standingForm.el),
        h('section.audit-section',
          h('div.audit-section-title', h('h3.h4', 'Attendance'),
            r && r.absences != null ? h('span.small.muted.num', `Compass counts ${r.absences} absence${r.absences === 1 ? '' : 's'} so far`) : null),
          attendanceForm.el),
        h('section.audit-section',
          h('div.audit-section-title', h('h3.h4', 'Missed work'),
            button('Add missed item', () => addMissedRow(), { size: 'sm', variant: 'ghost', icon: 'plus' })),
          missed.length ? h('ul.list', missed.map((m) => missedItem(m))) : h('p.small.muted', 'Nothing missed is recorded for this course.'),
          missedWrap),
        h('section.audit-section',
          h('div.audit-section-title', h('h3.h4', 'Next deadline'),
            upcoming.length ? h('span.small.muted', `${plural(upcoming.length, 'upcoming deadline')} recorded`) : null),
          upcoming.length ? h('ul.list', upcoming.slice(0, 3).map((a) => h('li.list-item',
            h('div.list-item-main', h('span.list-item-title', a.title),
              h('div.list-item-meta', assessmentDueChip(a), h('span', labelFor(ASSESSMENT_TYPES, a.type)), a.weight ? h('span.num', `${a.weight}%`) : null))))) : null,
          h('p.small.muted', upcoming.length ? 'Add another if one is missing:' : 'Add the next one you know about:'),
          deadlineForm.el),
        h('section.audit-section',
          h('div.audit-section-title', h('h3.h4', 'Next action'),
            h('span.small.muted', 'One concrete step. It becomes a task.')),
          actionForm.el)),
      footer: h('div.row-between',
        nextCourse ? button('Skip for now', () => { progress.courseId = nextCourse.id; save(); draw(); }, { variant: 'ghost' }) : h('span'),
        h('div.row',
          button('Save', () => saveAudit({ advance: false }), {}),
          button(nextCourse ? 'Save and next course' : 'Save and continue', () => saveAudit({ advance: true }), { variant: 'primary', iconRight: 'arrow-right' }))),
    });
  }

  function missedItem(m) {
    const sel = selectEl(RECOVERABLE, m.recoverable || 'unknown', { class: 'input-sm', 'aria-label': `Can "${m.title}" be recovered?` });
    sel.style.width = 'auto';
    sel.addEventListener('change', async () => {
      try {
        await api.update('assessments', m.id, { recoverable: sel.value });
        m.recoverable = sel.value;
        store.emit('assessments');
        toast('Updated.', { tone: 'success' });
        api.get('risk').then((x) => { risk = asList(x); }).catch(() => {});
      } catch (err) {
        sel.value = m.recoverable || 'unknown';
        toast(err.message, { tone: 'error' });
      }
    });
    return h('li.list-item',
      h('div.list-item-main',
        h('span.list-item-title', m.title),
        h('div.list-item-meta', h('span', labelFor(ASSESSMENT_TYPES, m.type)), h('span', `was due ${D.formatDate(m.due)}`))),
      h('div.list-item-actions', h('span.small.muted', 'Recoverable?'), sel));
  }

  // =============================================================== STEP 2
  function contactReasons(c) {
    const reasons = [];
    if (c.dn_warnings > 0) reasons.push({ kind: 'dn', text: plural(c.dn_warnings, 'attendance warning') });
    const missed = assessments.filter((a) => a.course_id === c.id && a.status === 'missed' && ['unknown', 'pending'].includes(a.recoverable || 'unknown'));
    for (const m of missed) reasons.push({ kind: 'missed', text: `Missed: ${m.title}`, item: m });
    const r = riskOf(c.id);
    if (!reasons.length && r && (r.level === 'critical' || r.level === 'high')) reasons.push({ kind: 'checkin', text: `${r.level === 'critical' ? 'Critical' : 'High'} risk` });
    return reasons;
  }

  function contactsNeeded() {
    return courses().map((c) => ({ course: c, reasons: contactReasons(c) })).filter((x) => x.reasons.length);
  }

  function contactsPending() {
    return contactsNeeded().filter((x) => !progress.contacted[x.course.id]);
  }

  function profile() {
    return readProfile(store.get('settings'), local.get('profile', null));
  }

  function salutation(c) {
    const name = (c.instructor || '').trim();
    if (!name) return 'Dear Professor,';
    const parts = name.split(/\s+/);
    return c.kind === 'lab' ? `Dear ${name},` : `Dear Dr. ${parts[parts.length - 1]},`;
  }

  function draftEmail(c, kind, item) {
    const me = profile();
    const name = me.name || '[Your name]';
    const idPart = me.student_id ? ` (ID ${me.student_id})` : '';
    const crn = c.crn ? ` (CRN ${c.crn})` : '';
    const sign = ['', 'Thank you for your time.', '', 'Best regards,', name, me.student_id ? `ID ${me.student_id}` : null].filter((x) => x !== null);
    if (kind === 'dn') {
      return [
        `Subject: ${c.code} attendance, ${name}`,
        '',
        salutation(c),
        '',
        `I hope you are well. I'm ${name}${idPart}, a student in ${courseName(c, ' ')}${crn}.`,
        `I received ${c.dn_warnings > 1 ? `${c.dn_warnings} attendance warnings` : 'an attendance warning'}, and I want to make sure I stay within the limit for the rest of the term.`,
        'Could you confirm how many absences are recorded for me, and whether any of them can be reviewed? I can share documentation for any excused absences.',
        'I am attending every remaining class.',
        ...sign,
      ].join('\n');
    }
    if (kind === 'missed') {
      const what = item ? `${item.title}${item.due ? ` (due ${D.formatDate(item.due, 'dm')})` : ''}` : 'a recent assessment';
      return [
        `Subject: ${c.code}, missed ${item ? item.title : 'assessment'}`,
        '',
        salutation(c),
        '',
        `I'm ${name}${idPart}, a student in ${courseName(c, ' ')}${crn}.`,
        `I missed ${what}, and I take responsibility for that.`,
        'Is there any way to make it up, or an alternative I could complete? If not, I would appreciate knowing so I can plan around it.',
        'I am keeping up with the course from now on and can come to office hours if that is easier.',
        ...sign,
      ].join('\n');
    }
    return [
      `Subject: ${c.code}, checking my standing`,
      '',
      salutation(c),
      '',
      `I'm ${name}${idPart}, a student in ${courseName(c, ' ')}${crn}.`,
      'I want to make sure I am on track in your course. Could you let me know my current standing, and anything I should focus on before the next assessment?',
      ...sign,
    ].join('\n');
  }

  function stepContacts() {
    const me = profile();
    const nameIn = input({ value: me.name || '', placeholder: 'Your full name', 'aria-label': 'Your name' });
    const idIn = input({ value: me.student_id || '', placeholder: 'Student ID', 'aria-label': 'Student ID', inputmode: 'numeric' });
    const saveProfile = () => {
      const p = { name: nameIn.value.trim(), student_id: idIn.value.trim() };
      local.set('profile', p);
      saveSettings(profilePatch(p)).catch(() => {});
      draw();
    };
    nameIn.addEventListener('change', saveProfile);
    idIn.addEventListener('change', saveProfile);

    const needed = contactsNeeded();
    return h('div.stack-lg',
      card({
        title: 'Your details for the drafts',
        subtitle: 'Stored only in this browser. Compass never sends email; you copy, check and send it yourself.',
        body: h('div.form-grid', field('Name', nameIn), field('Student ID', idIn)),
      }),
      needed.length ? h('div.stack', needed.map(({ course, reasons }) => contactCard(course, reasons)))
        : card({
          body: emptyState({
            icon: 'mail',
            title: 'No one needs an email right now',
            message: 'No attendance warnings or unresolved missed work are recorded. If that changes, they will show up here.',
          }),
        }),
      h('div.row-end',
        button('Back', () => go(1), { variant: 'ghost' }),
        button('Next: review deadlines', () => go(3), { variant: 'primary', iconRight: 'arrow-right' })));
  }

  function contactCard(c, reasons) {
    const kinds = [...new Set(reasons.map((r) => r.kind))];
    const missedItems = reasons.filter((r) => r.kind === 'missed').map((r) => r.item);
    const options = [
      kinds.includes('dn') ? { value: 'dn', label: 'Attendance warning' } : null,
      ...missedItems.map((m) => ({ value: `missed:${m.id}`, label: `Missed: ${m.title}` })),
      { value: 'checkin', label: 'Check-in' },
    ].filter(Boolean);
    let choice = options.some((o) => o.value === draftChoice.get(c.id)) ? draftChoice.get(c.id) : options[0].value;
    const ta = textarea({ rows: 12, class: 'copy-block-text', 'aria-label': `Email draft for ${c.code}` });
    const editKey = () => `${c.id}|${choice}`;
    const freshDraft = () => {
      const [kind, id] = choice.split(':');
      const item = id ? missedItems.find((m) => String(m.id) === id) : null;
      return draftEmail(c, kind, item);
    };
    const setDraft = () => {
      const edited = draftEdits.get(editKey());
      ta.value = edited !== undefined ? edited : freshDraft();
    };
    ta.addEventListener('input', () => { draftEdits.set(editKey(), ta.value); });
    setDraft();
    const sent = progress.contacted[c.id];

    return card({
      title: `${c.code} · ${c.instructor || 'Instructor'}`,
      subtitle: ownTitle(c) || null,
      actions: [sent ? chip(`Sent ${D.formatDate(sent, 'dm')}`, { tone: 'success', icon: 'check' }) : null],
      body: h('div.stack',
        h('div.row', reasons.map((r) => chip(r.text, { tone: r.kind === 'dn' ? 'warn' : 'neutral' }))),
        options.length > 1 ? segmented({
          label: 'Email template',
          options,
          value: choice,
          size: 'sm',
          onChange: (v) => { choice = v; draftChoice.set(c.id, v); setDraft(); },
        }) : null,
        ta,
        h('div.row-between',
          h('p.small.muted', 'Edit freely. Find the instructor address on Moodle or the syllabus.'),
          button('Reset draft', () => { draftEdits.delete(editKey()); setDraft(); }, { size: 'sm', variant: 'ghost', title: 'Go back to the template text' }))),
      footer: h('div.row-between',
        h('div.row',
          button('Copy email', () => copyText(ta.value, { success: 'Draft copied. Paste it into Outlook, check it, then send.' }), { icon: 'copy', variant: 'primary', size: 'sm' }),
          sent
            ? button('Mark not sent', () => { delete progress.contacted[c.id]; save(); draw(); }, { size: 'sm', variant: 'ghost' })
            : button('Mark as sent', () => {
              progress.contacted[c.id] = currentDay();
              save();
              toast(`Marked as sent. Asking early is the strongest move you have.`, { tone: 'success' });
              draw();
            }, { size: 'sm', icon: 'check' })),
        sent ? button('Add follow-up task', async () => {
          await api.create('tasks', {
            title: `Follow up with ${c.instructor || 'the instructor'} (${c.code}) if no reply`,
            category: 'academic', course_id: c.id, kind: 'admin', consequence: 4, estimate_min: 10,
            due: `${D.addDays(currentDay(), 3)}T12:00`, planned_date: D.addDays(currentDay(), 3), source: 'manual', status: 'todo',
          });
          store.emit('tasks');
          toast('Follow-up planned in 3 days.', { tone: 'success' });
        }, { size: 'sm', variant: 'ghost', icon: 'plus' }) : null),
    });
  }

  // =============================================================== STEP 3
  async function addDeadline(defaults = {}) {
    const saved = await formDialog({
      title: 'Add deadline',
      fields: [
        { name: 'course_id', label: 'Course', type: 'select', required: true, options: [{ value: '', label: 'Choose a course' }, ...courses().map((c) => ({ value: c.id, label: c.code }))], parse: (v) => (v ? Number(v) : null) },
        { name: 'type', label: 'Type', type: 'select', options: ASSESSMENT_TYPES },
        { name: 'title', label: 'Title', type: 'text', required: true, full: true },
        { name: 'due', label: 'Due', type: 'datetime', required: true },
        { name: 'weight', label: 'Weight (%)', type: 'number', min: 0, max: 100, step: 0.5 },
      ],
      values: { type: 'assignment', ...defaults },
      submitLabel: 'Add',
      onSubmit: (v) => api.create('assessments', { ...v, status: 'upcoming' }),
    });
    if (saved) {
      await loadAll();
      store.emit('assessments');
      toast('Deadline added.', { tone: 'success' });
      draw();
    }
  }

  async function editDeadline(a) {
    const saved = await formDialog({
      title: 'Edit deadline',
      fields: [
        { name: 'type', label: 'Type', type: 'select', options: ASSESSMENT_TYPES },
        { name: 'status', label: 'Status', type: 'select', options: ['upcoming', 'submitted', 'graded', 'missed', 'excused'].map((s) => ({ value: s, label: s[0].toUpperCase() + s.slice(1) })) },
        { name: 'title', label: 'Title', type: 'text', required: true, full: true },
        { name: 'due', label: 'Due', type: 'datetime', required: true },
        { name: 'weight', label: 'Weight (%)', type: 'number', min: 0, max: 100, step: 0.5 },
      ],
      values: a,
      onSubmit: (v) => api.update('assessments', a.id, v),
    });
    if (saved) {
      await loadAll();
      store.emit('assessments');
      toast('Saved.', { tone: 'success' });
      draw();
    }
  }

  async function prepTask(a) {
    const c = store.courseById(a.course_id);
    const kind = EXAM_TYPES.has(a.type) ? 'exam_prep' : (a.type === 'lab_report' ? 'lab_report' : 'assignment');
    const verb = EXAM_TYPES.has(a.type) ? 'Prepare for' : 'Work on';
    await api.create('tasks', {
      title: `${verb} ${a.title}${c ? ` (${c.code})` : ''}`,
      category: 'academic', course_id: a.course_id, assessment_id: a.id, kind,
      consequence: (a.weight || 0) >= 20 ? 5 : 4, due: a.due, estimate_min: EXAM_TYPES.has(a.type) ? 90 : 50,
      source: 'manual', status: 'todo',
    });
    await loadAll();
    store.emit('tasks');
    toast('Prep task added. Compass will spread it into your days.', { tone: 'success' });
    draw();
  }

  function stepDeadlines() {
    const now = D.now();
    const all = store.courses({ includeArchived: true });
    const upcoming = studyOnly(withoutArchived(assessments, all), all)
      .filter((a) => a.status === 'upcoming').sort((a, b) => D.compareISO(a.due, b.due));
    const future = upcoming.filter((a) => a.due >= now || isInProgress(a, now));
    const pastOpen = upcoming.filter((a) => !future.includes(a));
    const withDeadline = new Set(future.map((a) => a.course_id));
    const missing = courses().filter((c) => !withDeadline.has(c.id));
    const thisWeekEnd = D.addDays(D.weekStart(currentDay(), weekStartDay()), 7);
    const groups = [
      { label: 'This week', items: future.filter((a) => a.due < thisWeekEnd) },
      { label: 'Next week', items: future.filter((a) => a.due >= thisWeekEnd && a.due < D.addDays(thisWeekEnd, 7)) },
      { label: 'Later', items: future.filter((a) => a.due >= D.addDays(thisWeekEnd, 7)) },
    ];
    const hasPrep = (a) => tasks.some((t) => t.assessment_id === a.id && t.status !== 'dropped');

    const row = (a) => {
      const c = store.courseById(a.course_id);
      return h('li.list-item',
        h('div.list-item-main',
          h('span.list-item-title', a.title),
          h('div.list-item-meta',
            assessmentDueChip(a, now),
            c ? courseChip(c) : null,
            h('span', labelFor(ASSESSMENT_TYPES, a.type)),
            a.weight ? h('span.num', `${a.weight}%`) : null,
            hasPrep(a) ? chip('Prep task exists', { tone: 'success', icon: 'check' }) : null)),
        h('div.list-item-actions',
          hasPrep(a) ? null : button('Add prep task', () => prepTask(a), { size: 'sm', icon: 'plus' }),
          iconButton('edit', `Edit ${a.title}`, () => editDeadline(a), { size: 'sm' })));
    };

    return h('div.stack-lg',
      missing.length ? h('div.callout', icon('info'),
        h('div.stack-sm.grow',
          h('span', `No upcoming deadline recorded for ${missing.map((c) => c.code).join(', ')}. Add what you know, or import a calendar file (.ics) in Settings.`),
          h('div.row',
            button('Add deadline', () => addDeadline(), { size: 'sm', icon: 'plus' }),
            linkButton('Import a calendar (.ics)', '#/settings?section=data', { size: 'sm', variant: 'ghost' })))) : null,
      pastOpen.length ? card({
        title: 'Past due but still open',
        subtitle: 'Update each one: submitted, missed, or a new date.',
        body: h('ul.list', pastOpen.map(row)),
      }) : null,
      ...groups.map((g) => card({
        title: g.label,
        subtitle: g.items.length ? plural(g.items.length, 'deadline') : null,
        actions: g.label === 'This week' ? [button('Add deadline', () => addDeadline(), { size: 'sm', variant: 'ghost', icon: 'plus' })] : null,
        body: g.items.length ? h('ul.list', g.items.map(row)) : h('p.small.muted', 'Nothing recorded.'),
      })),
      h('div.row-end',
        button('Back', () => go(2), { variant: 'ghost' }),
        button('These look right', () => {
          progress.deadlinesReviewed = true;
          save();
          go(4);
        }, { variant: 'primary', iconRight: 'arrow-right' })));
  }

  // =============================================================== STEP 4
  function stepStart() {
    const blockMin = store.setting('block_min', 25);
    const section = (data) => {
      const picks = (data.suggestions && data.suggestions.academic) || [];
      if (!picks.length) {
        return emptyState({
          icon: 'tasks',
          title: 'No academic task is waiting',
          message: 'Go back to step 1 and add a next action for the course that worries you most.',
          action: button('Back to the audit', () => go(1)),
        });
      }
      return h('div.stack',
        h('ul.stack-sm', picks.map((s, i) => h('li', card({
          tone: i === 0 ? 'accent' : null,
          body: h('div.stack-sm',
            h('div.row-between',
              h('span.strong', s.task.title),
              h('div.row-tight', i === 0 ? chip('Highest impact', { tone: 'accent' }) : null, scorePill(s.score))),
            h('div.slot-meta', taskMeta(s.task)),
            reasonsList(s.reasons),
            h('div.row', button(`Start ${blockMin} minutes`, async () => {
              try { await saveDayPlan(data.date, { academic_task_id: s.task.id }); } catch { /* still start */ }
              progress.started = true;
              save();
              location.hash = focusHref(s.task, blockMin);
            }, { variant: i === 0 ? 'primary' : 'secondary', icon: 'play', size: 'sm' }))),
        })))),
        h('p.small.muted', 'It also becomes today\'s academic priority. Triage can be revisited any time; nothing here is final.'));
    };
    const container = h('div');
    (async () => {
      mount(container, loading('Finding the highest-impact task'));
      try {
        const data = await api.get('today');
        mount(container, section(data));
      } catch (err) {
        mount(container, errorState(err, () => draw()));
      }
    })();
    return h('div.stack-lg',
      card({
        tone: 'calm',
        body: h('div.done-card',
          h('span.done-card-icon', icon('leaf', { size: 20 })),
          h('div.stack-xs',
            h('h2.h3', `One task, ${blockMin} minutes.`),
            h('p.muted', "That's the whole ask right now. Momentum matters more than the size of the step."))),
      }),
      container,
      h('div.row-end', button('Back', () => go(3), { variant: 'ghost' })));
  }
}
