import { test } from 'node:test';
import assert from 'node:assert/strict';
import * as K from '../../web/js/moodlediffkit.js';

const row = (key, group, extra = {}) => ({
  key, item: key.split(':').slice(0, 2).join(':'), kind: 'add', op: 'add_assessment', name: 'Lab 6', course_code: 'EC 605 L',
  summary: `Summary ${key}`, warnings: [], notes: [], error: null, checked: true, fields: {}, ...extra,
});

const run = (overrides = {}) => ({
  id: 3, status: 'ok', progress: 'Done', errors: [], proposal_id: 9, proposal_status: 'pending',
  diff: {
    checked_at: '2026-10-17T15:00',
    counts: { new: 2, link: 1, changed: 1, submitted: 1, graded: 2, total: 0, all: 7 },
    groups: [
      { id: 'new', title: 'New deadlines', rows: [row('assign:1:add', 'new'), row('assign:2:add', 'new', { warnings: ['Past due, and Moodle shows nothing handed in.'], checked: false })] },
      { id: 'status', title: 'Submitted or graded', rows: [row('assign:3:status', 'status', { kind: 'status', op: 'update_assessment' })] },
      { id: 'total', title: 'Course totals', rows: [row('course:4105:total', 'total', { kind: 'total', op: 'set_course', checked: false })] },
    ],
    gone: [{ key: 'assign:7', title: 'SW 614 Quiz 1' }], notes: [K.ATTENDANCE_NOTE], history: 12, other_section: 0, mapping_needed: [],
  },
  ...overrides,
});

test('runState: running, error, empty, ready and closed', () => {
  assert.equal(K.runState(null), 'running');
  assert.equal(K.runState({ status: 'running' }), 'running');
  assert.equal(K.runState({ status: 'error', errors: [{ message: 'x' }] }), 'error');
  assert.equal(K.runState(run()), 'ready');
  assert.equal(K.runState(run({ diff: { groups: [], counts: {} }, proposal_id: null, proposal_status: null })), 'empty');
  assert.equal(K.runState(run({ proposal_status: 'applied' })), 'closed');
  assert.equal(K.runState(run({ proposal_status: 'dismissed' })), 'closed');
});

test('rowsFromRun flattens the groups and keeps the server\'s default ticks', () => {
  const rows = K.rowsFromRun(run());
  assert.deepEqual(rows.map((r) => r.key), ['assign:1:add', 'assign:2:add', 'assign:3:status', 'course:4105:total']);
  assert.deepEqual(rows.map((r) => r.checked), [true, false, true, false]);
  assert.equal(rows[0].group, 'new');
  assert.equal(rows[1].course, 'EC 605 L');
  assert.deepEqual(K.rowsFromRun(null), []);
});

test('a row with an error is never ticked', () => {
  const r = run();
  r.diff.groups[0].rows[0].error = 'Gone';
  const rows = K.rowsFromRun(r);
  assert.equal(rows[0].checked, false);
  assert.equal(K.setChecked(rows, rows[0].key, true)[0].checked, false);
  assert.equal(K.rowState(rows[0]), 'error');
});

test('groupRows keeps the server order and drops empty groups', () => {
  const r = run();
  const rows = K.rowsFromRun(r).filter((x) => x.group !== 'status');
  assert.deepEqual(K.groupRows(r, rows).map((g) => [g.id, g.rows.length]), [['new', 2], ['total', 1]]);
  assert.equal(K.groupHeading({ title: 'New deadlines', rows: [1, 2] }), 'New deadlines (2)');
});

test('group ticking: state, set and label', () => {
  let rows = K.rowsFromRun(run());
  const inNew = () => rows.filter((r) => r.group === 'new');
  assert.equal(K.groupState(inNew()), 'some');
  assert.equal(K.groupToggleLabel(inNew()), 'Select all');
  rows = K.setGroup(rows, 'new', true);
  assert.equal(K.groupState(inNew()), 'all');
  assert.equal(K.groupToggleLabel(inNew()), 'Clear');
  rows = K.setGroup(rows, 'new', false);
  assert.equal(K.groupState(inNew()), 'none');
  assert.equal(K.groupState([]), 'none');
  assert.equal(rows.find((r) => r.group === 'status').checked, true); // other groups untouched
});

test('applyLabel and selectedKeys follow the ticks', () => {
  let rows = K.rowsFromRun(run());
  assert.equal(K.applyLabel(rows), 'Apply 2 changes');
  assert.deepEqual(K.selectedKeys(rows), ['assign:1:add', 'assign:3:status']);
  rows = K.setChecked(rows, 'assign:3:status', false);
  assert.equal(K.applyLabel(rows), 'Apply 1 change');
  rows = K.setGroup(rows, 'new', false);
  assert.equal(K.applyLabel(rows), 'Apply');
  assert.deepEqual(K.selectedKeys(rows), []);
});

