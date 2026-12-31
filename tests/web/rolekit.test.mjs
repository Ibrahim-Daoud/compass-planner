import { test } from 'node:test';
import assert from 'node:assert/strict';
import {
  roleOf, words, groupName, kindsFor, isStudyKind, isWorkKind, presetFor, rolePatch, stepsFor, taskKinds, defaultTaskKind,
  eventKinds, roleReason, onboardingFor, ROLE_CHOICES, phrases, reviewQuestions, commitmentWords, todayThree, filterChips,
  leadShown, settingsSections, welcomeText, courseName, ownTitle
} from '../../web/js/rolekit.js';
import { routeVisible, pageHidden } from '../../web/js/modulekit.js';

const as = (role) => ({ role });

test('an unset or unknown role means student', () => {
  for (const s of [undefined, {}, { role: 'wizard' }, as('student')]) assert.equal(roleOf(s), 'student');
  assert.equal(roleOf(as('other')), 'other');
});

test('the wording follows the role; a student reads what the app always said', () => {
  assert.deepEqual(words({}), { page: 'Courses', container: 'course', containers: 'courses', addContainer: 'Add course', mainWork: 'Academic', classes: 'classes' });
  assert.equal(words(as('instructor')).page, 'Teaching');
  assert.equal(words(as('instructor')).mainWork, 'Teaching');
  assert.deepEqual([words(as('other')).page, words(as('other')).containers, words(as('other')).mainWork], ['Projects', 'projects', 'Work']);
  assert.deepEqual(['student', 'instructor', 'other'].map((r) => groupName(as(r))), ['Academics', 'Teaching', 'Work']);
});

test('a student reads the settings, focus and career text the app always had', () => {
  const p = phrases({});
  assert.equal(p.countsAs, 'Counts as academic time.');
  assert.equal(p.minimumLogged, 'An academic session of 20+ minutes is logged.');
  assert.match(p.comesFirst, /^University comes first\./);
  assert.equal(p.minimumDay, 'One 25-minute academic session is enough for a minimum day.');
  assert.equal(p.workCheck, 'My coursework is under control.');
  assert.equal(p.nameHint, 'Signs the emails you draft to instructors.');
  assert.deepEqual([p.orgLabel, p.programmeLabel, p.idLabel], ['University', 'Programme', 'Student ID']);
  assert.deepEqual([p.classDaysLabel, p.classDaysHint], ['Class days', 'Days you have classes.']);
  assert.deepEqual([p.demanding, p.mailAccount, p.moodleSite], ['university is demanding', 'university account', 'your university\'s Moodle']);
  assert.equal(p.notificationNote, null);
});

test('the other roles get their own sentences', () => {
  const keys = Object.keys(phrases({}));
  for (const role of ['instructor', 'other']) assert.deepEqual(Object.keys(phrases(as(role))), keys);
  assert.doesNotMatch(Object.values(phrases(as('other'))).join(' '), /course|\bexams?\b|quiz|universit|instructor|teacher|lecture|semester|student|grades|academ/i);
  assert.match(phrases(as('instructor')).comesFirst, /^Teaching comes first\./);
  assert.doesNotMatch(phrases(as('instructor')).gateIntro, /grades|academ/i);
});

test('an instructor is not asked for a student number or told about their teachers', () => {
  const p = phrases(as('instructor'));
  assert.equal(p.idLabel, 'ID number');
  assert.doesNotMatch(Object.values(p).join(' '), /Student ID|your teachers|to instructors|Year 2/);
  assert.match(p.emailHint, /found in your mail/);
  assert.match(phrases({}).emailHint, /mail from your teachers/);
});

test('the opportunity gate reasons are reworded for the other role only', () => {
  const reasons = ['Courses at risk: CS 101', '2 course(s) not audited yet', 'No courses to protect', 'Academics look stable',
    'Academics are not settled yet and there is no deadline pressure, so wait',
    'Grades come first while a course is at risk, and this is a big time commitment'];
  const shown = reasons.map((r) => roleReason(r, as('other')));
  assert.doesNotMatch(shown.join(' '), /course|grades|academ/i);
  assert.equal(shown[0], 'At risk: CS 101');
  assert.deepEqual(reasons.map((r) => roleReason(r, {})), reasons);
});

test('the first question avoids words the other role never sees', () => {
  assert.doesNotMatch(ROLE_CHOICES.map((c) => `${c.label} ${c.hint}`).join(), /course|exam|absence|semester|instructor|lecture|universit/i);
});

