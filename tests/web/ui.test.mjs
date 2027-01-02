import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { h, svg, safeHref, unfinished, toast } from '../../web/js/ui.js';

// Just enough DOM for h() and svg(): it records what they set. Removed again after each use.
function withDom(fn) {
  const before = { Node: globalThis.Node, document: globalThis.document };
  class Node {}
  const element = () => Object.assign(new Node(), {
    attrs: {}, style: { cssText: '' }, classList: { add() {} }, append() {}, addEventListener() {},
    setAttribute(k, v) { this.attrs[k] = v; },
  });
  Object.assign(globalThis, { Node, document: { createElement: element, createElementNS: element, createTextNode: () => new Node() } });
  try { return fn(); } finally { Object.assign(globalThis, before); }
}

const UNSAFE = ['javascript:alert(1)', 'JavaScript:alert(1)', '  javascript:alert(1)', 'java\nscript:alert(1)',
  'java\tscript:alert(1)', '\u0001javascript:alert(1)', 'data:text/html,<script>alert(1)</script>', 'vbscript:x', 'file:///etc/passwd'];
const SAFE = ['#/today', '#/courses/3', '/api/backup/download', '/api/export.ics?scope=all',
  'https://github.com/a/b/releases', 'http://127.0.0.1:8765/'];

test('safeHref allows web and in-app links only', () => {
  for (const url of SAFE) assert.equal(safeHref(url), true, url);
  for (const url of UNSAFE) assert.equal(safeHref(url), false, JSON.stringify(url));
});

test('h() and svg() drop an unsafe href and keep a safe one', () => {
  withDom(() => {
    for (const url of UNSAFE) {
      assert.equal(h('a', { href: url }, 'x').attrs.href, undefined, JSON.stringify(url));
      assert.equal(svg('a', { href: url }).attrs.href, undefined, JSON.stringify(url));
      assert.equal(svg('a', { 'xlink:href': url }).attrs['xlink:href'], undefined, JSON.stringify(url));
    }
    for (const url of SAFE) {
      assert.equal(h('a', { href: url }, 'x').attrs.href, url);
      assert.equal(svg('a', { href: url }).attrs.href, url);
    }
  });
});

test('svg() sets styles the way the content security policy allows (not as a style attribute)', () => {
  withDom(() => {
    const el = svg('circle', { style: '--ring: #123456', cx: 1 });
    assert.equal(el.style.cssText, '--ring: #123456');
    assert.equal(el.attrs.style, undefined);
    assert.equal(el.attrs.cx, '1');
  });
});

test('a half typed date or number is reported instead of being saved as empty', () => {
  const fields = [{ name: 'due', label: 'Due', type: 'datetime' }, { name: 'weight', label: 'Weight', type: 'number' }, { name: 'plan', label: 'Plan for', type: 'date' }];
  const controls = (bad) => Object.fromEntries(fields.map((f) => [f.name, { validity: { badInput: f.name === bad } }]));
  assert.equal(unfinished(fields, controls(null)), null);
  assert.equal(unfinished(fields, controls('due')).message, 'Due needs both a date and a time. Finish it or clear it.');
  assert.equal(unfinished(fields, controls('weight')).message, 'Weight needs a number. Finish it or clear it.');
  assert.equal(unfinished(fields, controls('plan')).message, 'Plan for is not complete. Finish it or clear it.');
  assert.equal(unfinished(fields, controls('due'), { due: { hidden: true } }), null);
});

test('a very long course code, title or deadline name wraps instead of widening the page', () => {
  const css = readFileSync(new URL('../../web/css/app.css', import.meta.url), 'utf8');
  for (const selector of ['.course-card', '.page-title']) {
    const rule = css.match(new RegExp(`^\\${selector} \\{[^}]*\\}`, 'm'));
    assert.match(rule?.[0] || '', /overflow-wrap: anywhere;/, selector);
  }
  // ... without squeezing the risk chip beside the name until it is cut off
  assert.match(css, /^\.course-card-head > \.chip \{ flex: none; \}/m);
});

// A modal dialog makes the rest of the page inert: a toast left in <body> is hidden, unread and cannot be dismissed.
test('toasts are shown inside the open dialog, and in the page again without one', () => {
  const before = { Node: globalThis.Node, document: globalThis.document };
  class Node {
    constructor() { this.kids = []; this.classList = { add() {} }; this.style = {}; }
    append(...kids) {
      for (const k of kids) {
        k.parentNode?.kids.splice(k.parentNode.kids.indexOf(k), 1);
        k.parentNode = this;
        this.kids.push(k);
      }
    }
    get children() { return this.kids.filter((k) => k.attrs); }
    get firstElementChild() { return this.children[0]; }
    setAttribute(k, v) { this.attrs[k] = v; }
    addEventListener() {}
  }
  const element = () => Object.assign(new Node(), { attrs: {} });
  const body = element();
  const dialogs = [];
  const find = (node, id) => (node.id === id ? node : node.kids.reduce((got, k) => got || find(k, id), null));
  Object.assign(globalThis, {
    Node,
    document: {
      body, createElement: element, createElementNS: element, createTextNode: () => new Node(),
      getElementById: (id) => find(body, id), querySelectorAll: () => dialogs,
    },
  });
  try {
    toast('one', { timeout: 0 });
    const region = find(body, 'toasts');
    assert.equal(region.parentNode, body);
    const dialog = element();
    body.append(dialog);
    dialogs.push(dialog);
    toast('two', { timeout: 0 });
    assert.equal(region.parentNode, dialog);
    dialogs.length = 0;
    toast('three', { timeout: 0 });
    assert.equal(region.parentNode, body);
    assert.equal(region.children.length, 3);
  } finally {
    Object.assign(globalThis, before);
  }
});
