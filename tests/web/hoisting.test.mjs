// Views render with `await refresh()` near the top of render() and define their
// helpers below it. A helper written as `const name = () => ...` below that
// await is still in its temporal dead zone when draw() runs, which throws
// "Cannot access 'name' before initialization" and blanks the page (this bit
// Calendar and Today). Helpers below the first await must be function
// declarations, which are hoisted.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readdirSync, readFileSync } from 'node:fs';
import { join, dirname } from 'node:path';
import { fileURLToPath } from 'node:url';

const viewsDir = join(dirname(fileURLToPath(import.meta.url)), '..', '..', 'web', 'js', 'views');

function lateArrowHelpers(source) {
  const lines = source.split(/\r?\n/);
  const found = [];
  let inRender = false;
  let afterAwait = false;
  lines.forEach((line, i) => {
    if (/^export (async )?function render\b/.test(line)) { inRender = true; afterAwait = false; return; }
    if (!inRender) return;
    if (/^}/.test(line)) { inRender = false; return; }
    if (/^  (?:const \w+ = )?await /.test(line)) afterAwait = true;
    const m = afterAwait && /^  (?:const|let) (\w+) = (?:async\s*)?(?:\([^)]*\)|\w+)\s*=>/.exec(line);
    if (m) found.push(`${m[1]} (line ${i + 1})`);
  });
  return found;
}

for (const name of readdirSync(viewsDir).filter((n) => n.endsWith('.js'))) {
  test(`no arrow helpers after the first await in render(): ${name}`, () => {
    const late = lateArrowHelpers(readFileSync(join(viewsDir, name), 'utf8'));
    assert.deepEqual(late, [], `make these function declarations: ${late.join(', ')}`);
  });
}

test('the check catches the pattern it guards against', () => {
  const src = 'export async function render(root, ctx) {\n  await refresh();\n  const isX = (it) => it.x;\n}\n';
  assert.deepEqual(lateArrowHelpers(src), ['isX (line 3)']);
});
