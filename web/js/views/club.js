// Club: a decision board for a student club or society. The team list is the user's own (settings.club.teams), built to make delegating the easy path.
// Columns by status (open, delegated, waiting, decided, deferred), a "needs me" filter, owner and
// team chips, a people list (grouped by team) and a delegation message
// to copy. Data: /api/decisions, /api/people. Compass only copies messages; it never sends them.

import { api, asList, saveSettings } from '../api.js';
import { readProfile } from '../profilekit.js';
import { store } from '../store.js';
import {
  h, mount, button, iconButton, chip, card, pageHeader, emptyState, errorState, loading, toast, formDialog,
  confirmDialog, modal, segmented, selectEl, field, dueChip, local, plural, copyBlock,
} from '../ui.js';
import * as D from '../dates.js';
import { delegationMessage } from '../drafts.js';
import { quickAdd } from '../taskkit.js';

const TEAM_COLORS = ['var(--cat-academic)', 'var(--cat-research)', 'var(--cat-career)', 'var(--cat-competition)', 'var(--accent-text)', 'var(--text-2)'];
const COLUMNS = [
  { status: 'open', label: 'Open', hint: 'Waiting for a first decision', empty: 'Nothing open. That is a good place to be.' },
  { status: 'delegated', label: 'Delegated', hint: 'Someone else has it', empty: 'Nothing delegated yet. Open decisions can go here in two clicks.' },
  { status: 'waiting', label: 'Waiting', hint: 'Waiting on a reply or an outside party', empty: 'Nothing is waiting on others.' },
  { status: 'decided', label: 'Decided', hint: 'Done', empty: 'Decisions you close land here.' },
  { status: 'deferred', label: 'Deferred', hint: 'Parked on purpose', empty: 'Nothing parked.' },
];
const STATUS_LABEL = Object.fromEntries(COLUMNS.map((c) => [c.status, c.label]));
const ROLES = ['Lead', 'Member', 'Volunteer'];
const FILTER_KEY = 'club.filters';

