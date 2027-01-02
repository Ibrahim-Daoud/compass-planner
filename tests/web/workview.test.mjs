// The Work hours page itself, drawn into just enough of a DOM to press its buttons. Everything is taken down again
// after each test, so the other files still run without a document.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { render } from '../../web/js/views/work.js';
import { store } from '../../web/js/store.js';

class Node {
  constructor(tag = '') {
    Object.assign(this, { tagName: tag.toUpperCase(), attrs: {}, kids: [], parent: null, on: {}, text: '', dataset: {}, style: { setProperty() {} } });
    const names = new Set();
    this.classList = { add: (...c) => c.forEach((x) => names.add(x)), remove: (c) => names.delete(c), contains: (c) => names.has(c) };
    Object.defineProperty(this, 'className', { get: () => [...names].join(' ') });
    for (const name of ['id', 'name', 'hidden', 'type']) {
      Object.defineProperty(this, name, {
        get: () => (name === 'hidden' ? name in this.attrs : this.attrs[name] ?? ''),
        set: (v) => { if (name === 'hidden' && !v) delete this.attrs.hidden; else this.attrs[name] = String(v); },
      });
    }
    this.value = '';
  }
  setAttribute(k, v) { this.attrs[k] = String(v); }
  getAttribute(k) { return this.attrs[k] ?? null; }
  removeAttribute(k) { delete this.attrs[k]; }
  addEventListener(type, fn) { (this.on[type] ||= []).push(fn); }
  append(...nodes) { for (const n of nodes) { n.remove(); n.parent = this; this.kids.push(n); } }
  replaceChildren(...nodes) { for (const k of this.kids) k.parent = null; this.kids = []; this.append(...nodes); }
  remove() { if (this.parent) { this.parent.kids = this.parent.kids.filter((k) => k !== this); this.parent = null; } }
  get firstChild() { return this.kids[0] || null; }
  get firstElementChild() { return this.kids[0] || null; }
  get children() { return this.kids; }
  get isConnected() { return document.body.contains(this); }
  get textContent() { return this.text + this.kids.map((k) => k.textContent).join(''); }
  set textContent(v) { this.kids = []; this.text = String(v); }
  contains(n) { for (let at = n; at; at = at.parent) if (at === this) return true; return false; }
  all() { return this.kids.flatMap((k) => [k, ...k.all()]); }
  matches(selectors) {
    return selectors.split(',').some((s) => {
      const [, tag, rest] = /^\s*([a-z0-9]*)(.*?)\s*$/i.exec(s);
      if (tag && tag.toUpperCase() !== this.tagName) return false;
      return [...rest.matchAll(/\.([\w-]+)|\[([\w-]+)(?:="([^"]*)")?\]/g)].every(([, cls, attr, v]) => (
        cls ? this.classList.contains(cls) : attr in this.attrs && (v === undefined || this.attrs[attr] === v)));
    });
  }
  closest() { return null; }
  querySelectorAll(s) { return this.all().filter((n) => n.matches(s.split(' ').length > 1 && !s.includes(',') ? s.split(' ').at(-1) : s)); }
  querySelector(s) { return this.querySelectorAll(s)[0] || null; }
  focus() { document.activeElement = this; }
  showModal() { this.open = true; }
  close() { this.open = false; this.fire('close'); }
  fire(type) { return Promise.all((this.on[type] || []).map((fn) => fn({ target: this, detail: 1, preventDefault() {} }))); }
}

const PLACES = [
  { id: 1, name: 'Harbor Lab', projects: ['Pump rig'], days_off: [], weekly_limit: null, rate: 10, archived: 0, sessions: 1, minutes: 60 },
  { id: 2, name: 'Reef Desk', projects: [], days_off: [], weekly_limit: null, rate: null, archived: 0, sessions: 1, minutes: 60 }];
const session = (id, project) => ({ id, workplace_id: 1, day: '2026-12-31', start: null, end: null, minutes: 60, break_min: 0, project, note: '' });
const TIMER = { workplace_id: 1, project: 'Pump rig', started_at: '2026-12-31T09:00:00', paused: false, break_sec: 0, worked_sec: 60 };

