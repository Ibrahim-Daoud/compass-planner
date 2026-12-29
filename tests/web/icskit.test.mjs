import { test } from 'node:test';
import assert from 'node:assert/strict';
import { coursesFromImport, importAdded, importHeadline, importNotes, suggestCourses, unmatchedText, wizardImportMessage } from '../../web/js/icskit.js';

const result = (over = {}) => ({ created: 0, updated: 0, skipped: 0, unmatched: [], ...over });

test('the headline counts new, updated and skipped items', () => {
  assert.equal(importHeadline(result({ created: 2, updated: 1, skipped: 3 })), 'Imported: 2 new, 1 updated, 3 skipped.');
  assert.equal(importHeadline({}), 'Imported: 0 new, 0 updated, 0 skipped.');
});

test('a plain import has no notes', () => {
  assert.deepEqual(importNotes(result({ created: 4 })), []);
});

test('items from a Compass export are named, not only counted as skipped', () => {
  assert.deepEqual(importNotes(result({ skipped: 1, own: 1 })), ['1 item came from a Compass export and was left out.']);
  assert.deepEqual(importNotes(result({ skipped: 5, own: 5 })), ['5 items came from a Compass export and were left out.']);
});

test('the setup message also says what matched no course', () => {
  const out = wizardImportMessage(result({ unmatched: [{ uid: 'a' }, { uid: 'b' }] }));
  assert.equal(out.tone, 'warn');
  assert.equal(out.text, 'Calendar imported: 0 items. 2 items matched no course and were not imported. '
    + 'Import the file again under Settings and pick a course for them.');
});

test('the setup message stays short when nothing was left out', () => {
  assert.deepEqual(wizardImportMessage(result({ created: 1 })), { text: 'Calendar imported: 1 item.', tone: 'success' });
});

test('cancelled events are named', () => {
  assert.deepEqual(importNotes(result({ cancelled: 1 })), ['1 cancelled event was left out.']);
  assert.deepEqual(importNotes(result({ cancelled: 2 })), ['2 cancelled events were left out.']);
});

test('repeating events are said to have come in as one date', () => {
  assert.deepEqual(importNotes(result({ repeating: 1 })), [
    '1 repeating event came in as a single date only. Add its other dates yourself.']);
  assert.deepEqual(importNotes(result({ repeating: 3, changed_instances: 2 })), [
    '3 repeating events came in as a single date only. Add their other dates yourself.',
    '2 changed dates of repeating events were not imported.']);
});

test('weekly classes added or already there are said, and are not a warning', () => {
  assert.deepEqual(importAdded(result({ created: 3 })), []);
  assert.deepEqual(importAdded(result({ classes: 1 })), ['1 class was added to your timetable.']);
  assert.deepEqual(importAdded(result({ classes: 2, classes_kept: 1 })), ['2 classes were added to your timetable.',
    '1 class already in your timetable was left as it is, even if the file has changed.']);
  assert.deepEqual(importAdded(result({ classes_kept: 2 })), [
    '2 classes already in your timetable were left as they are, even if the file has changed.']);
  assert.deepEqual(wizardImportMessage(result({ created: 2, classes: 2 })),
    { text: 'Calendar imported: 2 items. 2 classes were added to your timetable.', tone: 'success' });
});

test('what a repeating item did not bring in is said', () => {
  assert.deepEqual(importNotes(result({ past_repeats: 1 })), ['1 past date of repeating items was not imported.']);
  assert.deepEqual(importNotes(result({ past_repeats: 3 })), ['3 past dates of repeating items were not imported.']);
  assert.deepEqual(importNotes(result({ cancelled_kept: 1 })), [
    '1 date the calendar has since dropped is still in Compass: remove it yourself if you need to.']);
  assert.deepEqual(importNotes(result({ cancelled_kept: 2 })), [
    '2 dates the calendar has since dropped are still in Compass: remove them yourself if you need to.']);
  assert.deepEqual(importNotes(result({ old_single: 1 })), [
    '1 new class was also imported before as a single deadline. It is still there: delete it if you do not need it.']);
  assert.deepEqual(importNotes(result({ old_single: 2 })), [
    '2 new classes were also imported before as single deadlines. They are still there: delete them if you do not need them.']);
  assert.deepEqual(importNotes(result({ capped: 1 })), ['1 repeating series was too long to import completely.']);
  assert.deepEqual(importNotes(result({ capped: 2 })), ['2 repeating series were too long to import completely.']);
  assert.deepEqual(importNotes(result({ capped_classes: 1 })),
    ['1 class was over the limit of one import. Import the same file again to add it.']);
  assert.deepEqual(importNotes(result({ open_until: '2027-12-16' })), [
    'Repeating items with no end date were added up to 16 Dec 2027.']);
  assert.deepEqual(importNotes(result({ open_until: '' })), []);
});

