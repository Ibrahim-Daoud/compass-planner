import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readProfile, profilePatch } from '../../web/js/profilekit.js';
import {
  modulesOf, moduleOn, routeVisible, categoryVisible, visibleCategories, commitmentLaneVisible, ROUTE_MODULE, MODULE_LABELS,
} from '../../web/js/modulekit.js';

test('profile: the server settings win, the old browser copy is the fallback', () => {
  assert.deepEqual(readProfile({ profile_name: ' Sam ', student_id: '', university: 'U', programme: 'CS' }, { name: 'Old', student_id: '123' }),
    { name: 'Sam', student_id: '123', university: 'U', programme: 'CS' });
  assert.deepEqual(readProfile({}, null), { name: '', student_id: '', university: '', programme: '' });
  assert.deepEqual(readProfile(undefined, { name: 'Old' }).name, 'Old');
});

test('profile: patch keys', () => {
  assert.deepEqual(profilePatch({ name: ' A ', student_id: '9' }), { profile_name: 'A', student_id: '9' });
  assert.deepEqual(profilePatch({ name: 'A' }), { profile_name: 'A' });
});

test('modules: a new user has everything optional switched off', () => {
  assert.deepEqual(modulesOf({}), { club: false, career: false, research: false, prayer: false, work: false });
  assert.deepEqual(modulesOf({ modules: { club: true, nonsense: true } }), { club: true, career: false, research: false, prayer: false, work: false });
  assert.equal(moduleOn({ modules: { career: true } }, 'career'), true);
  assert.equal(moduleOn(undefined, 'career'), false);
});

test('modules: the Club page is the club route, and hides with its module', () => {
  assert.equal(ROUTE_MODULE.club, 'club');
  assert.equal(MODULE_LABELS.club, 'Club');
  assert.equal(routeVisible('club', {}), false);
  assert.equal(routeVisible('club', { modules: { club: true } }), true);
  assert.equal(routeVisible('career', { modules: { club: true } }), false);
  for (const always of ['today', 'calendar', 'tasks', 'courses', 'settings', 'setup']) assert.equal(routeVisible(always, {}), true, always);
});

test('modules: category choices follow the modules but keep the one a task already has', () => {
  const options = ['academic', 'research', 'club', 'personal', 'career'].map((value) => ({ value }));
  const names = (list) => list.map((o) => o.value);
  assert.deepEqual(names(visibleCategories(options, {})), ['academic', 'personal']);
  assert.deepEqual(names(visibleCategories(options, {}, 'club')), ['academic', 'club', 'personal']);
  assert.deepEqual(names(visibleCategories(options, { modules: { club: true, research: true, career: true } })), names(options));
  assert.equal(categoryVisible('competition', {}), true);
});

test('modules: the Commitment lane shows for research or club', () => {
  assert.equal(commitmentLaneVisible({}), false);
  assert.equal(commitmentLaneVisible({ modules: { research: true } }), true);
  assert.equal(commitmentLaneVisible({ modules: { club: true } }), true);
  assert.equal(commitmentLaneVisible({ modules: { career: true, prayer: true } }), false);
});
