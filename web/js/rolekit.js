// rolekit.js: what the `role` setting changes. A role chooses wording, visible pages and setup questions; it never
// forbids anything (container kind chooses behaviour). Pure functions, no DOM.

import { modulesOf, moduleOn, categoryVisible, prayerShown } from './modulekit.js';

export const ROLES = ['student', 'instructor', 'other'];

/** The first setup question. The hints stay clear of the words the "other" role never sees. */
export const ROLE_CHOICES = [
  { value: 'student', label: 'Studying', hint: 'I am a student.' },
  { value: 'instructor', label: 'Teaching', hint: 'I teach, and may do research too.' },
  { value: 'other', label: 'Something else', hint: 'Work, projects or everyday life.' },
];

export function roleOf(settings) {
  const role = settings && settings.role;
  return ROLES.includes(role) ? role : 'student';
}

const WORDS = {
  student: { page: 'Courses', container: 'course', containers: 'courses', addContainer: 'Add course', mainWork: 'Academic', classes: 'classes' },
  instructor: { page: 'Teaching', container: 'course', containers: 'courses', addContainer: 'Add course', mainWork: 'Teaching', classes: 'classes' },
  other: { page: 'Projects', container: 'project', containers: 'projects', addContainer: 'Add project', mainWork: 'Work', classes: 'sessions' },
};

export function words(settings) {
  return WORDS[roleOf(settings)];
}

export const capital = (text) => String(text).charAt(0).toUpperCase() + String(text).slice(1);

// Whole sentences of Settings, Focus and Career that cannot be built from words(). The other roles start from the
// student text and replace what does not fit them.
const STUDENT_PHRASES = {
  countsAs: 'Counts as academic time.',
  minimumLogged: 'An academic session of 20+ minutes is logged.',
  minimumHint: 'A logged academic session of 20+ minutes covers the minimum day.',
  minimumDay: 'One 25-minute academic session is enough for a minimum day.',
  comesFirst: 'University comes first. Nothing here is added to your plan unless you press the button for it.',
  goalsSubtitle: 'Certifications, courses or programmes. You pick when you are ready.',
  goalsEmpty: 'Add a certification, course or programme you are thinking about. Compass helps you decide without adding anything to your plan.',
  goalExample: 'e.g. A language exam, a cloud certificate, a summer programme',
  workCheck: 'My coursework is under control.',
  gateSubtitle: 'Check a new offer against your academics before you say yes.',
  gateIntro: 'New offers are optional until your grades recover. The gate looks at deadlines, hours, academic risk and how well the offer fits your goals.',
  clashExample: 'e.g. Midterm week, a family visit',
  courseKind: 'Course',
  demanding: 'university is demanding',
  nameHint: 'Signs the emails you draft to instructors.',
  orgLabel: 'University',
  orgExample: 'Your university',
  programmeLabel: 'Programme',
  programmeExample: 'e.g. Year 2 Computer Science',
  idLabel: 'Student ID',
  classDaysLabel: 'Class days',
  classDaysHint: 'Days you have classes.',
  alertsEmpty: 'None yet. Exam alerts and new deadlines from Moodle will be listed here.',
  notificationNote: null, // alertskit's own text
  emailHint: 'Exams and quizzes found in mail from your teachers are added as "not confirmed", with the sentence they came from. Anything less certain waits for you on Today.',
  mailAccount: 'university account',
  moodleSite: 'your university\'s Moodle',
  importHint: 'From a course site or calendar app (in Moodle: Calendar, then Export calendar). Items are matched to courses by code; re-importing updates them.',
  moodleExample: 'https://moodle.your-university.edu',
  folderExample: 'C:\\Users\\you\\Documents\\University',
  termSection: 'Term',
  termEndLabel: 'Term ends',
};

const NOT_STUDYING = 'New offers are optional. The gate looks at deadlines, hours, what is at risk and how well the offer fits your goals.';

