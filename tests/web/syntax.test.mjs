// Parse every browser module as an ES module, so a syntax error in any view
// fails the test run instead of blanking the app in the browser.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join, dirname, relative } from 'node:path';
import { fileURLToPath } from 'node:url';
import { spawnSync } from 'node:child_process';

const webJs = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'web', 'js');

function jsFiles(dir) {
  return readdirSync(dir, { withFileTypes: true }).flatMap((d) =>
    d.isDirectory() ? jsFiles(join(dir, d.name)) : d.name.endsWith('.js') ? [join(dir, d.name)] : []);
}

for (const file of jsFiles(webJs)) {
  test(`parses as an ES module: ${relative(webJs, file)}`, () => {
    const r = spawnSync(process.execPath, ['--input-type=module', '--check'], {
      input: readFileSync(file, 'utf8'),
      encoding: 'utf8',
    });
    assert.equal(r.status, 0, r.stderr);
  });
}
