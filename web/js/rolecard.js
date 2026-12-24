// rolecard.js: the card in Settings > General that changes the role and picks which pages show. Changing the role
// asks before applying its usual pages, and nothing is ever deleted.

import { saveSettings } from './api.js';
import { store } from './store.js';
import { h, mount, selectEl, switchEl, confirmDialog, toast } from './ui.js';
import { navigate } from './app.js';
import { HIDEABLE_PAGES, modulesOf } from './modulekit.js';
import { ROLE_CHOICES, roleOf, rolePatch, words } from './rolekit.js';

const PAGE_LABELS = { triage: 'Triage', study: 'Study', focus: 'Focus', review: 'Weekly review' };
const pageLabel = (name) => (name === 'courses' ? words(store.get('settings')).page : PAGE_LABELS[name]);
const hiddenNow = () => store.get('settings')?.hidden_pages || [];
const sameList = (a, b) => [...a].sort().join() === [...b].sort().join();

async function save(partial) {
  try {
    await saveSettings(partial);
    return true;
  } catch (err) {
    toast(err.message || 'That did not save.', { tone: 'error' });
    return false;
  }
}

export function roleCard() {
  const box = h('div');

  async function changeRole(role) {
    const settings = store.get('settings') || {};
    if (role === roleOf(settings)) return;
    const patch = rolePatch(settings, role);
    const moreModules = JSON.stringify(patch.modules) !== JSON.stringify(modulesOf(settings));
    let apply = false;
    if (moreModules || !sameList(patch.hidden_pages, hiddenNow())) {
      const hidden = patch.hidden_pages.map(pageLabel);
      apply = await confirmDialog({
        title: 'Change which pages show too?',
        message: `${hidden.length ? `The usual setup for this hides ${hidden.join(' and ')}.` : 'The usual setup for this shows every page.'}${moreModules ? ' It also switches on the Research section.' : ''} Nothing is deleted either way.`,
        confirmLabel: 'Change pages', cancelLabel: 'Keep my pages',
      });
    }
    if (await save(apply ? patch : { role })) {
      toast('Saved.', { tone: 'success' });
      if (apply && moreModules) { navigate('#/settings?section=general'); return; }   // the section switches changed too
    }
    draw();
    box.querySelector('select')?.focus();
  }

  function draw() {
    const settings = store.get('settings') || {};
    const choice = selectEl(ROLE_CHOICES, roleOf(settings), { 'aria-label': 'What you use Compass for', style: 'max-width:200px' });
    choice.addEventListener('change', () => changeRole(choice.value));
    mount(box,
      h('div.setting-row',
        h('div.setting-text', h('span.setting-label', 'What you use Compass for'),
          h('span.setting-hint', 'Sets the wording and which pages usually show. Your data stays as it is.')),
        h('div.setting-control', choice)),
      h('div.setting-row',
        h('div.setting-text', h('span.setting-label', 'Pages to show'),
          h('span.setting-hint', 'Today, Calendar, Tasks and Settings always show. A hidden page keeps its data.')),
        h('div.setting-control.role-pages', HIDEABLE_PAGES.map((name) => switchEl(pageLabel(name), !hiddenNow().includes(name), async (on, input) => {
          const next = on ? hiddenNow().filter((p) => p !== name) : [...hiddenNow(), name];
          if (!await save({ hidden_pages: next })) input.checked = !on;
        })))));
  }

  draw();
  return box;
}