const PHRASES = {
  student: STUDENT_PHRASES,
  instructor: {
    ...STUDENT_PHRASES,
    countsAs: 'Counts as teaching time.',
    minimumLogged: 'A teaching session of 20+ minutes is logged.',
    minimumHint: 'A logged teaching session of 20+ minutes covers the minimum day.',
    minimumDay: 'One 25-minute teaching session is enough for a minimum day.',
    comesFirst: 'Teaching comes first. Nothing here is added to your plan unless you press the button for it.',
    workCheck: 'My teaching is under control.',
    gateSubtitle: 'Check a new offer against your teaching before you say yes.',
    gateIntro: NOT_STUDYING,
    demanding: 'teaching is demanding',
    nameHint: 'Signs the emails you draft.',
    programmeLabel: 'Department or title',
    programmeExample: 'e.g. Assistant Professor, Computer Science',
    idLabel: 'ID number',
    emailHint: 'Exams and quizzes found in your mail are added as "not confirmed", with the sentence they came from. Anything less certain waits for you on Today.',
  },
  other: {
    ...STUDENT_PHRASES,
    countsAs: 'Counts as work time.',
    minimumLogged: 'A work session of 20+ minutes is logged.',
    minimumHint: 'A logged work session of 20+ minutes covers the minimum day.',
    minimumDay: 'One 25-minute work session is enough for a minimum day.',
    comesFirst: 'Work comes first. Nothing here is added to your plan unless you press the button for it.',
    goalsSubtitle: 'Certifications, classes or programmes. You pick when you are ready.',
    goalsEmpty: 'Add a certification, class or programme you are thinking about. Compass helps you decide without adding anything to your plan.',
    goalExample: 'e.g. A language level, a cloud certificate, a summer programme',
    workCheck: 'My work is under control.',
    gateSubtitle: 'Check a new offer against your work before you say yes.',
    gateIntro: NOT_STUDYING,
    clashExample: 'e.g. A product launch, a family visit',
    courseKind: 'Class',
    demanding: 'work is demanding',
    nameHint: 'Signs the emails you draft.',
    orgLabel: 'Organisation',
    orgExample: 'Your organisation',
    programmeLabel: 'Role or title',
    programmeExample: 'e.g. Project manager',
    idLabel: 'ID number',
    classDaysLabel: 'Session days',
    classDaysHint: 'Days with regular sessions.',
    alertsEmpty: 'None yet. Alerts will be listed here.',
    notificationNote: 'Compass shows these from the background, even when no browser tab is open. Nothing is shown while you sleep; it waits until you wake.',
    termSection: 'Schedule',
    termEndLabel: 'Sessions end',
    emailHint: 'What the reader finds is added as "not confirmed", with the sentence it came from. Anything less certain waits for you on Today.',
    mailAccount: 'mail account',
    moodleSite: 'your Moodle',
    importHint: 'From your calendar app. Items that name a project\'s short name are matched to it; re-importing updates them.',
    moodleExample: 'https://moodle.example.org',
    folderExample: 'C:\\Users\\you\\Documents\\Work',
  },
};

export function phrases(settings) {
  return PHRASES[roleOf(settings)];
}

/** The sidebar group that holds the Courses / Teaching / Projects page. */
export function groupName(settings) {
  return roleOf(settings) === 'student' ? 'Academics' : words(settings).mainWork;
}

// ---------------------------------------------------------------- what follows the modules

const REVIEW_MODULE = { q4: 'research', q5: 'club' };

/** The weekly review questions for a role. A question about a module that is off stays only if it has an answer. */
export function reviewQuestions(questions, settings, answers = {}) {
  const { containers, mainWork } = words(settings);
  const changed = roleOf(settings) === 'student' ? {} : {
    q1: { text: `Which of your ${containers} need attention?`, hint: 'Name them, and what each one needs this week.' },
    q2: { text: 'Were deadlines and promises addressed?', hint: 'What is settled, and what still needs an email or a conversation?' },
    q3: { text: `What are the top 3 ${mainWork.toLowerCase()} tasks for next week?`, hint: 'Three is enough. Put the most important first.' },
    q4: { hint: 'Anything promised to someone else or the team.' },
    q7: { text: 'Did I make progress without sacrificing sleep or essential work?', hint: 'An honest yes or no is plenty.' },
  };
  return questions
    .filter((q) => !REVIEW_MODULE[q.key] || moduleOn(settings, REVIEW_MODULE[q.key]) || String(answers[q.key] || '').trim())
    .map((q) => ({ ...q, ...changed[q.key] }));
}

/** What Today says when the commitment lane or the minimum day's commitment has nothing. */
export function commitmentWords(settings) {
  const on = ['research', 'club'].filter((name) => moduleOn(settings, name)).join(' or ');
  return on
    ? { empty: `No ${on} task is waiting.`, urgent: `No urgent ${on} item today.` }
    : { empty: 'No commitment is waiting.', urgent: 'No urgent commitment today.' };
}

/** The heading of Today's priority slots and the lanes under it, numbered 1, 2, ... */
export function todayThree(settings, lanes) {
  const student = roleOf(settings) === 'student';
  const first = student ? 'Academics' : words(settings).mainWork;
  const two = !lanes.some((l) => l.key === 'commitment');
  return {
    lanes: lanes.map((l, i) => ({ ...l, num: i + 1 })),
    title: two ? "Today's priorities" : "Today's three",
    hint: two ? `${first} first, then something optional if there is room.`
      : `At most three. ${first} first, then one commitment, then something optional if there is room.`,
    done: `${two ? "Today's priorities" : "Today's three"} are done. You can stop here.`,
  };
}

