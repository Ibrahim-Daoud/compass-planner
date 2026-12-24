// Entry point so `node --test tests/web` works (Node 22 does not expand a directory
// argument). Loads every *.test.mjs file in this folder.
const { readdirSync } = require('node:fs');
const { join } = require('node:path');
const { pathToFileURL } = require('node:url');

(async () => {
  for (const f of readdirSync(__dirname).filter((n) => n.endsWith('.test.mjs')).sort()) {
    await import(pathToFileURL(join(__dirname, f)).href);
  }
})();
