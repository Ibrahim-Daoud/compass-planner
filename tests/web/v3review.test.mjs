// Design step 10 review: source checks for two view fixes that need a DOM to exercise.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const read = (p) => readFileSync(new URL(`../../web/js/${p}`, import.meta.url), 'utf8');

test('settings: every switch has an accessible name', () => {
  assert.doesNotMatch(read('views/settings.js'), /switchEl\(''/);
});

test('today: the inbound card does not redraw after leaving Today', () => {
  const src = read('views/today.js');
  const body = src.slice(src.indexOf('async function loadInbound'), src.indexOf('async function confirmExam'));
  assert.match(body, /ctx\.signal\.aborted/);
});

test('the views leave the dates of containers you do not take out of study plan, due chips and triage', () => {
  assert.match(read('views/today.js'), /studyPlan\(studyOnly\(exams,/);
  assert.match(read('views/courses.js'), /showsDueChip\(course, a,/);
  const triage = read('views/triage.js');
  assert.match(triage, /takenCourses\(store\.courses\(\)\)/);
  assert.match(triage, /studyOnly\(withoutArchived\(assessments,/);
  assert.doesNotMatch(triage, /first-run seed/);
});