/** The area filters of Tasks. A section that is off is left out, unless a task or the saved filter uses it. */
export function filterChips(options, settings, tasks, selected) {
  return options.filter((o) => categoryVisible(o.value, settings) || selected.includes(o.value) || tasks.some((t) => t.category === o.value));
}

// ---------------------------------------------------------------- Settings rows

/** The Settings sections of a role. Other keeps Moodle only when an address is set, so it can still be disconnected. */
export function settingsSections(sections, settings) {
  return sections.filter((s) => s.id !== 'moodle' || roleOf(settings) !== 'other' || !!settings.moodle_url)
    .map((s) => (s.id === 'term' ? { ...s, label: phrases(settings).termSection } : s))
    .map((s) => (s.id === 'meals' && !prayerShown(settings) ? { ...s, label: 'Meals' } : s));
}

/** Whether a reminder-lead row is offered: other adds no exams, quizzes or assignments. */
export const leadShown = (key, settings) => roleOf(settings) !== 'other' || !['exam', 'quiz', 'assignment'].includes(key);

// ---------------------------------------------------------------- container kinds

export const isStudyKind = (kind) => ['lecture', 'lab'].includes(kind || 'lecture');
export const isWorkKind = (kind) => kind === 'project' || kind === 'area';

const KIND_LABELS = { lecture: 'Lecture course', lab: 'Lab course', teaching: 'Course I teach', project: 'Project', area: 'Ongoing area' };
const OTHER_KIND_LABELS = { lecture: 'Class I attend', lab: 'Lab I attend', teaching: 'Class I teach' };
const KIND_ORDER = {
  student: ['lecture', 'lab', 'teaching', 'project', 'area'],
  instructor: ['teaching', 'project', 'area', 'lecture', 'lab'],
  other: ['project', 'area', 'lecture', 'lab', 'teaching'],
};

/** The container kinds offered, the ones that suit the role first. `keep` is the kind a container already has. */
export function kindsFor(settings, keep = null) {
  const role = roleOf(settings);
  return KIND_ORDER[role].filter((value) => role !== 'other' || isWorkKind(value) || value === keep).map((value) => ({ value, label: (role === 'other' && OTHER_KIND_LABELS[value]) || KIND_LABELS[value] }));
}

// ---------------------------------------------------------------- presets and setup

const PRESETS = {
  student: { hidden_pages: [], modules: {} },
  instructor: { hidden_pages: ['triage', 'study'], modules: { research: true } },
  other: { hidden_pages: ['triage', 'study'], modules: {} },
};

export function presetFor(role) {
  const preset = PRESETS[role] || PRESETS.student;
  return { hidden_pages: [...preset.hidden_pages], modules: { ...preset.modules } };
}

/** The settings to save when the role changes and its page preset is wanted. Modules are only switched on. */
export function rolePatch(settings, role) {
  const preset = presetFor(role);
  return { role, hidden_pages: preset.hidden_pages, modules: { ...modulesOf(settings), ...preset.modules } };
}

const STEPS = {
  student: ['welcome', 'week', 'courses', 'timetable', 'exams', 'modules', 'connections'],
  instructor: ['welcome', 'week', 'term', 'teaching', 'timetable', 'modules', 'connections'],
  other: ['welcome', 'week', 'projects', 'routines', 'modules', 'connections'],
};

export function stepsFor(role) {
  return [...(STEPS[role] || STEPS.student)];
}

// ---------------------------------------------------------------- setup, first screen

const PLAIN_LEAD = 'Compass is a calm planner that keeps your data on this computer. A few small questions to begin, all optional.';
const WELCOME = {
  none: {
    lead: PLAIN_LEAD, nameHint: 'Used to sign messages you draft.', orgLabel: 'Organisation', orgPlaceholder: 'If you like',
    programme: { label: 'Role or title', placeholder: '', hint: 'If you like.' },
  },
  student: {
    lead: 'Compass is a calm planner for your studies. It keeps your data on this computer. Three small questions to begin, all optional.',
    nameHint: 'Used to sign emails you draft to instructors.', orgLabel: 'University', orgPlaceholder: 'Your university',
    programme: { label: 'Programme', placeholder: 'For example, Year 2 Computer Science', hint: 'Year and subject, if you like.' },
  },
  instructor: {
    lead: PLAIN_LEAD, nameHint: 'Used to sign emails you draft.', orgLabel: 'University', orgPlaceholder: 'Your university',
    programme: { label: 'Department or title', placeholder: 'For example, Assistant Professor, Computer Science', hint: 'If you like.' },
  },
  other: {
    lead: PLAIN_LEAD, nameHint: 'Used to sign messages you draft.', orgLabel: 'Organisation', orgPlaceholder: 'Where you work, if anywhere',
    programme: null,
  },
};

