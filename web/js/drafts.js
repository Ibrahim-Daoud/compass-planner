// drafts.js: plain-text templates that Compass only ever COPIES (it never sends anything):
// instructor emails, "study prompt" and "quiz me" prompts for Claude, delegation messages.
// Pure functions (no DOM, no fetch) so they are unit-tested. Views pass in plain data.

import { ownTitle } from './rolekit.js';

/** "Sat 24 Oct" from YYYY-MM-DD or YYYY-MM-DDTHH:MM, without needing the dates module. */
export function shortDate(s) {
  if (!s || typeof s !== 'string' || s.length < 10) return '';
  const [y, m, d] = s.slice(0, 10).split('-').map(Number);
  if (!y || !m || !d) return '';
  const dt = new Date(Date.UTC(y, m - 1, d));
  const dow = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'][dt.getUTCDay()];
  const mon = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'][m - 1];
  return `${dow} ${d} ${mon}`;
}

/** "Sat 24 Oct, 09:00" (time only when the string has one, and is not the 23:59 default). */
export function whenText(s) {
  const date = shortDate(s);
  if (!date) return '';
  const time = s.length >= 16 ? s.slice(11, 16) : '';
  return time && time !== '23:59' ? `${date}, ${time}` : date;
}

export function salutation(course) {
  const name = String((course && course.instructor) || '').trim();
  if (!name) return 'Dear Professor,';
  const parts = name.split(/\s+/);
  return course.kind === 'lab' ? `Dear ${name},` : `Dear Dr. ${parts[parts.length - 1]},`;
}

/**
 * Email to an instructor. kind: 'dn' | 'missed' | 'standing'. item = the missed assessment (for 'missed').
 * profile = { name, student_id } (the same object Triage keeps under compass.profile).
 */
export function draftEmail(course, kind, item, profile = {}) {
  const c = course || {};
  const name = (profile.name || '').trim() || '[Your name]';
  const sid = (profile.student_id || '').trim();
  const idPart = sid ? ` (ID ${sid})` : '';
  const crn = c.crn ? ` (CRN ${c.crn})` : '';
  const sign = ['', 'Thank you for your time.', '', 'Best regards,', name, sid ? `ID ${sid}` : null].filter((x) => x !== null);
  const who = `${c.code || 'your course'} ${ownTitle(c)}`.trim();
  if (kind === 'dn') {
    const n = Number(c.dn_warnings) || 0;
    return [
      `Subject: ${c.code} attendance, ${name}`,
      '',
      salutation(c),
      '',
      `I hope you are well. I'm ${name}${idPart}, a student in ${who}${crn}.`,
      `I received ${n > 1 ? `${n} attendance warnings` : 'an attendance warning'}, and I want to make sure I stay within the limit for the rest of the term.`,
      'Could you confirm how many absences are recorded for me, and whether any of them can be reviewed? I can share documentation for any excused absences.',
      'I am attending every remaining class.',
      ...sign,
    ].join('\n');
  }
  if (kind === 'missed') {
    const what = item ? `${item.title}${item.due ? ` (due ${shortDate(item.due)})` : ''}` : 'a recent assessment';
    return [
      `Subject: ${c.code}, missed ${item ? item.title : 'assessment'}`,
      '',
      salutation(c),
      '',
      `I'm ${name}${idPart}, a student in ${who}${crn}.`,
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
    `I'm ${name}${idPart}, a student in ${who}${crn}.`,
    'I want to make sure I am on track in your course. Could you let me know my current standing, and anything I should focus on before the next assessment?',
    ...sign,
  ].join('\n');
}

const EXAMS = new Set(['exam', 'midterm', 'final']);
export const isExamType = (type) => EXAMS.has(type);

/**
 * A prompt to paste into Claude when starting to study a course.
 * next = the next upcoming assessment (or null); topics = free text; files = names of material in the folder.
 */
export function studyPrompt({ course, next = null, topics = '', files = [], minutesPerDay = 120 } = {}) {
  const c = course || {};
  const lines = [
    `I'm a university student. Help me study ${c.code || 'my course'}${ownTitle(c) ? `, ${c.title}` : ''}${c.instructor ? ` (instructor: ${c.instructor})` : ''}.`,
  ];
  if (next) {
    const w = next.weight != null && next.weight !== '' ? `, worth ${next.weight}%` : '';
    lines.push(`My next assessment is "${next.title}" (${String(next.type || 'assessment').replace(/_/g, ' ')}) on ${whenText(next.due)}${w}.`);
  } else {
    lines.push('I do not have a dated assessment yet, so help me build steady understanding.');
  }
  if (c.standing && c.standing !== 'unknown') lines.push(`My standing is ${String(c.standing).replace(/_/g, ' ')}${c.standing_note ? ` (${c.standing_note})` : ''}.`);
  if (String(topics).trim()) lines.push(`Topics I want to cover: ${String(topics).trim()}`);
  if (files && files.length) lines.push(`Material I have: ${files.slice(0, 8).join('; ')}.`);
  lines.push(
    '',
    `Please: (1) ask me 3 short questions to find what I already know, (2) then give me a realistic plan in 25-minute blocks, at most ${minutesPerDay / 60} hours a day, with a break each time, (3) explain each idea simply first, then test me with one question at a time and wait for my answer.`,
    'Be encouraging and keep it calm. If I get something wrong, explain it and ask a similar question again later.',
  );
  return lines.join('\n');
}

/** "Quiz me" prompt for a course (and optionally a topic / study guide). */
export function quizPrompt({ course, topic = '', guide = '', count = 10 } = {}) {
  const c = course || {};
  const what = String(topic).trim() || (guide ? `the study guide "${guide}"` : 'the material we have covered so far');
  return [
    `Quiz me on ${what} for ${c.code || 'my course'}${ownTitle(c) ? ` (${c.title})` : ''}.`,
    `Ask one question at a time, ${count} in total, mixing short answers and small problems. Wait for my answer before continuing.`,
    'After each answer tell me if it was right, explain briefly why, and note anything I should revisit.',
    'At the end give me a score and a short list of weak spots. If I paste notes or the guide text below, base the questions on that.',
  ].join('\n');
}

/**
 * Message to hand a decision to someone. person = { name } or null; decision = a decisions row.
 * The ask is deliberately small and specific so the other person can say yes in one reply.
 */
export function delegationMessage({ decision, person = null, me = '' } = {}) {
  const d = decision || {};
  const to = person && person.name ? person.name.split(/\s+/)[0] : '[Name]';
  const lines = [
    `Hi ${to},`,
    '',
    `Could you take ${d.title ? `"${d.title}"` : 'this one'}${d.portfolio ? ` (${d.portfolio})` : ''} from me?`,
    d.next_step ? `The next step is: ${d.next_step}` : 'The next step is to decide how you would like to handle it and tell me in a line.',
    d.due ? `It needs an answer by ${shortDate(d.due)}.` : 'There is no hard deadline, but a reply this week would help.',
    d.notes ? `Context: ${d.notes}` : null,
    '',
    'You have my go-ahead to decide. Please send me a short written update when it is done, and only come back to me if it goes beyond what we agreed.',
    '',
    'Thank you,',
    me || '[Your name]',
  ].filter((x) => x !== null);
  return lines.join('\n');
}
