// termbanner.js: the line at the top of Today that offers a new term once the last one is over (GET /api/terms
// says `prompt`). The element stays hidden until then. Create it once per page: it asks the server when made.

import { api } from './api.js';
import { currentDay } from './store.js';
import { h, mount, button, icon, local } from './ui.js';
import { openNewTerm } from './newterm.js';
import { snoozeRecord, isSnoozed } from './termkit.js';

const SNOOZE = 'termBannerSnooze';

export function termBanner() {
  const box = h('div.callout.callout-accent.term-banner', { hidden: true, role: 'region', 'aria-label': 'New term' });

  async function check() {
    let terms;
    try { terms = await api.get('terms', undefined, { quiet: true }); } catch { return; }
    const end = (terms.current && terms.current.end) || '';
    box.hidden = !terms.prompt || isSnoozed(local.get(SNOOZE), currentDay(), end);
    if (box.hidden) return;
    const name = terms.current && terms.current.name;
    mount(box,
      h('div.row', icon('info'), h('span', `${name || 'The term'} has ended. Archive what is finished and set the new dates.`)),
      h('div.row',
        button('Start a new term', () => openNewTerm({ onDone: check }), { size: 'sm', variant: 'primary' }),
        button('Not now', () => { local.set(SNOOZE, snoozeRecord(currentDay(), end)); box.hidden = true; },
          { size: 'sm', variant: 'ghost', title: 'Hide this for 14 days' })));
  }

  check();
  return box;
}
