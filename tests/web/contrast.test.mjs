// Colour contrast of the theme tokens in app.css: text 4.5:1, the edges of boxes and the focus ring 3:1.
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import assert from 'node:assert/strict';

const css = readFileSync(new URL('../../web/css/app.css', import.meta.url), 'utf8');

const tokens = (block) => Object.fromEntries([...block.matchAll(/(--[\w-]+):\s*(#[0-9a-f]{6})\b/gi)].map((m) => [m[1], m[2]]));
const block = (start) => {
  const at = css.indexOf(start);
  assert.ok(at >= 0, `no ${start} in app.css`);
  return css.slice(at, css.indexOf('}', at));
};
const light = tokens(block(':root {'));
const THEMES = {
  light,
  'dark (follows the system)': { ...light, ...tokens(block(':root:not([data-theme="light"])')) },
  'dark (chosen)': { ...light, ...tokens(block(':root[data-theme="dark"]')) },
};

function luminance(hex) {
  const [r, g, b] = [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16) / 255)
    .map((v) => (v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4));
  return 0.2126 * r + 0.7152 * g + 0.0722 * b;
}
const ratio = (a, b) => {
  const [hi, lo] = [luminance(a), luminance(b)].sort((x, y) => y - x);
  return (hi + 0.05) / (lo + 0.05);
};

for (const [name, t] of Object.entries(THEMES)) {
  const check = (fg, bg, least) => {
    const got = ratio(t[fg], t[bg]);
    assert.ok(got >= least, `${name}: ${fg} on ${bg} is ${got.toFixed(2)}, needs ${least}`);
  };
  test(`text is readable, ${name}`, () => {
    for (const fg of ['--text', '--text-2', '--text-3', '--accent-text']) {
      for (const bg of ['--bg', '--surface', '--sidebar-bg']) check(fg, bg, 4.5);
    }
    check('--on-accent', '--accent', 4.5);
    check('--on-danger', '--danger', 4.5);
  });
  test(`boxes to type in or tick, and the focus ring, can be seen, ${name}`, () => {
    for (const bg of ['--bg', '--surface']) {
      check('--border-input', bg, 3);
      check('--focus', bg, 3);
    }
    if (name !== 'light') check('--border-input', '--surface-2', 3);
  });
}