test('topicsFor: assessments and tasks, plus courses for a course total', () => {
  assert.deepEqual(K.topicsFor([{ op: 'add_assessment' }]).sort(), ['assessments', 'tasks']);
  assert.deepEqual(K.topicsFor([{ op: 'set_course' }]), ['courses']);
  assert.deepEqual(K.topicsFor([{ op: 'update_assessment' }, { op: 'set_course' }]).sort(), ['assessments', 'courses', 'tasks']);
  assert.deepEqual(K.topicsFor([]), []);
});

test('summaryLine is short and skips zeros', () => {
  assert.equal(K.summaryLine({ new: 2, link: 1, changed: 1, submitted: 1, graded: 2, total: 0 }),
    '2 new deadlines, 1 match, 1 change, 3 submitted or graded');
  assert.equal(K.summaryLine({ new: 1, total: 3 }), '1 new deadline, 3 course totals');
  assert.equal(K.summaryLine({}), '');
  assert.equal(K.summaryLine(null), '');
});

test('copy: checked line, empty line, closed line, intro', () => {
  assert.match(K.checkedLine({ checked_at: '2026-10-17T15:00' }), /^Checked .*15:00/);
  assert.equal(K.checkedLine(null), '');
  assert.equal(K.emptyLine(), 'Nothing new. Compass matches Moodle.');
  assert.match(K.closedLine({ proposal_status: 'applied' }), /already applied/);
  assert.match(K.closedLine({ proposal_status: 'undone' }), /undone/);
  assert.match(K.closedLine({ proposal_status: 'dismissed' }), /put aside/);
  assert.match(K.introLine(), /Nothing changes until you press Apply/);
  assert.match(K.ATTENDANCE_NOTE, /Attendance isn't available through Moodle's app service/);
});

test('mappingLine names the courses and says where to fix it', () => {
  assert.equal(K.mappingLine({ mapping_needed: [] }), '');
  assert.equal(K.mappingLine(null), '');
  const two = K.mappingLine({ mapping_needed: [{ moodle_id: 1, name: 'XBC - Skills Bootcamp' }, { moodle_id: 2, name: 'Surveys' }] });
  assert.match(two, /^2 Moodle courses aren't linked/);
  assert.match(two, /XBC - Skills Bootcamp, Surveys/);
  assert.match(two, /Settings > Moodle/);
  const one = K.mappingLine({ mapping_needed: [{ moodle_id: 1, name: 'Surveys' }] });
  assert.match(one, /^1 Moodle course isn't linked/);
  assert.match(one, /Link it, or ignore it/);
  const many = K.mappingLine({ mapping_needed: [1, 2, 3, 4, 5].map((n) => ({ moodle_id: n, name: `C${n}` })) });
  assert.match(many, /C1, C2, C3 and 2 more/);
});

test('historyLine says how many were left out', () => {
  assert.equal(K.historyLine({ history: 0 }), '');
  assert.equal(K.historyLine(null), '');
  assert.equal(K.historyLine({ history: 1 }), '1 older or finished item was left out.');
  assert.equal(K.historyLine({ history: 12 }), '12 older or finished items were left out.');
});

test('goneLines, errorText and partialErrors', () => {
  assert.deepEqual(K.goneLines(run().diff), ['SW 614 Quiz 1']);
  assert.deepEqual(K.goneLines(null), []);
  assert.equal(K.errorText({ errors: [{ message: 'Moodle didn\'t answer. Nothing was changed.' }] }), 'Moodle didn\'t answer. Nothing was changed.');
  assert.match(K.errorText({ errors: [] }), /Nothing was changed/);
  assert.match(K.errorText(null), /Nothing was changed/);
  assert.deepEqual(K.partialErrors(run({ errors: [{ what: 'grades:4110', message: 'Moodle refused it.' }, { message: 'Other.' }] })),
    ['grades:4110: Moodle refused it.', 'Other.']);
  assert.deepEqual(K.partialErrors({ status: 'error', errors: [{ message: 'x' }] }), []);
});

test('polling stops when the run is not running or after the cap', () => {
  assert.equal(K.pollDone({ status: 'running' }, 0), false);
  assert.equal(K.pollDone({ status: 'ok' }, 0), true);
  assert.equal(K.pollDone({ status: 'error' }, 0), true);
  assert.equal(K.pollDone({ status: 'running' }, K.MAX_POLLS), true);
  assert.equal(K.pollDone(null, 0), false);
  assert.equal(K.progressText({ progress: 'Reading grades (3 of 8)' }), 'Reading grades (3 of 8)');
  assert.equal(K.progressText(null), 'Starting');
});

test('messages after apply and undo', () => {
  assert.equal(K.changeCount(1), '1 change made.');
  assert.equal(K.changeCount(8), '8 changes made.');
  assert.equal(K.undoMessage({ undone: [{}], kept: [] }), 'Undone.');
  assert.equal(K.undoMessage({ undone: [{}, {}], kept: [] }), 'Undone: 2 changes.');
  assert.equal(K.undoMessage({ undone: [], kept: [{ reason: 'SW 614 Lab 5 was edited after this, so it was left as it is.' }] }),
    'SW 614 Lab 5 was edited after this, so it was left as it is.');
  assert.match(K.undoMessage({ undone: [{}], kept: [{ reason: 'Kept.' }] }), /^Undone\. Kept\.$/);
});