test('a student and an instructor are offered every kind, the fitting ones first; other only projects and areas', () => {
  const values = (role) => kindsFor(as(role)).map((o) => o.value);
  assert.deepEqual(values('student').slice(0, 2), ['lecture', 'lab']);
  assert.deepEqual(values('instructor').slice(0, 3), ['teaching', 'project', 'area']);
  assert.deepEqual(values('other'), ['project', 'area']);
  for (const role of ['student', 'instructor']) assert.equal(new Set(values(role)).size, 5);
  // A course left from another role keeps its kind in the edit dialog.
  assert.deepEqual(kindsFor(as('other'), 'lecture').map((o) => o.value), ['project', 'area', 'lecture']);
  assert.doesNotMatch(kindsFor(as('other'), 'lecture').map((o) => o.label).join(), /course|lecture|instructor/i);
});

test('study and work kinds', () => {
  assert.deepEqual(['lecture', 'lab', '', undefined, 'teaching', 'project'].map(isStudyKind), [true, true, true, true, false, false]);
  assert.deepEqual(['project', 'area', 'teaching'].map(isWorkKind), [true, true, false]);
});

test('presets and steps per role', () => {
  assert.deepEqual(presetFor('student'), { hidden_pages: [], modules: {} });
  assert.deepEqual(presetFor('instructor'), { hidden_pages: ['triage', 'study'], modules: { research: true } });
  assert.deepEqual(presetFor('other'), { hidden_pages: ['triage', 'study'], modules: {} });
  assert.deepEqual(stepsFor('student'), ['welcome', 'week', 'courses', 'timetable', 'exams', 'modules', 'connections']);
  assert.deepEqual(stepsFor('instructor'), ['welcome', 'week', 'term', 'teaching', 'timetable', 'modules', 'connections']);
  assert.deepEqual(stepsFor('other'), ['welcome', 'week', 'projects', 'routines', 'modules', 'connections']);
});

test('changing the role switches modules on, never off', () => {
  const patch = rolePatch({ modules: { club: true } }, 'instructor');
  assert.deepEqual(patch, { role: 'instructor', hidden_pages: ['triage', 'study'], modules: { club: true, career: false, research: true, prayer: false, work: false } });
  assert.equal(rolePatch({ modules: { research: true } }, 'other').modules.research, true);
});

test('hidden pages: only the hideable ones, and Today, Calendar, Tasks and Settings always show', () => {
  const settings = { hidden_pages: ['study', 'today', 'tasks', 'calendar', 'settings'] };
  assert.equal(pageHidden('study', settings), true);
  assert.equal(routeVisible('study', settings), false);
  for (const name of ['today', 'tasks', 'calendar', 'settings', 'triage']) assert.equal(routeVisible(name, settings), true, name);
  assert.equal(routeVisible('club', { hidden_pages: [] }), false);
});

test('task and event types per role keep the one already set', () => {
  const options = ['study', 'assignment', 'exam_prep', 'grading', 'other'].map((value) => ({ value, label: value }));
  const names = (list) => list.map((o) => o.value);
  assert.deepEqual(names(taskKinds(options, {})), ['study', 'assignment', 'exam_prep', 'other']);
  assert.deepEqual(names(taskKinds(options, as('instructor'))), names(options));
  assert.deepEqual(names(taskKinds(options, as('other'))), ['other']);
  assert.deepEqual(names(taskKinds(options, as('other'), 'exam_prep')), ['exam_prep', 'other']);
  assert.deepEqual([defaultTaskKind({}), defaultTaskKind(as('other'))], ['study', 'other']);

  const events = [{ value: 'lecture' }, { value: 'work', label: 'Work' }, { value: 'office_hours' }];
  assert.deepEqual(names(eventKinds(events, {})), ['lecture', 'work']);
  assert.deepEqual(names(eventKinds(events, as('instructor'))), names(events));
  assert.deepEqual(eventKinds(events, as('other')), [{ value: 'work', label: 'Work' }]);
});

test('student phrases in score reasons are reworded for the other roles', () => {
  assert.equal(roleReason('Graded work', {}), 'Graded work');
  assert.equal(roleReason('Graded work', as('other')), 'Important work');
  assert.equal(roleReason('5 · Threatens passing or eligibility', as('instructor')), '5 · Serious consequences');
  assert.equal(roleReason('Today is demanding. Optional work is paused.', as('other')), 'Today is demanding. Optional work is paused.');
  assert.equal(roleReason('Due today', as('other')), 'Due today');
  const nudge = 'Weekly target: 0 of 5-8 academic blocks so far';
  assert.equal(roleReason(nudge, as('other')), 'Weekly target: 0 of 5-8 work blocks so far');
  assert.equal(roleReason(nudge, {}), nudge);
});

