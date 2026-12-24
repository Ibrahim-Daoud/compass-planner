import { test } from 'node:test';
import assert from 'node:assert/strict';
import { draftEmail, salutation, studyPrompt, quizPrompt, delegationMessage, shortDate, whenText, isExamType } from '../../web/js/drafts.js';

const course = { code: 'SW 614', title: 'Thermal Systems', instructor: 'Sam Taylor', crn: '1001', kind: 'lecture', dn_warnings: 2 };

test('drafts: dates read plainly', () => {
  assert.equal(shortDate('2026-10-25'), 'Sun 25 Oct');
  assert.equal(whenText('2026-10-25T09:00'), 'Sun 25 Oct, 09:00');
  assert.equal(whenText('2026-10-25T23:59'), 'Sun 25 Oct');
  assert.equal(shortDate(''), '');
});

test('drafts: salutation by course kind and name', () => {
  assert.equal(salutation(course), 'Dear Dr. Taylor,');
  assert.equal(salutation({ kind: 'lab', instructor: 'Alex Kim' }), 'Dear Alex Kim,');
  assert.equal(salutation({ instructor: '' }), 'Dear Professor,');
});

test('drafts: DN, missed and standing emails', () => {
  const dn = draftEmail(course, 'dn', null, { name: 'Sam', student_id: '000000000' });
  assert.match(dn, /^Subject: SW 614 attendance, Sam/);
  assert.match(dn, /2 attendance warnings/);
  assert.match(dn, /ID 000000000/);
  const missed = draftEmail(course, 'missed', { title: 'Quiz 2', due: '2026-10-08T09:00' }, {});
  assert.match(missed, /missed Quiz 2 \(due Thu 8 Oct\)/);
  assert.match(missed, /\[Your name\]/);
  assert.match(draftEmail(course, 'standing', null, {}), /checking my standing/);
  assert.doesNotMatch(dn, /!/);
});

test('drafts: study and quiz prompts', () => {
  const p = studyPrompt({ course, next: { title: 'Midterm 1', type: 'midterm', due: '2026-10-25T09:00', weight: 25 }, topics: 'scheduling', files: ['a.html'] });
  assert.match(p, /SW 614, Thermal Systems/);
  assert.match(p, /"Midterm 1" \(midterm\) on Sun 25 Oct, 09:00, worth 25%/);
  assert.match(p, /Topics I want to cover: scheduling/);
  assert.match(studyPrompt({ course }), /do not have a dated assessment/);
  const q = quizPrompt({ course, topic: 'process states', count: 5 });
  assert.match(q, /Quiz me on process states for SW 614/);
  assert.match(q, /5 in total/);
  assert.match(quizPrompt({ course, guide: 'Part 5' }), /study guide "Part 5"/);
  assert.equal(isExamType('midterm'), true);
  assert.equal(isExamType('quiz'), false);
});

test('drafts: delegation message is small, specific and signed', () => {
  const m = delegationMessage({
    decision: { title: 'Venue for the Games evening', portfolio: 'Partnerships', next_step: 'Confirm the room', due: '2026-10-19' },
    person: { name: 'Priya Shah' }, me: 'Sam',
  });
  assert.match(m, /^Hi Priya,/);
  assert.match(m, /"Venue for the Games evening" \(Partnerships\)/);
  assert.match(m, /Confirm the room/);
  assert.match(m, /by Mon 19 Oct/);
  assert.match(m, /written update/);
  assert.match(m, /Sam$/);
  assert.match(delegationMessage({ decision: { title: 'X' } }), /^Hi \[Name\],/);
});
