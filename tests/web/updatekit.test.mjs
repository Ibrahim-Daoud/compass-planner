import { test } from 'node:test';
import assert from 'node:assert/strict';
import { bannerFor, safeReleaseUrl } from '../../web/js/updatekit.js';

const URL_OK = 'https://github.com/me/compass/releases/tag/v1.2.0';

test('banner shows for an available update with a GitHub link', () => {
  const b = bannerFor({ available: true, latest: '1.2.0', url: URL_OK }, null);
  assert.equal(b.text, 'Compass 1.2.0 is available');
  assert.equal(b.url, URL_OK);
  assert.equal(b.version, '1.2.0');
});

test('no banner when nothing is available, missing, or the link is not a GitHub https page', () => {
  assert.equal(bannerFor(null, null), null);
  assert.equal(bannerFor({ available: false, latest: '1.0.0', url: URL_OK }, null), null);
  assert.equal(bannerFor({ available: true, latest: null, url: URL_OK }, null), null);
  assert.equal(bannerFor({ available: true, latest: '1.2.0', url: 'javascript:alert(1)' }, null), null);
  assert.equal(bannerFor({ available: true, latest: '1.2.0', url: 'http://github.com/x' }, null), null);
  assert.equal(bannerFor({ available: true, latest: '1.2.0', url: 'https://evil.test/github.com' }, null), null);
});

test('dismissing a version hides it, but a newer one shows again', () => {
  const info = { available: true, latest: '1.2.0', url: URL_OK };
  assert.equal(bannerFor(info, '1.2.0'), null);
  assert.ok(bannerFor({ ...info, latest: '1.3.0' }, '1.2.0'));
});

test('safeReleaseUrl', () => {
  assert.equal(safeReleaseUrl('not a url'), null);
  assert.ok(safeReleaseUrl('https://github.com/a/b/releases'));
});