test('the "Start here" list drops study items and relabels the rest, without touching the stored items', () => {
  const items = ['lecture_times', 'deadlines', 'dn_absences', 'grades', 'sleep_focus', 'club_people']
    .map((key) => ({ key, label: `old ${key}`, link: '#/triage', done: false }));
  assert.equal(onboardingFor(items, {}), items);
  const shown = onboardingFor(items, as('other'), { hasContainers: true, club: false });
  assert.deepEqual(shown.map((i) => i.key), ['lecture_times', 'deadlines', 'sleep_focus']);
  assert.equal(shown[0].done, true);
  assert.equal(shown[1].link, '#/tasks');
  assert.equal(shown[0].source, items[0]);
  assert.equal(items[0].label, 'old lecture_times');
  assert.doesNotMatch(shown.map((i) => i.label).join(), /course|lecture|absence|exam/i);
});

const Q = ['q1', 'q2', 'q3', 'q4', 'q5', 'q6', 'q7', 'q8'].map((key) => ({ key, text: key, hint: 'Anything promised to a supervisor.' }));
const keys = (qs) => qs.map((q) => q.key).join(' ');
const on = (role, ...names) => ({ role, modules: Object.fromEntries(names.map((n) => [n, true])) });

test('weekly review: a student reads the questions as written, without the sections switched off', () => {
  assert.equal(keys(reviewQuestions(Q, on('student'))), 'q1 q2 q3 q6 q7 q8');
  assert.deepEqual(reviewQuestions(Q, on('student', 'research', 'club')), Q);
  assert.equal(keys(reviewQuestions(Q, on('student'), { q4: 'Data due' })), 'q1 q2 q3 q4 q6 q7 q8');
});

test('weekly review: other roles are asked about research and club only with the module on, or if already answered', () => {
  for (const role of ['instructor', 'other']) {
    assert.equal(keys(reviewQuestions(Q, on(role))), 'q1 q2 q3 q6 q7 q8');
    assert.equal(keys(reviewQuestions(Q, on(role, 'research'))), 'q1 q2 q3 q4 q6 q7 q8');
    assert.equal(keys(reviewQuestions(Q, on(role, 'club'))), 'q1 q2 q3 q5 q6 q7 q8');
    assert.equal(keys(reviewQuestions(Q, on(role), { q5: 'Book the room', q4: '  ' })), 'q1 q2 q3 q5 q6 q7 q8');
    assert.doesNotMatch(reviewQuestions(Q, on(role, 'research')).find((q) => q.key === 'q4').hint, /supervisor/);
  }
});

test('the commitment lane names only the modules that are on', () => {
  const both = { empty: 'No research or club task is waiting.', urgent: 'No urgent research or club item today.' };
  assert.deepEqual(commitmentWords(on('student', 'research', 'club')), both);
  assert.equal(commitmentWords(on('student', 'research')).empty, 'No research task is waiting.');
  assert.deepEqual(commitmentWords(on('instructor', 'research', 'club')), both);
  assert.equal(commitmentWords(on('instructor', 'research')).empty, 'No research task is waiting.');
  assert.equal(commitmentWords(on('other', 'club')).urgent, 'No urgent club item today.');
  assert.deepEqual(commitmentWords(on('other')), { empty: 'No commitment is waiting.', urgent: 'No urgent commitment today.' });
});

test("today's three: other roles number the lanes shown and promise no commitment without that lane", () => {
  const two = [{ key: 'academic', num: 1 }, { key: 'optional', num: 3 }];
  const three = [two[0], { key: 'commitment', num: 2 }, two[1]];
  const student = todayThree(on('student'), two);
  assert.deepEqual(student.lanes.map((l) => l.num), [1, 2]);
  assert.equal(student.title, "Today's priorities");
  assert.equal(student.hint, 'Academics first, then something optional if there is room.');
  assert.equal(todayThree(on('student', 'club'), three).hint,
    'At most three. Academics first, then one commitment, then something optional if there is room.');
  const other = todayThree(on('other'), two);
  assert.deepEqual(other.lanes.map((l) => l.num), [1, 2]);
  assert.equal(other.title, "Today's priorities");
  assert.equal(other.hint, 'Work first, then something optional if there is room.');
  assert.equal(other.done, "Today's priorities are done. You can stop here.");
  const teaching = todayThree(on('instructor', 'research'), three);
  assert.equal(teaching.title, "Today's three");
  assert.match(teaching.hint, /^At most three\. Teaching first, then one commitment/);
});