export async function render(root, ctx) {
  const saved = local.get(FILTER_KEY, {}) || {};
  const f = { me: !!saved.me, portfolios: Array.isArray(saved.portfolios) ? saved.portfolios : [], owners: Array.isArray(saved.owners) ? saved.owners : [] };
  let decisions = [];
  let boardEl = null;
  let filterEl = null;
  let summaryEl = null;
  const showAll = new Set();
  const persist = () => local.set(FILTER_KEY, f);

  const peopleHost = h('div');
  const onPeople = async (quiet = true) => {
    if (!quiet) mount(peopleHost, loading('Loading people', { lines: 2 }));
    try {
      const rows = asList(await api.get('people'));
      store.set('people', rows);
      if (ctx.signal.aborted) return;
      drawPeople();
      if (boardEl) drawBoard();
    } catch (err) {
      if (!ctx.signal.aborted) mount(peopleHost, errorState(err, () => onPeople(false), { title: 'People did not load.' }));
    }
  };

  async function load({ quiet = false } = {}) {
    if (!quiet) mount(root, header(), loading('Loading decisions', { lines: 5 }));
    try {
      decisions = asList(await api.get('decisions'));
      if (ctx.signal.aborted) return;
      drawAll();
    } catch (err) {
      if (ctx.signal.aborted) return;
      if (quiet && boardEl) toast('Could not refresh the board.', { tone: 'warn' });
      else mount(root, header(), errorState(err, () => load(), { title: 'The board did not load.' }));
    }
  }

  store.on('decisions', () => load({ quiet: true }), { signal: ctx.signal });
  store.on('settings', () => { if (boardEl) { drawFilters(); drawBoard(); drawPeople(); } }, { signal: ctx.signal });
  store.on('people', () => { if (boardEl) { drawPeople(); drawBoard(); drawFilters(); } }, { signal: ctx.signal });
  await load();
  onPeople();

  // ------------------------------------------------------------ helpers
  function configuredTeams() { const c = store.setting('club', null); return c && Array.isArray(c.teams) ? c.teams : []; }
  /** The user's teams, plus any team name still used by a decision or person (so nothing disappears when a team is renamed). */
  function teams() {
    const out = configuredTeams().slice();
    for (const x of [...decisions, ...people()]) if (x.portfolio && !out.includes(x.portfolio)) out.push(x.portfolio);
    return out;
  }
  function teamColor(p) { const i = teams().indexOf(p); return i < 0 ? 'var(--text-3)' : TEAM_COLORS[i % TEAM_COLORS.length]; }
  function teamOptions(none) { return [{ value: '', label: none }, ...teams().map((x) => ({ value: x, label: x }))]; }
  function people() { return store.get('people') || []; }
  function personName(id) { const p = store.personById(id); return p ? p.name : ''; }

  function header() {
    return pageHeader({
      title: 'Club',
      subtitle: 'Decisions only you can make go first. Everything else gets an owner, a next step and a written update.',
      actions: [button('Edit teams', () => teamsDialog(), { size: 'sm', variant: 'ghost', icon: 'edit' }), button('New decision', () => decisionDialog(null), { variant: 'primary', size: 'sm', icon: 'plus' })],
    });
  }

  function visible() {
    return decisions.filter((d) => {
      if (f.me && !d.needs_president) return false;
      if (f.portfolios.length && !f.portfolios.includes(d.portfolio)) return false;
      if (f.owners.length) {
        const key = d.owner_id == null ? 'none' : String(d.owner_id);
        if (!f.owners.includes(key)) return false;
      }
      return true;
    });
  }

  // ------------------------------------------------------------ layout
  function drawAll() {
    const scrollY = window.scrollY;
    summaryEl = h('div');
    filterEl = h('div');
    boardEl = h('div');
    mount(root,
      header(),
      summaryEl,
      filterEl,
      boardEl,
      card({ title: 'People', subtitle: 'Your team, grouped by team. Pick them when you delegate.', actions: [button('Add person', () => personDialog(null), { size: 'sm', icon: 'plus' })], body: peopleHost, className: 'club-people' }));
    drawSummary();
    drawFilters();
    drawBoard();
    drawPeople();
    window.scrollTo(0, scrollY);
  }

  function drawSummary() {
    const open = decisions.filter((d) => d.needs_president && ['open', 'waiting'].includes(d.status));
    const loadBearing = open.length;
    mount(summaryEl, h('div.grid-2.club-top',
      card({
        tone: loadBearing ? 'accent' : 'calm',
        title: loadBearing ? `${plural(loadBearing, 'decision')} need${loadBearing === 1 ? 's' : ''} you` : 'Nothing is waiting on you',
        body: h('div.stack-sm',
          loadBearing
            ? h('ul.list', open.slice(0, 4).map((d) => h('li.list-item',
              h('div.list-item-main', h('span.list-item-title', d.title), h('div.list-item-meta', d.portfolio ? chip(d.portfolio, { color: teamColor(d.portfolio) }) : null, d.due ? dueChip(d.due) : null)),
              h('div.list-item-actions', button('Delegate', () => delegateDialog(d), { size: 'sm', variant: 'secondary' }), button('Decided', () => setStatus(d, 'decided'), { size: 'sm', variant: 'ghost' })))))
            : h('p.muted', 'Everything else has an owner or a date. You can use the time elsewhere.'),
          loadBearing > 4 ? h('p.small.muted', `And ${loadBearing - 4} more on the board.`) : null,
          loadBearing ? h('p.small.muted', 'Ask yourself for each one: does it really need me, or just a yes from someone else?') : null),
      }),
      card({
        title: 'Admin block',
        subtitle: 'Do approvals together, not as they arrive.',
        body: h('div.stack-sm',
          h('ul.club-tips',
            h('li', 'Batch approvals 2 to 3 times a week, for example Sun, Tue and Thu for 30 minutes.'),
            h('li', 'Ask for written updates instead of meetings. Three lines are faster to read than a meeting is to attend.'),
            h('li', 'Hand over the decision, not just the task: say what the owner may decide without asking you.')),
          h('div', button('Plan an admin block', () => quickAdd({
            title: 'Club admin block: approvals and written updates', category: 'club', kind: 'admin', estimate_min: 30, consequence: 3,
          }), { size: 'sm', variant: 'secondary', icon: 'plus' }))),
      })));
  }

  function chipToggle(label, color, pressed, onClick, count) {
    return h('button.cat-toggle', {
      type: 'button', style: { '--c': color }, 'aria-pressed': String(pressed), onClick,
    }, h('span.chip-dot'), label, count != null ? h('span.subtle.num', ` ${count}`) : null);
  }

  function drawFilters() {
    const owners = [...new Set(decisions.filter((d) => d.owner_id != null).map((d) => String(d.owner_id)))];
    const unassigned = decisions.some((d) => d.owner_id == null);
    const toggle = (arr, key) => { const i = arr.indexOf(key); if (i >= 0) arr.splice(i, 1); else arr.push(key); persist(); drawFilters(); drawBoard(); };
    const countBy = (fn) => decisions.filter(fn).length;
    mount(filterEl, h('div.club-filters.stack-sm',
      h('div.row',
        segmented({
          label: 'Which decisions', size: 'sm', value: f.me ? 'me' : 'all',
          options: [{ value: 'all', label: 'Everything' }, { value: 'me', label: `Needs me (${countBy((d) => d.needs_president && d.status !== 'decided')})` }],
          onChange: (v) => { f.me = v === 'me'; persist(); drawBoard(); },
        }),
        f.me || f.portfolios.length || f.owners.length ? button('Clear filters', () => { f.me = false; f.portfolios = []; f.owners = []; persist(); drawFilters(); drawBoard(); }, { size: 'sm', variant: 'ghost' }) : null),
      h('div.cat-filter', { role: 'group', 'aria-label': 'Filter by team' },
        teams().filter((p) => decisions.some((d) => d.portfolio === p) || f.portfolios.includes(p))
          .map((p) => chipToggle(p, teamColor(p), f.portfolios.includes(p), () => toggle(f.portfolios, p), countBy((d) => d.portfolio === p)))),
      owners.length || unassigned ? h('div.cat-filter', { role: 'group', 'aria-label': 'Filter by owner' },
        owners.map((id) => chipToggle(personName(id) || 'Someone', 'var(--text-2)', f.owners.includes(id), () => toggle(f.owners, id), countBy((d) => String(d.owner_id) === id))),
        unassigned ? chipToggle('No owner yet', 'var(--text-3)', f.owners.includes('none'), () => toggle(f.owners, 'none'), countBy((d) => d.owner_id == null)) : null) : null));
  }

  // ------------------------------------------------------------ board
  function drawBoard() {
    if (!boardEl) return;
    const rows = visible();
    if (!decisions.length) {
      mount(boardEl, card({
        body: emptyState({
          icon: 'users', title: 'No decisions on the board',
          message: 'Add the next thing waiting on a yes or no. Give it an owner as soon as you can.',
          action: button('Add a decision', () => decisionDialog(null), { variant: 'primary', size: 'sm', icon: 'plus' }),
        }),
      }));
      return;
    }
    mount(boardEl, h('div.board', COLUMNS.map((col) => {
      let items = rows.filter((d) => d.status === col.status).sort(byImportance);
      const total = items.length;
      const limited = (col.status === 'decided' || col.status === 'deferred') && !showAll.has(col.status) && total > 4;
      if (limited) items = items.slice(0, 4);
      return h('section', { class: ['board-col', `board-col-${col.status}`], 'aria-label': `${col.label}, ${plural(total, 'decision')}` },
        h('header.board-col-head',
          h('h2.board-col-title', col.label, h('span.board-count.num', total)),
          h('p.xs.subtle', col.hint)),
        total ? h('ul.board-list', items.map(decisionCard)) : h('p.board-empty.small.subtle', decisions.some((d) => d.status === col.status) ? 'Nothing here with these filters.' : col.empty),
        limited ? button(`Show all ${total}`, () => { showAll.add(col.status); drawBoard(); }, { size: 'sm', variant: 'ghost' }) : null);
    })));
  }

  function byImportance(a, b) {
    if (!!a.needs_president !== !!b.needs_president) return a.needs_president ? -1 : 1;
    if (a.due || b.due) return D.compareISO(a.due, b.due);
    return a.id - b.id;
  }

  function decisionCard(d) {
    const owner = d.owner_id != null ? store.personById(d.owner_id) : null;
    const closed = d.status === 'decided' || d.status === 'deferred';
    const move = selectEl(COLUMNS.map((c) => ({ value: c.status, label: c.label })), d.status, { 'aria-label': `Move "${d.title}" to`, class: 'input-sm board-move' });
    move.addEventListener('change', () => {
      const next = move.value;
      move.value = d.status;
      setStatus(d, next);
    });
    return h('li', { class: ['board-card', d.needs_president && !closed && 'needs-me'] },
      h('div.stack-xs',
        h('p.board-card-title', d.title),
        h('div.list-item-meta',
          d.needs_president && !closed ? chip('Needs you', { tone: 'accent', icon: 'flag' }) : null,
          d.portfolio ? chip(d.portfolio, { color: teamColor(d.portfolio), dot: true }) : null,
          owner ? chip(owner.name, { icon: 'users', title: owner.role ? `${owner.name}, ${owner.role}` : owner.name }) : (closed ? null : chip('No owner', { tone: 'warn' })),
          d.due && !closed ? dueChip(d.due) : null)),
      d.next_step ? h('p.small.muted', h('span.strong', 'Next: '), d.next_step) : null,
      h('div.board-card-actions',
        !closed && d.status === 'open' ? button('Delegate', () => delegateDialog(d), { size: 'sm', variant: 'secondary', icon: 'users' }) : null,
        !closed ? button('Decided', () => setStatus(d, 'decided'), { size: 'sm', variant: 'ghost', icon: 'check' }) : button('Reopen', () => setStatus(d, 'open'), { size: 'sm', variant: 'ghost', icon: 'repeat' }),
        h('span.spacer'),
        iconButton('mail', `Delegation message for "${d.title}"`, () => messageDialog(d), { size: 'sm' }),
        iconButton('edit', `Edit "${d.title}"`, () => decisionDialog(d), { size: 'sm' })),
      move);
  }

  async function setStatus(d, status) {
    if (status === d.status) return;
    if (status === 'delegated' && d.owner_id == null) { await delegateDialog(d); return; }
    const body = { status };
    if (status === 'decided') body.needs_president = 0;
    await api.update('decisions', d.id, body);
    store.emit('decisions');
    toast(status === 'decided' ? 'Marked as decided. One less to carry.' : `Moved to ${STATUS_LABEL[status]}.`, { tone: 'success' });
  }

  // ------------------------------------------------------------ dialogs
  function ownerOptions(portfolio) {
    const list = people().slice().sort((a, b) => (b.portfolio === portfolio) - (a.portfolio === portfolio) || a.name.localeCompare(b.name));
    return [{ value: '', label: 'No owner yet' }, ...list.map((p) => ({ value: p.id, label: `${p.name}${p.role ? ` (${p.role}${p.portfolio ? `, ${p.portfolio}` : ''})` : ''}` }))];
  }
  function toId(v) { return v === '' || v == null ? null : Number(v); }

  async function decisionDialog(d) {
    const editing = !!d;
    const result = await formDialog({
      title: editing ? 'Edit decision' : 'New decision',
      fields: [
        { name: 'title', label: 'What needs deciding', type: 'text', required: true, full: true, autofocus: true },
        { name: 'portfolio', label: 'Team', type: 'select', options: teamOptions('No team') },
        { name: 'status', label: 'Status', type: 'select', options: COLUMNS.map((c) => ({ value: c.status, label: c.label })) },
        { name: 'owner_id', label: 'Owner', type: 'select', options: ownerOptions(d ? d.portfolio : ''), parse: toId },
        { name: 'due', label: 'Needed by', type: 'date' },
        { name: 'needs_president', label: 'Only I can decide this', type: 'checkbox', full: true, hint: 'Leave it off if someone else could say yes. That is the point of the board.' },
        { name: 'next_step', label: 'Next step', type: 'text', full: true, placeholder: 'e.g. Priya confirms the venue by Sunday' },
        { name: 'notes', label: 'Context for the owner', type: 'textarea', rows: 3 },
      ],
      values: editing ? { ...d, needs_president: !!d.needs_president, owner_id: d.owner_id ?? '' } : { portfolio: '', status: 'open', needs_president: false, owner_id: '' },
      submitLabel: editing ? 'Save' : 'Add decision',
      size: 'lg',
      extraActions: editing ? (c) => [button('Delete', async () => {
        c.close(null);
        const ok = await confirmDialog({ title: 'Delete this decision?', message: `"${d.title}" will be removed from the board.`, confirmLabel: 'Delete', danger: true });
        if (!ok) return;
        await api.remove('decisions', d.id);
        store.emit('decisions');
        toast('Deleted.');
      }, { variant: 'ghost', icon: 'trash' })] : null,
      onSubmit: (v) => {
        const body = { ...v, title: v.title.trim(), needs_president: v.needs_president ? 1 : 0, next_step: v.next_step || '', notes: v.notes || '' };
        if (body.status === 'delegated' && body.owner_id == null) throw new Error('Pick an owner for a delegated decision, or move it to Open.');
        return editing ? api.update('decisions', d.id, body) : api.create('decisions', body);
      },
    });
    if (result) {
      store.emit('decisions');
      toast(editing ? 'Saved.' : 'Added to the board.', { tone: 'success' });
    }
  }

  /** The easy path: pick who, optionally set the next step, and the message is ready to copy. */
  async function delegateDialog(d) {
    if (!people().length) {
      toast('Add the person first, then delegate to them.', { tone: 'info' });
      personDialog(null);
      return;
    }
    const ownerSel = selectEl(ownerOptions(d.portfolio).slice(1), d.owner_id ?? people().slice().sort((a, b) => (b.portfolio === d.portfolio) - (a.portfolio === d.portfolio))[0].id, { 'aria-label': 'Delegate to' });
    const stepIn = h('input.input', { type: 'text', value: d.next_step || '', placeholder: 'What should they do first?', 'aria-label': 'Next step' });
    stepIn.value = d.next_step || '';
    const dueIn = h('input.input', { type: 'date', 'aria-label': 'Needed by' });
    dueIn.value = d.due || '';
    const keep = h('input.checkbox-input', { type: 'checkbox' });
    keep.checked = false;
    const ctrl = modal({
      title: 'Delegate this',
      description: d.title,
      size: 'md',
      body: h('div.stack',
        h('p.small.muted', 'You do not have to carry this one. Hand over the decision with a clear next step and ask for a written update.'),
        field('Who takes it', ownerSel),
        field('First step', stepIn),
        field('Needed by', dueIn),
        h('label.checkbox', keep, h('span', 'Still needs me before it is final'))),
      footer: (c) => [
        button('Cancel', () => c.close(null), { variant: 'ghost' }),
        button('Delegate and write the message', async () => {
          await api.update('decisions', d.id, {
            owner_id: Number(ownerSel.value), status: 'delegated', next_step: stepIn.value.trim(), due: dueIn.value || null, needs_president: keep.checked ? 1 : 0,
          });
          store.emit('decisions');
          c.close(true);
        }, { variant: 'primary' }),
      ],
    });
    const done = await ctrl.result;
    if (done) {
      const fresh = (await api.one('decisions', d.id).catch(() => null)) || d;
      toast('Delegated. The message is ready to copy.', { tone: 'success' });
      messageDialog(fresh);
    }
  }

  function messageDialog(d) {
    const me = readProfile(store.get('settings'), local.get('profile', null)).name;
    const sel = selectEl([{ value: '', label: 'Choose a person' }, ...people().map((p) => ({ value: p.id, label: p.name }))], d.owner_id ?? '', { 'aria-label': 'Message to' });
    const out = h('div');
    const redraw = () => mount(out, copyBlock(delegationMessage({ decision: d, person: store.personById(sel.value), me }),
      { label: 'Copy message', rows: 11, success: 'Message copied. Paste it into WhatsApp or email.' }));
    sel.addEventListener('change', redraw);
    redraw();
    modal({
      title: 'Delegation message',
      description: 'Edit it if you like, then send it yourself. Compass never sends anything.',
      size: 'lg',
      body: h('div.stack', field('To', sel), out),
    });
  }

  // ------------------------------------------------------------ teams
  async function teamsDialog() {
    const saved = await formDialog({
      title: 'Your club teams',
      description: 'One team per line, for example Events or Finance. Decisions and people can be sorted by team. Renaming a team does not change decisions that already use the old name.',
      fields: [{ name: 'teams', label: 'Teams', type: 'textarea', rows: 7, full: true, autofocus: true }],
      values: { teams: configuredTeams().join('\n') },
      onSubmit: async (v) => {
        const list = v.teams.split(/\r?\n/).map((x) => x.trim()).filter(Boolean);
        await saveSettings({ club: { teams: list } });
        return true;
      },
    });
    if (saved) toast('Teams saved.', { tone: 'success' });
  }

  // ------------------------------------------------------------ people
  function drawPeople() {
    const rows = people();
    if (!rows.length) {
      mount(peopleHost, emptyState({
        icon: 'users', compact: true, title: 'No one here yet',
        message: 'Add your directors and associates once. Delegating then takes two clicks.',
        action: button('Add a person', () => personDialog(null), { variant: 'primary', size: 'sm', icon: 'plus' }),
      }));
      return;
    }
    const groups = [...teams(), ''].map((p) => ({ portfolio: p, rows: rows.filter((r) => (r.portfolio || '') === p) })).filter((g) => g.rows.length);
    const load = (id) => decisions.filter((d) => d.owner_id === id && ['delegated', 'waiting', 'open'].includes(d.status)).length;
    mount(peopleHost, h('div.stack',
      groups.map((g) => h('div.stack-xs',
        h('h3.h4', g.portfolio ? chip(g.portfolio, { color: teamColor(g.portfolio), dot: true }) : 'No team set'),
        h('ul.list', g.rows.map((p) => h('li.list-item',
          h('div.list-item-main',
            h('span.list-item-title', p.name),
            h('div.list-item-meta',
              p.role ? chip(p.role) : null,
              p.email ? h('span.wrap-anywhere', p.email) : null,
              load(p.id) ? chip(`${plural(load(p.id), 'decision')} with them`, { tone: 'info' }) : null,
              p.notes ? h('span', p.notes) : null)),
          h('div.list-item-actions',
            iconButton('edit', `Edit ${p.name}`, () => personDialog(p), { size: 'sm' }),
            iconButton('trash', `Remove ${p.name}`, () => removePerson(p), { size: 'sm' })))))))));
  }

  async function personDialog(p) {
    const editing = !!p;
    const roles = ROLES.includes(p && p.role) || !(p && p.role) ? ROLES : [...ROLES, p.role];
    const saved = await formDialog({
      title: editing ? `Edit ${p.name}` : 'Add a person',
      fields: [
        { name: 'name', label: 'Name', type: 'text', required: true, autofocus: true, full: true },
        { name: 'portfolio', label: 'Team', type: 'select', options: teamOptions('Not set') },
        { name: 'role', label: 'Role', type: 'select', options: roles },
        { name: 'email', label: 'Email', type: 'email', full: true },
        { name: 'notes', label: 'Notes', type: 'textarea', rows: 2, hint: 'Anything that helps you hand work over well, such as when they are free.' },
      ],
      values: editing ? p : { portfolio: '', role: 'Lead' },
      submitLabel: editing ? 'Save' : 'Add person',
      onSubmit: (v) => {
        const body = { ...v, name: v.name.trim(), email: v.email || '', notes: v.notes || '' };
        return editing ? api.update('people', p.id, body) : api.create('people', body);
      },
    });
    if (saved) {
      store.emit('people');
      await onPeople();
      toast(editing ? 'Saved.' : `${saved.name} added. You can delegate to them now.`, { tone: 'success' });
    }
  }

  async function removePerson(p) {
    const n = decisions.filter((d) => d.owner_id === p.id).length;
    const ok = await confirmDialog({
      title: `Remove ${p.name}?`,
      message: n ? `${plural(n, 'decision')} will lose its owner. They stay on the board.` : 'They will be removed from the list.',
      confirmLabel: 'Remove', danger: true,
    });
    if (!ok) return;
    await api.remove('people', p.id);
    await onPeople();
    store.emit('decisions');
    toast('Removed.');
  }
}
