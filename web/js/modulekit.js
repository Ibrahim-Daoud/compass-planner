// modulekit.js: which optional parts of Compass are switched on. Pure functions, no DOM.
// Settings hold modules = { club, career, research, prayer, work } (all false for a new user). The Club module is the
// `club` category and view; `work` is the Work hours view.

/** Route name -> the module that has to be on for it to show. Other routes always show. */
export const ROUTE_MODULE = { club: 'club', career: 'career', work: 'work' };

/** Task/event category -> the module that has to be on for it to be offered. */
export const CATEGORY_MODULE = { club: 'club', career: 'career', research: 'research' };

export const MODULE_LABELS = { club: 'Club', career: 'Career', research: 'Research', prayer: 'Prayer times', work: 'Work hours' };

export function modulesOf(settings) {
  const m = settings && typeof settings.modules === 'object' && settings.modules ? settings.modules : {};
  return { club: !!m.club, career: !!m.career, research: !!m.research, prayer: !!m.prayer, work: !!m.work };
}

export function moduleOn(settings, name) {
  return !!modulesOf(settings)[name];
}

/** Prayer times are in use: the module is on, or the daily blocks were switched on before the module existed. */
export function prayerShown(settings) {
  return moduleOn(settings, 'prayer') || !!(settings && settings.prayer_blocks);
}

/** What to save when a module switch changes. Turning prayer times on or off also turns their daily blocks on or off. */
export function prayerPatch(settings, modules) {
  if (!!modules.prayer === moduleOn(settings, 'prayer')) return { modules };
  return { modules, prayer_blocks: !!modules.prayer };
}

/** Pages the `hidden_pages` setting may hide. Today, Calendar, Tasks and Settings always show. */
export const HIDEABLE_PAGES = ['triage', 'courses', 'study', 'focus', 'review'];

export function pageHidden(routeName, settings) {
  const hidden = settings && Array.isArray(settings.hidden_pages) ? settings.hidden_pages : [];
  return HIDEABLE_PAGES.includes(routeName) && hidden.includes(routeName);
}

export function routeVisible(routeName, settings) {
  if (pageHidden(routeName, settings)) return false;
  const need = ROUTE_MODULE[routeName];
  return !need || moduleOn(settings, need);
}

export function categoryVisible(category, settings) {
  const need = CATEGORY_MODULE[category];
  return !need || moduleOn(settings, need);
}

/** Keep the categories the user can pick. `keep` is a category that must stay (the one a task already has). */
export function visibleCategories(options, settings, keep = null) {
  return options.filter((o) => o.value === keep || categoryVisible(o.value, settings));
}

/** The Commitment lane of Today holds research and club tasks: show it when either module is on. */
export function commitmentLaneVisible(settings) {
  return moduleOn(settings, 'club') || moduleOn(settings, 'research');
}