/** The words around the first setup question; `role` is null until one is picked. */
export const welcomeText = (role) => WELCOME[role] || WELCOME.none;

// ---------------------------------------------------------------- option lists

const HIDDEN_TASK_KINDS = {
  student: ['exam_setting', 'grading'],
  instructor: [],
  other: ['study', 'assignment', 'exam_prep', 'lab_report', 'exam_setting', 'grading'],
};

/** The task types offered to a role. `keep` is the type a task already has, which stays on the list. */
export function taskKinds(options, settings, keep = null) {
  const hidden = HIDDEN_TASK_KINDS[roleOf(settings)];
  return options.filter((o) => o.value === keep || !hidden.includes(o.value));
}

export const defaultTaskKind = (settings) => (roleOf(settings) === 'student' ? 'study' : 'other');

const HIDDEN_EVENT_KINDS = {
  student: ['teaching', 'office_hours'],
  instructor: [],
  other: ['lecture', 'lab', 'exam', 'course', 'teaching', 'office_hours'],
};

export function eventKinds(options, settings, keep = null) {
  const role = roleOf(settings);
  return options.filter((o) => o.value === keep || !HIDDEN_EVENT_KINDS[role].includes(o.value))
    .map((o) => (role === 'other' && o.value === 'work' ? { value: 'work', label: 'Work' } : o));
}

// ---------------------------------------------------------------- text written for students

const REASONS = { 'Threatens passing or eligibility': 'Serious consequences', 'Graded work': 'Important work' };

/** The server's opportunity-gate reasons, reworded for the "other" role. */
const OTHER_GATE = [
  [/^Courses at risk: /, 'At risk: '],
  [/course\(s\) not audited yet$/, 'class(es) not audited yet'],
  [/^Grades come first while a course is at risk/, 'Current work comes first while something is at risk'],
  [/^Academics are not settled yet/, 'Things are not settled yet'],
  [/^Academics look stable$/, 'Things look stable'],
  [/^No courses to protect$/, 'Nothing at risk to protect'],
];

/** The label of an "If it slips" choice (or the same phrase inside a score's or the gate's reasons). */
export function roleReason(text, settings) {
  if (roleOf(settings) === 'student') return text;
  if (roleOf(settings) === 'other') {
    const gate = OTHER_GATE.find(([pattern]) => pattern.test(text));
    if (gate) return text.replace(gate[0], gate[1]);
  }
  // The weekly-target nudge names the main-work category by its student name.
  if (text.startsWith('Weekly target:')) return text.replace('academic blocks', `${words(settings).mainWork.toLowerCase()} blocks`);
  const hit = Object.keys(REASONS).find((k) => text.endsWith(k));
  return hit ? text.slice(0, text.length - hit.length) + REASONS[hit] : text;
}

/** Items of Today's "Start here" card that only make sense for someone taking courses. */
const STUDY_ITEMS = ['dn_absences', 'grades'];
const ITEM_TEXT = {
  instructor: {
    lecture_times: ['Add the courses you teach and their class times', '#/courses'],
    deadlines: ['Add the dates your students sit or submit work', '#/courses'],
  },
  other: {
    lecture_times: ['Add your projects and regular sessions', '#/courses'],
    deadlines: ['Add a task with a due date', '#/tasks'],
  },
};

/**
 * The checklist as a role sees it. The stored items are left alone (saving a relabelled copy would stick), so the
 * result is for showing only. `hasContainers` ticks the first item, which the server only ticks for lecture times.
 */
export function onboardingFor(items, settings, { hasContainers = false, club = true } = {}) {
  const role = roleOf(settings);
  if (role === 'student') return items;
  return items.filter((i) => !STUDY_ITEMS.includes(i.key) && (i.key !== 'club_people' || club)).map((i) => {
    const text = ITEM_TEXT[role][i.key];
    if (!text) return i;
    const found = i.key === 'lecture_times' && hasContainers;
    return { ...i, label: text[0], link: text[1], auto: i.auto || found, done: i.done || found, source: i };
  });
}

/** A course's title when it says more than its code does: a course saved without one carries the code as its title. */
export function ownTitle(c) {
  const title = String((c && c.title) || '').trim();
  return title.toLowerCase() === String((c && c.code) || '').trim().toLowerCase() ? '' : title;
}

/** "CS 101 · Programming", or the code alone. */
export function courseName(c, sep = ' · ') {
  return [c.code, ownTitle(c)].filter(Boolean).join(sep);
}
