// updatebanner.js: a small, dismissible "Compass X.Y.Z is available - Download" note in the sidebar.
// It only tells; the link opens the release page in a new tab. The server decides (GET /api/update) and caches
// the GitHub answer for a day, so this costs nothing when offline.

import { api } from './api.js';
import { h, icon, local } from './ui.js';
import { bannerFor } from './updatekit.js';

const DISMISS_KEY = 'updateDismissed';

function dismissButton(onClick) {
  return h('button.update-banner-close', { type: 'button', 'aria-label': 'Dismiss', title: 'Dismiss', onclick: onClick },
    icon('x', { size: 14 }));
}

/** Fetch the update status and, if a newer release exists, put the banner at the top of the sidebar footer. */
export async function initUpdateBanner(sidebarEl) {
  let info;
  try {
    info = await api.get('update', undefined, { quiet: true });
  } catch {
    return;
  }
  const banner = bannerFor(info, local.get(DISMISS_KEY, null));
  const foot = sidebarEl && sidebarEl.querySelector('.sidebar-foot');
  if (!banner || !foot) return;
  const box = h('div.update-banner', { role: 'status' },
    h('span.update-banner-text', banner.text),
    h('a.update-banner-link', { href: banner.url, target: '_blank', rel: 'noopener noreferrer' }, 'Download', icon('external', { size: 12 })),
    dismissButton(() => {
      local.set(DISMISS_KEY, banner.version);
      box.remove();
    }));
  foot.prepend(box);
}