test('times that could not be converted are pointed out', () => {
  assert.deepEqual(importNotes(result({ unknown_zone: 1 })), [
    '1 item is in a time zone the file does not describe. Its time was kept as written: check it.']);
  assert.deepEqual(importNotes(result({ unknown_zone: 2 })), [
    '2 items are in a time zone the file does not describe. Their times were kept as written: check them.']);
});

test('items that are already past are counted', () => {
  assert.deepEqual(importNotes(result({ past: 1 })), ['1 imported item is already past.']);
  assert.deepEqual(importNotes(result({ past: 4 })), ['4 imported items are already past.']);
});

test('courses the file names are suggested once each, with the code and a title', () => {
  const unmatched = ['LAW101 Contract Law - Lecture', 'LAW 101: Contract Law (Tutorial)', 'NURS-210 Clinical Practice',
    'Jurisprudence seminar'].map((summary) => ({ summary }));
  assert.deepEqual(suggestCourses(unmatched), [
    { code: 'LAW101', title: 'Contract Law' },
    { code: 'NURS-210', title: 'Clinical Practice' },
    { code: 'Jurisprudence', title: '' },
  ]);
});

test('a term before the code, or a section after it, is not part of the course', () => {
  assert.deepEqual(suggestCourses([{ summary: 'FALL 2027 LAW101 Lecture' }]), [{ code: 'LAW101', title: '' }]);
  assert.deepEqual(suggestCourses([{ summary: 'CS 101-01 Lecture' }]), [{ code: 'CS 101', title: '' }]);
});

test('a very long title is cut before it is searched', () => {
  assert.deepEqual(suggestCourses([{ summary: `a${' '.repeat(100000)}b Lecture` }]), []);
});

test('weeks, rooms, terms and plain events are not taken for courses', () => {
  const unmatched = ['Week 1', 'Room 214', 'Quiz 2', 'FALL 2027 enrolment', 'Dentist', 'Lecture 3']
    .map((summary) => ({ summary }));
  assert.deepEqual(suggestCourses(unmatched), []);
  assert.deepEqual(suggestCourses(undefined), []);
});

test('an import offers an instructor the courses they teach, and nobody else a course of another kind', () => {
  const unmatched = [{ summary: 'LAW101 Contract Law - Lecture' }, { summary: 'NURS 210 Seminar' }];
  assert.deepEqual(coursesFromImport(unmatched, 'instructor', ['nurs 210']),
    [{ code: 'LAW101', title: 'Contract Law', kind: 'teaching' }]);
  assert.deepEqual(coursesFromImport(unmatched, 'student', ['nurs 210']), [{ code: 'LAW101', title: 'Contract Law' }]);
  assert.deepEqual(coursesFromImport(unmatched, 'other', []), []);
});

test('unmatched items only point at Triage when the page shows', () => {
  assert.equal(unmatchedText(2, { container: 'course', triage: true }),
    '2 items could not be matched to a course. Pick a default course above and import again, or add them in Triage.');
  assert.equal(unmatchedText(1, { container: 'project', triage: false }),
    '1 item could not be matched to a project. Pick a default project above and import again.');
  assert.equal(unmatchedText(1, { container: 'project', triage: false, none: true }),
    '1 item could not be matched to a project. Add a project first, then import again.');
});

test('codes with one or two digits or in lower case are suggested too', () => {
  const unmatched = ['CS 50 - Lecture', 'BIO5 Cell Biology', 'math101 Calculus', 'Hist 210: Modern History', 'QUIZ 10 LAW 7', 'cs 101 Midterm']
    .map((summary) => ({ summary }));
  assert.deepEqual(suggestCourses(unmatched).map((c) => c.code), ['CS 50', 'BIO5', 'math101', 'Hist 210', 'LAW 7', 'cs 101']);
});

test('numbered things that are not courses stay out, in any case', () => {
  const unmatched = ['Week 10', 'week10', 'Room 214', 'QUIZ 10', 'HW 3', 'Chapter 12', 'Fall 2026', 'Oct 12 visit',
    'meet 1030', 'room 214', 'Gala 2027', 'Dinner at 1900', 'Top 10 tips'].map((summary) => ({ summary }));
  assert.deepEqual(suggestCourses(unmatched), []);
});