/** Draw the page against `answer(method, path, body)`, run `fn(page)`, and put everything back. */
async function withPage(answer, fn) {
  const names = ['Node', 'document', 'window', 'fetch', 'setTimeout'];
  const before = names.map((n) => [n, Object.getOwnPropertyDescriptor(globalThis, n)]);
  const wait = globalThis.setTimeout;
  const body = new Node('body');
  const make = (tag) => new Node(tag);
  const saved = {};
  const asked = [];
  Object.assign(globalThis, {
    Node,
    document: {
      body, activeElement: body, visibilityState: 'visible', createElement: make, createElementNS: (_, tag) => make(tag),
      createTextNode: (text) => Object.assign(new Node(), { text }), addEventListener() {}, contains: (n) => body.contains(n),
      getElementById: (id) => body.all().find((n) => n.id === id) || null,
      querySelectorAll: (s) => body.querySelectorAll(s),
    },
    window: { localStorage: { getItem: (k) => saved[k] ?? null, setItem: (k, v) => { saved[k] = v; }, removeItem: (k) => { delete saved[k]; } } },
    fetch: async (url, init) => {
      const sent = init.body ? JSON.parse(init.body) : null;
      asked.push([init.method, url, sent]);
      const [status, out] = await answer(init.method, url, sent);
      return { ok: status < 400, status, text: async () => JSON.stringify(out) };
    },
    setTimeout: (...args) => { const t = wait(...args); t.unref?.(); return t; },
  });
  const settings = store.get('settings');
  store.set('settings', { week_start: 1 });
  const root = make('main');
  body.append(root);
  const gone = new AbortController();
  let stop = () => {};
  try {
    stop = await render(root, { signal: gone.signal });
    await fn({
      root, body, asked, saved,
      button: (label, within = root) => within.querySelectorAll('button').find((b) => (b.getAttribute('aria-label') || b.textContent) === label),
      settle: () => new Promise((r) => { wait(r, 5); }),
    });
  } finally {
    gone.abort();
    stop();
    store.set('settings', settings);
    for (const [n, had] of before) { if (had) Object.defineProperty(globalThis, n, had); else delete globalThis[n]; }
  }
}

const serve = (over = {}) => async (method, url, sent) => {
  const own = over[`${method} ${url.split('?')[0]}`];
  if (own) return own(sent, url);
  if (url === '/api/work') return [200, { workplaces: PLACES, timer: over.timer || null }];
  if (url.endsWith('/1/sessions')) return [200, [session(1, 'Pump rig')]];
  if (url.endsWith('/2/sessions')) return [200, [session(2, 'Tide log')]];
  throw new Error(`not expected: ${method} ${url}`);
};

test('work page: a slow answer for one workplace is not drawn under another', async () => {
  let release;
  const slow = new Promise((r) => { release = r; });
  let first = true;
  const answer = serve({
    'GET /api/work/workplaces/1/sessions': async () => {
      if (!first) await slow;
      first = false;
      return [200, [session(1, 'Pump rig')]];
    },
  });
  await withPage(answer, async ({ root, settle }) => {
    const pick = async (id) => {
      const select = root.querySelector('select[aria-label="Workplace"]');
      select.value = String(id);
      select.fire('change');
      await settle();
    };
    await pick(1);                        // its sessions are on their way
    await pick(2);
    assert.match(root.textContent, /Tide log/);
    release();
    await settle();
    assert.match(root.textContent, /Tide log/);
  });
});

test('work page: the timesheet names its columns, and a new week or month is announced', async () => {
  await withPage(serve(), async ({ root, button }) => {
    const heads = root.querySelector('thead').querySelectorAll('th');
    assert.equal(heads.length, 11);
    assert.ok(heads.every((th) => th.getAttribute('scope') === 'col'));
    const said = root.querySelector('[role="status"]');
    assert.equal(said.textContent, '');
    await button('Next week').fire('click');
    assert.match(said.textContent, /^Week .+: 0m$|^Week .+, 0m$/);
    await button('Next month').fire('click');
    assert.match(said.textContent, /^[A-Z][a-z]+ \d{4}, 0\.00 hours$/);
  });
});

test('work page: "forgot to stop" without a time says so beside the field', async () => {
  const stops = [];
  const answer = serve({ timer: TIMER, 'POST /api/work/timer/stop': async (sent) => { stops.push(sent); return [201, session(3, 'Pump rig')]; } });
  await withPage(answer, async ({ root }) => {
    const form = root.querySelector('details').querySelector('form');
    const field = form.querySelector('[name="ended_at"]');
    await form.fire('submit');
    assert.equal(form.querySelector('[role="alert"]').textContent, 'It ended at is needed.');
    assert.equal(field.getAttribute('aria-invalid'), 'true');
    assert.equal(document.activeElement, field);
    assert.deepEqual(stops, []);
    field.value = '2026-12-31T09:30';
    await form.fire('submit');
    assert.deepEqual(stops, [{ note: '', started_at: TIMER.started_at, ended_at: '2026-12-31T09:30' }]);
  });
});

test('work page: the half typed note is kept for its own timer', async () => {
  await withPage(serve({ timer: TIMER }), async ({ root, saved }) => {
    const note = root.querySelector('[name="timer-note"]');
    note.value = 'Bled the line';
    await note.fire('input');
    assert.deepEqual(JSON.parse(saved['compass.work.note']), { at: TIMER.started_at, text: 'Bled the line' });
  });
});