test('task filter chips: other roles lose the sections switched off, unless tasks or the filter use them', () => {
  const cats = ['academic', 'research', 'club', 'career', 'personal'].map((value) => ({ value }));
  const shown = (...args) => filterChips(cats, ...args).map((c) => c.value).join(' ');
  assert.equal(shown(on('student'), [], []), 'academic personal');
  assert.equal(shown(on('student', 'club'), [{ category: 'career' }], []), 'academic club career personal');
  assert.equal(shown(on('other'), [], []), 'academic personal');
  assert.equal(shown(on('other', 'career'), [{ category: 'club' }], []), 'academic club career personal');
  assert.equal(shown(on('instructor'), [], ['research']), 'academic research personal');
});

test('other is not offered the Assignment task type or reminder row, unless a task already has it', () => {
  const kinds = [{ value: 'assignment' }, { value: 'admin' }];
  assert.deepEqual(taskKinds(kinds, as('other')).map((o) => o.value), ['admin']);
  assert.equal(taskKinds(kinds, as('other'), 'assignment').length, 2);
  assert.equal(taskKinds(kinds, as('student')).length, 2);
  const rows = (role) => ['exam', 'quiz', 'assignment', 'lecture', 'default'].filter((k) => leadShown(k, as(role))).join(' ');
  assert.equal(rows('other'), 'lecture default');
  assert.equal(rows('student'), 'exam quiz assignment lecture default');
  assert.equal(rows('instructor'), rows('student'));
});

test('settings sections: other has a Schedule, and Moodle only when an address is already set', () => {
  const sections = [{ id: 'general', label: 'General' }, { id: 'term', label: 'Term' }, { id: 'moodle', label: 'Moodle' }];
  const shown = (s) => settingsSections(sections, s).map((x) => x.label).join(' ');
  assert.equal(shown(as('student')), 'General Term Moodle');
  assert.equal(shown(as('instructor')), 'General Term Moodle');
  assert.equal(shown(as('other')), 'General Schedule');
  assert.equal(shown({ role: 'other', moodle_url: 'https://moodle.example.org' }), 'General Schedule Moodle');
});

test('settings sections: the meals section names prayer only when prayer times are in use', () => {
  const sections = [{ id: 'meals', label: 'Meals and prayer' }];
  const label = (s) => settingsSections(sections, s)[0].label;
  assert.equal(label(as('student')), 'Meals');
  assert.equal(label(on('student', 'prayer')), 'Meals and prayer');
  assert.equal(label({ prayer_blocks: true }), 'Meals and prayer');
});

test('other reads no term, assignment or Moodle in the alerts and schedule text', () => {
  const p = phrases(as('other'));
  assert.doesNotMatch([p.termEndLabel, p.notificationNote, p.alertsEmpty].join(' '), /term|assignment|moodle/i);
  assert.equal(phrases({}).termEndLabel, 'Term ends');
});

test('setup step 1 is neutral until a role is picked; then it reads as before', () => {
  const unpicked = welcomeText(null);
  const shownText = [unpicked.lead, unpicked.nameHint, unpicked.orgLabel, unpicked.orgPlaceholder, ...Object.values(unpicked.programme)].join(' ');
  assert.doesNotMatch(shownText, /stud|instructor|universit|programme|teach|course/i);
  const student = welcomeText('student');
  assert.equal(student.lead, 'Compass is a calm planner for your studies. It keeps your data on this computer. Three small questions to begin, all optional.');
  assert.equal(student.nameHint, 'Used to sign emails you draft to instructors.');
  assert.deepEqual([student.orgLabel, student.orgPlaceholder], ['University', 'Your university']);
  assert.deepEqual(student.programme, { label: 'Programme', placeholder: 'For example, Year 2 Computer Science', hint: 'Year and subject, if you like.' });
  assert.equal(welcomeText('instructor').programme.label, 'Department or title');
  assert.equal(welcomeText('other').programme, null);
});

test('the calendar import hint names no course site or Moodle for the other role', () => {
  assert.match(phrases({ role: 'other' }).importHint, /calendar app/);
  assert.doesNotMatch(phrases({ role: 'other' }).importHint, /course|Moodle|code/i);
  for (const role of ['student', 'instructor']) assert.match(phrases({ role }).importHint, /Moodle/);
});

test('a course with no title of its own is named once', () => {
  assert.equal(courseName({ code: 'CS 101', title: 'CS 101' }), 'CS 101');
  assert.equal(courseName({ code: 'CS 101', title: ' cs 101 ' }), 'CS 101');
  assert.equal(courseName({ code: 'CS 101', title: '' }), 'CS 101');
  assert.equal(courseName({ code: 'CS 101', title: 'Programming' }), 'CS 101 · Programming');
  assert.equal(courseName({ code: 'CS 101', title: 'Programming' }, ' '), 'CS 101 Programming');
  assert.equal(ownTitle({ code: 'CS 101', title: 'CS 101' }), '');
});