test('work page: a refusal to archive is said inside the open dialog', async () => {
  const answer = serve({ timer: TIMER, 'PATCH /api/work/workplaces/1': async () => [409, { error: 'A timer is running for this workplace.' }] });
  await withPage(answer, async ({ body, button, settle }) => {
    button('Edit workplace').fire('click');
    await settle();
    const dialog = body.querySelector('dialog');
    await button('Archive', dialog).fire('click');
    assert.equal(dialog.querySelector('[role="alert"]').textContent, 'A timer is running for this workplace.');
    dialog.close();
  });
});

test('work page: open past midnight, an empty form moves to the new day and a half typed one stays', async () => {
  const real = Date;
  let now = new real(2026, 11, 31, 12);
  globalThis.Date = class extends real {
    constructor(...args) { super(...(args.length ? args : [now])); }
    static now() { return now.getTime(); }
  };
  try {
    for (const [hours, day] of [['', '2027-01-01'], ['2', '2026-12-31']]) {
      now = new real(2026, 11, 31, 12);
      await withPage(serve({ 'DELETE /api/work/sessions/1': async () => [200, { session: session(1, 'Pump rig') }] }), async ({ root }) => {
        const field = (name) => root.querySelector(`[name="${name}"]`);
        assert.equal(field('day').value, '2026-12-31');
        field('hours').value = hours;
        now = new real(2027, 0, 1, 12);
        await root.querySelectorAll('button').find((b) => /^Delete 1h/.test(b.getAttribute('aria-label') || '')).fire('click');
        assert.equal(field('day').value, day);
        assert.match(root.textContent, /January 2027/);
      });
    }
  } finally {
    globalThis.Date = real;
  }
});

test('work page: Undo pressed twice brings a session back once', async () => {
  let restored = 0;
  const answer = serve({
    'DELETE /api/work/sessions/1': async () => [200, { session: session(1, 'Pump rig') }],
    'POST /api/work/sessions/restore': async () => { restored += 1; return [201, session(4, 'Pump rig')]; },
  });
  await withPage(answer, async ({ root, body, button, settle }) => {
    await root.querySelectorAll('button').find((b) => /^Delete 1h/.test(b.getAttribute('aria-label') || '')).fire('click');
    const undo = button('Undo', body);
    undo.fire('click');
    undo.fire('click');
    await settle();
    assert.equal(restored, 1);
  });
});

const press = (el, detail) => Promise.all(el.on.click.map((fn) => fn({ target: el, detail, preventDefault() {} })));

test('work page: Delete from the keyboard hands the focus to Undo, and Undo hands it to the page', async () => {
  const answer = serve({
    'DELETE /api/work/sessions/1': async () => [200, { session: session(1, 'Pump rig') }],
    'POST /api/work/sessions/restore': async () => [201, session(4, 'Pump rig')],
  });
  await withPage(answer, async ({ root, body, button, settle }) => {
    root.id = 'view';
    const remove = () => root.querySelectorAll('button').find((b) => /^Delete 1h/.test(b.getAttribute('aria-label') || ''));
    await press(remove(), 1);                             // with the mouse the focus is not moved to the message
    await settle();
    assert.notEqual(document.activeElement, button('Undo', body));
    document.getElementById('toasts').replaceChildren();
    await press(remove(), 0);
    await settle();
    const undo = button('Undo', body);
    assert.equal(document.activeElement, undo);
    await press(undo, 0);
    await settle();
    assert.equal(document.activeElement, root);
  });
});

test('work page: a change that takes the focused button away leaves the focus on the page', async () => {
  let timer = TIMER;                                      // pausing redraws the card: the button pressed goes
  const answer = serve({
    'GET /api/work': async () => [200, { workplaces: PLACES, timer }],
    'POST /api/work/timer/pause': async () => { timer = { ...TIMER, paused: true }; return [200, timer]; },
  });
  await withPage(answer, async ({ root, body, button, settle }) => {
    root.id = 'view';
    document.activeElement = body;                        // where a browser leaves it after a confirm dialog
    await press(button('Take a break', root), 0);
    await settle();
    assert.equal(document.activeElement, root);
  });
});

test('work page: a refused change hands the focus back to its button', async () => {
  const answer = serve({ timer: TIMER, 'POST /api/work/timer/stop': async () => [400, { error: 'Nothing to save yet.' }] });
  await withPage(answer, async ({ root, body, button, settle }) => {
    root.id = 'view';
    const stop = button('Stop and save', root);
    const done = press(stop, 0);
    document.activeElement = body;                        // a browser drops the focus of a button being disabled
    await done;
    await settle();
    assert.equal(document.activeElement, stop);
  });
});
