// Today: the page opened every day.
// Three priority slots (academic / commitment / optional), MVD mode, today's fixed
// schedule with attendance, suggested blocks, overdue items with realistic reschedule,
// the next 7 days, courses to watch, and the "Start here" onboarding card.
// Data: GET /api/today?date= (first paint may reuse the bootstrap payload).

import { api, asList, saveSettings } from '../api.js';
import { store, currentDay, withoutArchived } from '../store.js';
import {
  h, mount, button, iconButton, linkButton, chip, card, pageHeader, emptyState, errorState, loading,
  toast, modal, formDialog, switchEl, segmented, icon, progressBar, categoryColor, riskChip, courseChip, dueChip, assessmentDueChip,
  debounce, local, plural, labelFor, input, ASSESSMENT_TYPES, TASK_KINDS,
} from '../ui.js';
import { words, roleOf, capital, onboardingFor, roleReason, isStudyKind, todayThree, commitmentWords } from '../rolekit.js';
import { todayTeaching } from '../teachkit.js';
import { termBanner } from '../termbanner.js';
import * as D from '../dates.js';
import { currentSession, onFocusChange } from './focus.js';
import { rescheduleSummary, isReviewDay, courseAbsences, attendanceClick, nextPrayer, onboardingDone, markedToast, statusesToRestore } from '../todaykit.js';
import { restoreOccurrence, movedChip } from '../occurrences.js';
import { occurrenceOf, skippedLabel } from '../occurrencekit.js';
import * as MC from '../moodlecardkit.js';
import * as IK from '../inboundkit.js';
import { examsAhead, studyPlan, studyOnly } from '../examkit.js';
import { runwayOffer, runwayResult } from '../alertskit.js';
import { openProposal } from '../tell.js';
import { openMoodleCheck } from '../moodlediff.js';
import {
  taskMeta, reasonsList, scorePill, completeTask, reopenTask, rescheduleTask, saveDayPlan,
  focusHref, quickAdd, openTaskDialog, checkButton,
} from '../taskkit.js';
import { commitmentLaneVisible, moduleOn, routeVisible } from '../modulekit.js';

const LANES = [
  { key: 'academic', num: 1, get label() { return words(store.get('settings')).mainWork; }, color: 'var(--cat-academic)', cats: ['academic'] },
  { key: 'commitment', num: 2, label: 'Commitment', color: 'var(--cat-research)', cats: ['research', 'club'] },
  { key: 'optional', num: 3, label: 'Optional', color: 'var(--cat-career)', cats: ['career', 'competition', 'personal', 'opportunity'] },
];

const LOAD = {
  light: { label: 'Light day', color: 'var(--success)', line: 'Room to breathe today.' },
  normal: { label: 'Normal day', color: 'var(--info)', line: 'A steady day. Three priorities at most.' },
  heavy: { label: 'Heavy day', color: 'var(--warn)', line: 'A demanding day. Keep it to the essentials.' },
};

// The bootstrap payload is only good for the first Today render after boot; after that, always fetch.
let bootPayloadUsed = false;

const REFRESH_TOPICS = ['tasks', 'dayplan', 'attendance', 'events', 'assessments', 'courses', 'settings', 'focus'];

const isStudent = () => roleOf(store.get('settings')) === 'student';
/** Whether a fixed item asks for attendance: a required class of a course the user takes, or one with no course. */
const takesAttendance = (f) => f.required && (!f.course_id || isStudyKind(store.courseById(f.course_id)?.kind));

export async function render(root, ctx) {
  const requested = ctx.query.get('date');
  const dateParam = requested && D.isDateStr(requested) && requested !== currentDay() ? requested : null;
  const ui = { expanded: new Set(), showAllUpcoming: false };
  let p = null; // current /api/today payload
  let extras = { focus: [], tomorrowPlan: null };
  let lastLoad = 0;
  let inbound = null; // GET /api/inbound: exams found in email and announcements, and proposals waiting (V3 steps 7-9)
  let moodle = null; // GET /api/moodle/daily: what the daily Moodle check did (V3 step 6), or null
  let exams = []; // the exams, midterms and finals ahead, with their study sessions (examkit.examsAhead)
  let studyTasks = []; // every study task, for the day-by-day plan (examkit.studyPlan)
  let unplanned = null; // the offer to plan sessions for exams that never got any (GET /api/runway)

  const clearedKey = (day) => `today.cleared.${day}`;
  const getCleared = () => new Set(p ? local.get(clearedKey(p.date), []) : []);
  const setCleared = (set) => local.set(clearedKey(p.date), [...set]);

  async function fetchPayload() {
    const cached = store.get('todayPayload');
    const firstAfterBoot = !bootPayloadUsed;
    bootPayloadUsed = true;
    if (firstAfterBoot && !dateParam && !p && cached && !cached.stale
      && Date.now() - (cached.fetchedAt || 0) < 60000 && cached.date === currentDay()) {
      return cached;
    }
    return api.get('today', dateParam ? { date: dateParam } : undefined);
  }

  async function fetchExtras(payload) {
    if (payload.mode !== 'mvd') return { focus: [], tomorrowPlan: null };
    const tomorrow = D.addDays(payload.date, 1);
    const [focus, tomorrowPlan] = await Promise.all([
      api.get('focus', { from: payload.date, to: payload.date }, { quiet: true }).then(asList).catch(() => []),
      api.get(`dayplans/${tomorrow}`, undefined, { quiet: true }).catch(() => null),
    ]);
    return { focus, tomorrowPlan };
  }

  async function refresh({ quiet = false } = {}) {
    if (!quiet || !p) mount(root, pageHeader({ title: 'Today', eyebrow: D.greeting() }), loading('Loading your day', { lines: 5 }));
    const hadPayload = Boolean(p);
    try {
      const payload = await fetchPayload();
      const ex = await fetchExtras(payload);
      if (ctx.signal.aborted) return;
      p = payload;
      extras = ex;
      lastLoad = Date.now();
      draw();
      loadOnboarding();
      loadMoodle();
      loadInbound();
      loadExams();
    } catch (err) {
      console.error('Today failed to load or draw', err);
      if (ctx.signal.aborted) return;
      if (hadPayload) {
        toast('Could not refresh Today. Showing what was loaded before.', { tone: 'warn' });
      } else {
        mount(root, pageHeader({ title: 'Today', eyebrow: D.greeting() }),
          errorState(err, () => refresh(), { title: 'Today did not load.' }));
      }
    }
  }

  // The card read at boot does not know what has been added since (a course, class times, a dated task).
  async function loadOnboarding() {
    const ob = store.get('onboarding');
    if (!ob || ob.complete) return;
    try {
      const fresh = (await api.get('bootstrap', undefined, { quiet: true })).onboarding;
      if (!ctx.signal.aborted && fresh) store.set('onboarding', fresh);
    } catch { /* the card stays as it was */ }
  }

  const banner = termBanner();
  const softRefresh = debounce(() => refresh({ quiet: true }), 150);
  for (const t of REFRESH_TOPICS) store.on(t, softRefresh, { signal: ctx.signal });
  store.on('onboarding', () => { if (p) draw(); }, { signal: ctx.signal });
  // "Focus 25 min" reads "Resume focus" while a session runs, so redraw when one starts or ends.
  const offFocus = onFocusChange(() => { if (p) draw(); });
  const timer = setInterval(() => refresh({ quiet: true }), 5 * 60 * 1000);
  const onVisible = () => {
    if (document.visibilityState === 'visible' && Date.now() - lastLoad > 2 * 60 * 1000) refresh({ quiet: true });
  };
  document.addEventListener('visibilitychange', onVisible);

  await refresh();

  return () => {
    clearInterval(timer);
    softRefresh.cancel();
    offFocus();
    document.removeEventListener('visibilitychange', onVisible);
  };

  // ------------------------------------------------------------- drawing
  function draw() {
    const scrollY = window.scrollY;
    mount(root, banner, header(), p.mode === 'mvd' ? mvdView() : normalView());
    window.scrollTo(0, scrollY);
  }

  function nowStr() {
    return p.now || D.now();
  }

  function isPast() {
    return p.date < currentDay(nowStr());
  }

  function isFuture() {
    return p.date > currentDay(nowStr());
  }

  // -------------------------------------------------------------- header
  function header() {
    const day = p.date;
    const load = LOAD[p.load && p.load.level] || LOAD.normal;
    const eyebrow = p.is_today ? D.greeting(nowStr()) : (isPast() ? 'Looking back' : 'Planning ahead');
    const subtitle = p.mode === 'mvd' ? 'Minimum viable day. Four small things, and the day counts.' : load.line;
    const go = (d) => { location.hash = d && d !== currentDay() ? `#/today?date=${d}` : '#/today'; };

    const mvdSwitch = switchEl('Minimum viable day', p.mode === 'mvd', async (on, box) => {
      box.disabled = true;
      try {
        await saveDayPlan(day, { mode: on ? 'mvd' : 'normal' });
        toast(on ? 'Minimum viable day. These four are enough.' : 'Back to a normal day.', { tone: 'success' });
      } catch (err) {
        box.checked = !on;
        toast(err.message, { tone: 'error' });
      } finally {
        box.disabled = false;
      }
    });

    const nav = h('div.today-datenav', { role: 'group', 'aria-label': 'Change day' },
      iconButton('chevron-left', 'Previous day', () => go(D.addDays(day, -1)), { size: 'sm' }),
      p.is_today ? null : button('Today', () => go(null), { size: 'sm', variant: 'ghost' }),
      iconButton('chevron-right', 'Next day', () => go(D.addDays(day, 1)), { size: 'sm' }));

    const capacity = p.capacity_min != null ? chip(`Plan up to ${D.durationLabel(p.capacity_min)}`, {
      icon: 'clock',
      title: `${Math.round((store.setting('max_planned_ratio', 0.6)) * 100)}% of ${D.durationLabel(p.free_min || 0)} free time. The rest stays free on purpose.`,
    }) : null;

    const energy = h('div.row-tight', { title: '1 = drained, 5 = great. Low energy suggests a minimum viable day.' },
      h('span.small.muted', 'Energy'),
      segmented({
        label: 'Energy today',
        size: 'sm',
        options: [1, 2, 3, 4, 5].map((n) => ({ value: n, label: String(n) })),
        value: p.plan && p.plan.energy,
        onChange: async (v) => {
          try {
            await saveDayPlan(day, { energy: Number(v) });
          } catch (err) {
            toast(err.message, { tone: 'error' });
          }
        },
      }));

    const reasons = p.load && p.load.reasons && p.load.reasons.length && p.load.level === 'heavy'
      ? h('div.callout', icon('info'), h('div.stack-xs', h('span.strong', 'Why today is heavy'), reasonsList(p.load.reasons)))
      : null;

    const mvdHint = p.mvd_suggested && p.mode !== 'mvd' && !isPast()
      ? h('div.callout.callout-accent', icon('leaf'),
        h('div.stack-sm.grow',
          h('span', 'Low on energy or time? A minimum viable day is still a complete day.'),
          h('div', button('Switch to minimum viable day', () => saveDayPlan(day, { mode: 'mvd' }), { size: 'sm', variant: 'secondary' }))))
      : null;

    return h('div.stack', { style: { marginBottom: 'var(--s-24)' } },
      pageHeader({
        eyebrow,
        title: D.formatDate(day, 'long'),
        subtitle,
        actions: [nav, mvdSwitch, button('New task', () => quickAdd({ planned_date: day }), { icon: 'plus', variant: 'primary', size: 'sm', title: 'New task (n)' })],
      }),
      h('div.today-head-chips',
        chip(load.label, { color: load.color, dot: true, className: 'chip-lg', title: ((p.load && p.load.reasons) || []).map((r) => roleReason(r, store.get('settings'))).join(' · ') || null }),
        capacity,
        h('span.spacer'),
        isPast() ? null : energy),
      reasons,
      mvdHint,
      p.mode === 'mvd' ? null : onboardingCard());
  }

  // ---------------------------------------------------------- onboarding
  function onboardingCard() {
    const ob = store.get('onboarding');
    if (!ob || ob.complete || ob.dismissed || !Array.isArray(ob.items)) return null;
    const stored = store.setting('onboarding', {}) || {};

    async function persist(nextItems, dismissed = !!stored.dismissed) {
      const items = nextItems.map((i) => ({ key: i.key, done: !!i.manual }));
      await saveSettings({ onboarding: { ...stored, items, dismissed } });
      const merged = nextItems.map((i) => ({ ...i, done: !!i.manual || !!i.auto }));
      const done = merged.filter((i) => i.done).length;
      store.set('onboarding', { ...ob, items: merged, done_count: done, complete: dismissed || done === merged.length, dismissed });
    }

    const storedDone = onboardingDone(stored);
    const items = ob.items
      .filter((i) => i.key !== 'club_people' || moduleOn(store.get('settings'), 'club'))
      .map((i) => ({ ...i, manual: storedDone.get(i.key) || false }));
    const shown = onboardingFor(items, store.get('settings'), {
      hasContainers: store.courses().length > 0, club: moduleOn(store.get('settings'), 'club'),
    });
    const done = shown.filter((i) => i.done).length;
    if (!isStudent() && done === shown.length) return null;       // the server still counts the study items

    return card({
      title: 'Start here',
      subtitle: 'A few things Compass needs to plan well. Any order, whenever it suits you.',
      tone: 'accent',
      actions: [h('span.small.muted.num', `${done} of ${shown.length}`)],
      body: h('div.stack-sm',
        progressBar(done, shown.length, { label: 'Setup progress' }),
        h('ul.onboard-list', shown.map((item) => {
          const toggle = h('button.check-btn', {
            type: 'button',
            'aria-pressed': String(!!item.done),
            disabled: item.auto,
            title: item.auto ? 'Compass found this in your data' : (item.done ? 'Mark as not done' : 'Mark as done'),
            'aria-label': `${item.label}: ${item.done ? 'done' : 'not done'}`,
            onClick: async () => {
              (item.source || item).manual = !item.done;
              try { await persist(items); } catch (err) { toast(err.message, { tone: 'error' }); }
            },
          }, icon('check', { size: 12 }));
          return h('li', { class: ['onboard-item', item.done && 'is-done'] },
            toggle,
            h('a', { href: item.link || '#/today' }, item.label),
            item.done ? null : icon('chevron-right', { size: 14, className: 'subtle' }));
        }))),
      footer: h('div.row-between',
        h('span.small.muted', 'Missing details are fine. Compass works with what it has.'),
        button('Hide this card', async () => {
          await persist(items, true);
          toast(`Hidden. You can finish setup any time from ${routeVisible('triage', store.get('settings')) ? 'Triage and ' : ''}Settings.`);
        }, { variant: 'ghost', size: 'sm' })),
    });
  }

  // -------------------------------------------------------------- normal
  function normalView() {
    const cleared = getCleared();
    return h('div.layout-split',
      h('div.stack-lg',
        examsCard(),
        studyPlanCard(),
        inboundCard(),
        moodleCard(),
        pastDueCard(),
        reviewDayCard(),
        teachingCard(),
        canStopCard(cleared),
        h('section.stack', { 'aria-labelledby': 'three-title' },
          h('div.row-between',
            h('div.stack-xs',
              h('h2.h3#three-title', three().title),
              h('p.small.muted', three().hint)),
            unpinnedCount() ? button('Keep these', keepAll, { size: 'sm', variant: 'ghost', icon: 'pin', title: 'Pin the suggested tasks for today' }) : null),
          h('div.slots', three().lanes.map((lane) => slotCard(lane, cleared)))),
        blocksCard(cleared),
        overdueCard()),
      h('div.stack-lg',
        scheduleCard(),
        upcomingCard(),
        riskCard()));
  }

  function three() {
    return todayThree(store.get('settings'), shownLanes());
  }

  /** The Commitment lane (research and club tasks) is left out until one of those modules is on. */
  function shownLanes() {
    return LANES.filter((l) => l.key !== 'commitment' || commitmentLaneVisible(store.get('settings')));
  }

  function unpinnedCount() {
    if (isPast()) return 0;
    const cleared = getCleared();
    return shownLanes().filter((l) => {
      const pick = p.picks && p.picks[l.key];
      if (!pick || pick.pinned || cleared.has(l.key)) return false;
      return !(l.key === 'optional' && p.optional_paused);
    }).length;
  }

  async function keepAll() {
    const cleared = getCleared();
    const body = {};
    for (const l of shownLanes()) {
      const pick = p.picks && p.picks[l.key];
      if (!pick || pick.pinned || cleared.has(l.key)) continue;
      if (l.key === 'optional' && p.optional_paused) continue;
      body[`${l.key}_task_id`] = pick.task.id;
    }
    if (!Object.keys(body).length) return;
    await saveDayPlan(p.date, body);
    toast('Pinned for today. Swap any of them whenever plans change.', { tone: 'success' });
  }

  async function pin(lane, task) {
    const cleared = getCleared();
    if (cleared.delete(lane)) setCleared(cleared);
    await saveDayPlan(p.date, { [`${lane}_task_id`]: task.id });
  }

  async function unpin(lane) {
    await saveDayPlan(p.date, { [`${lane}_task_id`]: null });
  }

  async function completeFromSlot(lane, pick) {
    // Pin first, so finishing never pulls the next task into the slot automatically.
    if (!pick.pinned) await saveDayPlan(p.date, { [`${lane}_task_id`]: pick.task.id });
    await completeTask(pick.task);
  }

  function focusRunning() { return Boolean(currentSession()); }

  function startFocus(lane, pick, minutes) {
    return async () => {
      if (focusRunning()) { location.hash = '#/focus'; return; } // one session at a time: go back to it
      try {
        if (lane && !pick.pinned && !isPast()) await saveDayPlan(p.date, { [`${lane}_task_id`]: pick.task.id });
      } catch { /* focusing still works without the pin */ }
      location.hash = focusHref(pick.task, minutes);
    };
  }

  function slotShell(lane, cls, ...children) {
    return h('article', { class: ['slot', cls], style: { '--slot-color': lane.color }, 'aria-label': `Priority ${lane.num}: ${lane.label}` },
      ...children);
  }

  function slotLabel(lane, extra) {
    return h('div.slot-head',
      h('span.slot-label', h('span.slot-num', String(lane.num)), lane.label),
      extra ? h('div.row-tight', extra) : null);
  }

  function slotCard(lane, cleared) {
    const pick = p.picks ? p.picks[lane.key] : null;
    const suggestions = (p.suggestions && p.suggestions[lane.key]) || [];
    const isCleared = cleared.has(lane.key) && !(pick && pick.pinned);
    const paused = lane.key === 'optional' && p.optional_paused && !(pick && pick.pinned);
    const expanded = ui.expanded.has(lane.key);
    const toggleOptions = () => {
      if (expanded) ui.expanded.delete(lane.key); else ui.expanded.add(lane.key);
      draw();
    };

    if (paused) {
      return slotShell(lane, 'slot-paused',
        slotLabel(lane, chip('Paused', { icon: 'leaf' })),
        h('div.stack-xs',
          h('p.strong', roleReason(p.optional_paused, store.get('settings'))),
          h('p.small.muted', 'Rest counts as progress. It comes back on lighter days.')),
        isPast() ? null : h('div.slot-actions',
          button('Pick one anyway', () => pickTaskDialog(lane), { size: 'sm', variant: 'ghost' })));
    }

    if (isCleared) {
      return slotShell(lane, 'slot-empty',
        slotLabel(lane),
        h('p.muted', 'Left open today. That is allowed.'),
        h('div.slot-actions',
          button('Pick a task', () => { cleared.delete(lane.key); setCleared(cleared); draw(); }, { size: 'sm', variant: 'ghost' })));
    }

    if (!pick) {
      const empty = {
        academic: isStudent()
          ? ['Nothing academic is waiting.', 'If that feels wrong, Triage will find what is missing.', routeVisible('triage', store.get('settings')) ? linkButton('Open Triage', '#/triage', { size: 'sm', variant: 'ghost' }) : null]
          : [`No ${lane.label.toLowerCase()} task is waiting.`, 'Add one when something comes up.', null],
        commitment: [commitmentWords(store.get('settings')).empty, 'Add one if you promised something to someone.', null],
        optional: ['Nothing optional today.', 'Enjoy the space, or add something small.', null],
      }[lane.key];
      return slotShell(lane, 'slot-empty',
        slotLabel(lane),
        h('div.stack-xs', h('p.strong', empty[0]), h('p.small.muted', empty[1])),
        isPast() ? null : h('div.slot-actions',
          empty[2],
          button('Add task', () => quickAdd({ planned_date: p.date, category: lane.cats[0] }), { size: 'sm', variant: 'ghost', icon: 'plus' })));
    }

    const task = pick.task;
    if (pick.done || task.status === 'done') {
      return slotShell(lane, 'slot-done',
        slotLabel(lane, chip('Done', { tone: 'success', icon: 'check' })),
        h('div.slot-main',
          h('div.grow',
            h('p.slot-title', task.title),
            h('div.slot-meta', taskMeta(task, { now: nowStr(), showDue: false })))),
        h('div.slot-actions',
          button('Undo', async () => { await reopenTask(task); }, { size: 'sm', variant: 'ghost' })));
    }

    const others = suggestions.filter((s) => s.task.id !== task.id);
    const blockMin = store.setting('block_min', 25);
    return slotShell(lane, null,
      slotLabel(lane, [
        pick.pinned ? chip('Chosen', { tone: 'accent', icon: 'pin' }) : h('span.slot-suggested', 'Suggested'),
        scorePill(pick.score),
      ]),
      h('div.slot-main',
        isPast() ? null : h('button.check-btn', {
          type: 'button',
          'aria-pressed': 'false',
          'aria-label': `Mark "${task.title}" done`,
          title: 'Mark done',
          onClick: async (e) => {
            const b = e.currentTarget;
            b.disabled = true;
            b.setAttribute('aria-pressed', 'true');
            try { await completeFromSlot(lane.key, pick); } catch (err) {
              b.disabled = false;
              b.setAttribute('aria-pressed', 'false');
              toast(err.message, { tone: 'error' });
            }
          },
        }, icon('check', { size: 12 })),
        h('div.grow.stack-xs',
          h('button.task-title-btn.slot-title', { type: 'button', onClick: () => openTaskDialog(task), title: 'Edit task' }, task.title),
          h('div.slot-meta', taskMeta(task, { now: nowStr(), showCategory: lane.key !== 'academic' })),
          reasonsList(pick.reasons))),
      isPast() ? null : h('div.slot-actions',
        button(focusRunning() ? 'Resume focus' : `Focus ${blockMin} min`, startFocus(lane.key, pick, blockMin), { size: 'sm', variant: 'primary', icon: 'play' }),
        pick.pinned ? null : button('Keep it', () => pin(lane.key, task), { size: 'sm', icon: 'pin', title: 'Pin this as today\'s choice' }),
        button(expanded ? 'Close options' : 'Swap', toggleOptions, {
          size: 'sm', variant: 'ghost', icon: 'swap', attrs: { 'aria-expanded': String(expanded) },
        }),
        button('Not today', () => notTodayDialog(lane, pick), { size: 'sm', variant: 'ghost', icon: 'arrow-right', title: 'Move this to another day' }),
        h('span.spacer'),
        pick.pinned
          ? button('Unpin', () => unpin(lane.key), { size: 'sm', variant: 'ghost', title: 'Go back to the suggestion' })
          : null,
        button('Leave empty', () => { cleared.add(lane.key); setCleared(cleared); draw(); }, {
          size: 'sm', variant: 'ghost', title: 'Keep this slot free today',
        })),
      expanded ? h('div.slot-options', { role: 'group', 'aria-label': `Other ${lane.label.toLowerCase()} options` },
        others.length ? others.map((s) => optionButton(s, () => { ui.expanded.delete(lane.key); return pin(lane.key, s.task); }))
          : h('p.small.muted', 'No other suggestions right now.'),
        h('div.row', { style: { paddingTop: 'var(--s-4)' } },
          button('Choose another task', () => pickTaskDialog(lane), { size: 'sm', variant: 'quiet' }))) : null);
  }

  // "Not today": move the task off this day. The slot then frees up for the next suggestion.
  function notTodayDialog(lane, pick) {
    const task = pick.task;
    const tomorrow = D.addDays(p.date, 1);
    const move = async (c, toDate) => {
      c.close(true); // close first: a "keeps moving" dialog may follow and should not stack on this one
      try {
        if (pick.pinned) {
          // A pinned choice would keep the slot; let it go so the next suggestion takes its place.
          await saveDayPlan(p.date, { [`${lane.key}_task_id`]: null });
        }
        await rescheduleTask(task, toDate ? { toDate } : {});
      } catch (err) {
        if (!err.handled) toast(err.message || 'Could not move it.', { tone: 'error' });
      }
    };
    const option = (c, title, text, toDate) => h('button.slot-option', {
      type: 'button',
      onClick: (e) => {
        e.currentTarget.parentElement.querySelectorAll('button, input').forEach((x) => { x.disabled = true; });
        return move(c, toDate);
      },
    }, h('span.slot-option-main', h('span.strong', title), h('span.small.muted', text)));
    modal({
      title: 'Not today',
      description: `"${task.title}" moves off ${p.is_today ? 'today' : D.formatDate(p.date, 'dm')}. The next suggestion takes its place.`,
      size: 'sm',
      body: (c) => {
        const dateIn = input({ type: 'date', min: tomorrow, value: tomorrow, 'aria-label': 'Pick a date' });
        const pickBtn = button('Move there', async (e) => {
          const v = dateIn.value;
          if (!D.isDateStr(v) || v <= p.date) {
            toast('Pick a day after this one.', { tone: 'info' });
            return;
          }
          await move(c, v);
        }, { size: 'sm' });
        return h('div.stack-sm',
          option(c, 'Tomorrow', D.formatDate(tomorrow, 'weekday'), tomorrow),
          option(c, 'Next free day', 'Let Compass pick the next day that has room.', null),
          h('div.row', { style: { paddingTop: 'var(--s-4)' } }, dateIn, pickBtn));
      },
      footer: (c) => [button('Keep it here', () => c.close(null), { variant: 'ghost' })],
    });
  }

  function optionButton(s, onChoose) {
    return h('button.slot-option', {
      type: 'button',
      onClick: async (e) => {
        e.currentTarget.disabled = true;
        try { await onChoose(); } catch (err) { toast(err.message, { tone: 'error' }); e.currentTarget.disabled = false; }
      },
    },
    h('span.slot-option-main',
      h('span.strong', s.task.title),
      h('span.slot-meta', taskMeta(s.task, { now: nowStr() })),
      reasonsList(s.reasons)),
    scorePill(s.score));
  }

  async function pickTaskDialog(lane) {
    let list = [];
    try {
      list = asList(await api.get('tasks', { scored: 1 }));
    } catch (err) {
      toast(err.message, { tone: 'error' });
      return;
    }
    const open = list
      .filter((t) => ['todo', 'doing'].includes(t.status) && lane.cats.includes(t.category))
      .sort((a, b) => (b.score || 0) - (a.score || 0));
    modal({
      title: `Choose the ${lane.label.toLowerCase()} priority`,
      description: 'Sorted by score. The reasons show why each one ranks where it does.',
      size: 'lg',
      body: (c) => (open.length
        ? h('div.slot-options', { style: { borderTop: '0', paddingTop: '0' } },
          open.map((t) => optionButton({ task: t, score: t.score, reasons: t.reasons }, async () => {
            await pin(lane.key, t);
            c.close(true);
            toast('Chosen for today.', { tone: 'success' });
          })))
        : emptyState({ title: 'No open tasks here', message: 'Add one with New task (n).', compact: true })),
      footer: (c) => [
        button('New task', () => { c.close(); quickAdd({ planned_date: p.date, category: lane.cats[0] }); }, { variant: 'ghost', icon: 'plus' }),
        button('Close', () => c.close(), { variant: 'secondary' }),
      ],
    });
  }

  // --------------------------------------------------------- can stop
  function canStopState(cleared) {
    const required = ['academic', 'commitment'].filter((l) => p.picks && p.picks[l] && !cleared.has(l));
    if (!required.length) return null;
    const allDone = required.every((l) => p.picks[l].done || p.picks[l].task.status === 'done');
    return allDone ? { required } : null;
  }

  function canStopCard(cleared) {
    if (isFuture()) return null;
    const state = canStopState(cleared);
    if (!state) return null;
    const opt = p.picks && p.picks.optional;
    const optionalOpen = opt && opt.pinned && !opt.done;
    const optionalDone = opt && opt.done;
    const title = optionalDone ? three().done
      : 'The essentials are done. You can stop here.';
    const bonus = !optionalOpen && p.wrap && p.wrap.bonus;
    return card({
      tone: 'calm',
      label: 'Done for today',
      body: h('div.done-card',
        h('span.done-card-icon', icon('coffee', { size: 20 })),
        h('div.stack-sm.grow',
          h('h2.h3', title),
          h('p.muted', optionalOpen
            ? 'The optional one is still there if you want it. Leaving it is a fine choice too.'
            : 'Anything else today is a bonus, not a debt. Rest is part of the plan.'),
          bonus ? h('div.stack-xs', { style: { marginTop: 'var(--s-8)' } },
            h('p.small.strong', 'One optional bonus, if you feel like it'),
            h('div.row',
              h('span', bonus.task.title),
              chip(D.durationLabel(Math.min(bonus.task.estimate_min || 25, store.setting('block_min', 25))))),
            reasonsList(bonus.reasons),
            h('div.row', { style: { marginTop: 'var(--s-4)' } },
              button(focusRunning() ? 'Resume focus' : `Start ${store.setting('block_min', 25)} min`, startFocus(null, bonus, store.setting('block_min', 25)), { size: 'sm', icon: 'play' }),
              h('span.small.muted', 'Or rest. That is also the plan.'))) : null)),
    });
  }

  // ------------------------------------------------------------- blocks
  function windowBounds() {
    const wake = D.timeToMin(store.setting('wake_time', '08:00'));
    let sleep = D.timeToMin(store.setting('sleep_time', '00:30'));
    if (sleep <= wake) sleep += 1440;
    return { wake, sleep, span: Math.max(60, sleep - wake) };
  }

  function minuteIn(dt) {
    // Minutes since midnight of p.date (items after midnight continue past 1440).
    return D.diffMinutes(`${p.date}T00:00`, dt);
  }

  function timeline(blocks) {
    const { wake, span } = windowBounds();
    const pct = (m) => `${Math.max(0, Math.min(100, ((m - wake) / span) * 100))}%`;
    const width = (a, b) => `${Math.max(0.4, ((Math.min(b, wake + span) - Math.max(a, wake)) / span) * 100)}%`;
    const items = [];
    for (const s of p.free_slots || []) {
      const a = minuteIn(s.start); const b = minuteIn(s.end);
      if (b > wake) items.push(h('div.tl-free', { style: { left: pct(a), width: width(a, b) } }));
    }
    for (const f of p.fixed || []) {
      if (f.all_day || f.skipped) continue;
      const a = minuteIn(f.start); const b = minuteIn(f.end);
      if (b <= wake) continue;
      items.push(h('div', {
        class: ['tl-fixed', !f.confirmed && 'is-tentative'],
        style: { left: pct(a), width: width(a, b), '--c': fixedColor(f) },
        title: `${D.formatRange(f.start, f.end)} ${f.title}`,
      }));
    }
    for (const pr of p.prayers || []) {
      const a = minuteIn(pr.start); const b = minuteIn(pr.end);
      if (b <= wake || a >= wake + span) continue;
      items.push(h('div.tl-prayer', { style: { left: pct(a), width: width(a, b) }, title: `${pr.name} ${D.timePart(pr.start)}` }));
    }
    for (const b of blocks) {
      const a = minuteIn(b.start); const e = minuteIn(b.end);
      items.push(h('div.tl-block', { style: { left: pct(a), width: width(a, e) }, title: `${D.formatRange(b.start, b.end)} ${b.label}` }));
    }
    if (p.is_today) {
      const n = minuteIn(nowStr());
      if (n >= wake && n <= wake + span) items.push(h('div.tl-now', { style: { left: pct(n) }, title: `Now ${D.timePart(nowStr())}` }));
    }
    const ticks = [];
    const firstHour = Math.ceil(wake / 60) * 60;
    const step = span > 12 * 60 ? 180 : 120;
    for (let m = firstHour; m <= wake + span; m += step) {
      ticks.push(h('span.tl-tick', { style: { left: pct(m) } }, D.minToTime(m)));
    }
    return h('div.timeline-wrap',
      h('div.timeline', { role: 'img', 'aria-label': `Day from ${D.minToTime(wake)} to ${D.minToTime(wake + span)}: fixed items, free time and suggested blocks` }, items),
      h('div.tl-ticks', { 'aria-hidden': 'true' }, ticks),
      h('div.tl-legend', { 'aria-hidden': 'true' },
        h('span', h('span.tl-swatch', { style: { background: 'var(--surface)', border: '1px solid var(--border-strong)' } }), 'Free'),
        h('span', h('span.tl-swatch', { style: { background: 'color-mix(in srgb, var(--cat-academic) 30%, var(--surface))' } }), 'Fixed'),
        (p.prayers || []).length ? h('span', h('span.tl-swatch.tl-swatch-prayer'), 'Prayer') : null,
        h('span', h('span.tl-swatch', { style: { background: 'var(--accent-soft)', border: '1.5px solid var(--accent)' } }), 'Suggested block')));
  }

  function blocksCard(cleared) {
    const blocks = (p.blocks || []).filter((b) => !cleared.has(b.lane));
    const ratio = Math.round(store.setting('max_planned_ratio', 0.6) * 100);
    let empty = null;
    if (!blocks.length) {
      empty = isPast() ? 'This day has passed. Nothing to plan here.'
        : (p.free_min || 0) < store.setting('block_min', 25) ? `No free stretch long enough for a block today. ${capital(words(store.get('settings')).classes)} and rest come first.`
          : 'Nothing to place yet. Pick or keep a priority and Compass will suggest a time.';
    }
    return card({
      title: 'Suggested blocks',
      subtitle: `Suggestions, not appointments. Planned time stays under ${ratio}% of your free time.`,
      body: h('div.stack',
        timeline(blocks),
        blocks.length ? h('ul.list', blocks.map((b) => {
          const taskId = b.task_id;
          const pick = LANES.map((l) => p.picks && p.picks[l.key]).find((x) => x && x.task.id === taskId);
          return h('li.list-item',
            h('span.schedule-time.num', D.formatRange(b.start, b.end)),
            h('div.list-item-main',
              h('span.list-item-title', b.label),
              h('div.list-item-meta',
                chip(D.durationLabel(b.minutes), {}),
                b.parts > 1 ? chip(`Part ${b.part} of ${b.parts}`) : null,
                b.lane ? chip(labelFor(LANES.map((l) => ({ value: l.key, label: l.label })), b.lane), { color: categoryColor(b.category) }) : null)),
            pick && !isPast() ? h('div.list-item-actions',
              iconButton('play', `Start focus on ${b.label}`, startFocus(b.lane, pick, b.minutes), { size: 'sm' })) : null);
        })) : h('p.small.muted', empty)),
    });
  }

  // ------------------------------------------------------------ Exams ahead
  async function loadExams() {
    if (!p || !p.is_today) { exams = []; return; }
    try {
      const [assessments, tasks, offer] = await Promise.all([
        api.list('assessments', { status: 'upcoming' }, { quiet: true }),
        api.list('tasks', { kind: 'study' }, { quiet: true }),
        api.get('runway', undefined, { quiet: true }).catch(() => null),
      ]);
      if (ctx.signal.aborted) return;
      const courses = store.courses({ includeArchived: true });
      exams = examsAhead(withoutArchived(assessments, courses), tasks, nowStr(), { today: currentDay(nowStr()) });
      studyTasks = tasks;
      unplanned = runwayOffer(offer);
    } catch {
      exams = []; // a quiet extra: Today works the same without it
    }
    if (p && !ctx.signal.aborted) draw();
  }

  function examsCard() {
    if (!p.is_today || !exams.length) return null;
    return card({
      title: 'Exams ahead',
      subtitle: plural(exams.length, 'exam'),
      className: 'today-exams',
      body: h('ul.list', exams.map((x) => {
        const course = x.course_id ? store.courseById(x.course_id) : null;
        const count = x.postponed ? h('span.exam-count-word', '?')
          : x.inProgress ? h('span.exam-count-word', 'Now')
          : x.days > 1 ? h('span.exam-count-value', x.days) : h('span.exam-count-word', x.when);
        return h('li.list-item',
          h('div', { class: ['exam-count', x.near && 'is-near'], title: x.when }, count, !x.inProgress && x.days > 1 ? h('span.exam-count-unit', 'days') : null),
          h('div.list-item-main',
            h('a.list-item-title', { href: course ? `#/courses/${course.id}` : '#/courses', style: { color: 'var(--text)', textDecoration: 'none' } }, x.title),
            h('div.list-item-meta',
              course ? courseChip(course) : null,
              h('span', x.postponed ? 'Postponed, date to come' : D.formatDateTime(x.due)),
              x.inProgress ? chip(`In progress until ${x.until}`, { tone: 'accent', icon: 'clock' }) : null,
              x.weight != null ? chip(`${x.weight}%`) : null,
              x.confirmed ? null : chip('Not confirmed', { tone: 'warn' }),
              x.sessionsText ? chip(x.sessionsText, { tone: x.sessions.done === x.sessions.total ? 'success' : 'neutral' }) : null),
            x.nextTask ? h('div', linkButton('Study now', focusHref(x.nextTask), { size: 'sm', variant: 'quiet', icon: 'play' })) : null));
      })),
    });
  }

  async function planSessions() {
    try {
      const result = runwayResult(await api.post('runway/plan', {}));
      toast(result.text, { tone: result.tone, timeout: 9000 });
      store.emit('tasks');
    } catch (err) {
      toast(err.message, { tone: 'error' });
    }
  }

  function studyPlanCard() {
    if (!p.is_today || !exams.length) return null;
    const days = studyPlan(studyOnly(exams, store.courses({ includeArchived: true })), studyTasks, p.date);
    if (!days.length) return null;
    const dayName = (date) => (date === p.date ? 'Today' : date === D.addDays(p.date, 1) ? 'Tomorrow' : D.formatDate(date, 'weekday'));
    const codeOf = (id) => (id ? store.courseById(id)?.code : null);
    const named = (courseId, title) => { const code = codeOf(courseId); return code && !title.startsWith(code) ? `${code} · ${title}` : title; };
    return card({
      title: 'Study plan',
      subtitle: 'Day by day to your last exam. Tap a session to start it.',
      className: 'today-plan',
      body: h('div.stack-sm',
        unplanned ? h('div.callout', icon('info'), h('div.stack-sm', h('p.small', unplanned.text),
          h('div', button('Plan study sessions', planSessions, { size: 'sm', variant: 'primary' })))) : null,
        h('ul.list', days.map((day) => h('li.list-item',
          h('div.list-item-main',
            h('span.list-item-title', `${dayName(day.date)} · ${D.formatDate(day.date, 'dm')}`),
            day.exams.map((x) => h('div.list-item-meta', chip(x.time ? `Exam ${x.time}` : 'Exam', { tone: 'accent', icon: 'flag' }), h('span', named(x.course_id, x.title)))),
            day.sessions.map((s) => h('div.list-item-meta',
              s.done
                ? chip('Done', { tone: 'success', icon: 'check' })
                : linkButton('Study', focusHref({ id: s.taskId }), { size: 'sm', variant: 'quiet', icon: 'play' }),
              h('span', named(s.course_id, s.examTitle)),
              s.missed ? chip('Missed earlier', { tone: 'warn' }) : null))))))),
    });
  }

  // ---------------------------------------------------- not marked yet
  // ------------------------------------------------------------ Found in email and announcements (D15)
  async function loadInbound() {
    try {
      const next = await api.get('inbound', undefined, { quiet: true });
      if (ctx.signal.aborted) return;
      inbound = next;
    } catch {
      inbound = null; // a quiet extra: Today works the same without it
    }
    if (p && !ctx.signal.aborted) draw();
  }

  async function confirmExam(item) {
    try {
      await api.update('assessments', item.id, IK.confirmPatch());
      store.emit('assessments');
      toast('Confirmed.', { tone: 'success' });
    } catch (err) {
      toast(err.message, { tone: 'error' });
    }
    loadInbound();
  }

  async function removeExam(item) {
    try {
      await api.post(`assistant/undo/${item.logId}`, {});
      store.emit('assessments');
      store.emit('tasks');
      toast(IK.removedMessage(item.title, item.change), { tone: 'success' });
    } catch (err) {
      if (!err || !err.handled) toast(err.message, { tone: 'warn' });
    }
    loadInbound();
  }

  async function dismissProposal(view) {
    try { await api.post(`proposals/${view.logId}/dismiss`, {}, { quiet: true }); } catch { /* already closed */ }
    loadInbound();
  }

  function inboundCard() {
    if (!p.is_today || !IK.isVisible(inbound)) return null;
    const exams = [...inbound.unconfirmed.map(IK.unconfirmedView), ...(inbound.recent || []).map(IK.recentView)];
    const messages = inbound.proposals.map(IK.proposalView);
    return card({
      title: 'Found for you',
      subtitle: IK.headline(inbound),
      className: 'today-inbound',
      body: h('div.stack-sm',
        exams.length ? h('ul.list', exams.map((it) => h('li.list-item.inbound-exam',
          h('div.list-item-main',
            h('span.list-item-title', it.title),
            h('div.list-item-meta', it.course ? chip(it.course) : null, it.when ? h('span', `${it.postponed ? 'was' : 'due'} ${it.when}`) : null, chip(it.badge, { tone: 'warn' })),
            it.quote ? h('p.inbound-quote.xs', `\u201c${it.quote}\u201d`) : null,
            h('p.xs.subtle', it.from)),
          h('div.list-item-actions',
            it.canConfirm ? button(it.confirmLabel, () => confirmExam(it), { size: 'sm', variant: 'primary', icon: 'check' }) : null,
            it.canUndo ? button(it.undoLabel, () => removeExam(it), { size: 'sm', variant: 'ghost', title: 'Undo what Compass did' }) : null)))) : null,
        messages.length ? h('ul.list', messages.map((m) => h('li.list-item.inbound-message',
          h('div.list-item-main',
            h('span.list-item-title', m.headline),
            h('div.list-item-meta', h('span', m.from), m.when ? h('span', m.when) : null, h('span', m.count)),
            m.excerpt ? h('p.inbound-quote.xs', `\u201c${m.excerpt}\u201d`) : null),
          h('div.list-item-actions',
            button('Review', () => openProposal(m.logId, { onClose: loadInbound }), { size: 'sm', variant: 'primary' }),
            button('Dismiss', () => dismissProposal(m), { size: 'sm', variant: 'ghost' }))))) : null),
    });
  }

  // ------------------------------------------------------------ Moodle
  async function loadMoodle() {
    try {
      const next = await api.get('moodle/daily', undefined, { quiet: true });
      if (ctx.signal.aborted) return;
      moodle = next;
    } catch (err) {
      moodle = null; // a quiet extra: Today works the same without it
    }
    if (p && !ctx.signal.aborted) draw();
  }

  async function undoMoodle() {
    try {
      const res = await api.post(`assistant/undo/${moodle.added.log_id}`, {});
      store.emit('assessments');
      store.emit('tasks');
      toast(MC.undoMessage(res), { tone: res.kept && res.kept.length ? 'warn' : 'success' });
    } catch (err) {
      toast(err.message || 'Could not undo that.', { tone: 'error' });
    }
    loadMoodle();
  }

  async function dismissMoodle() {
    const runId = moodle.run_id;
    moodle = { ...moodle, visible: false };
    draw();
    try {
      await api.post('moodle/daily/dismiss', { run_id: runId }, { quiet: true });
    } catch (err) {
      toast('Could not hide that. It will show again next time.', { tone: 'warn' });
    }
  }

  function reviewMoodle() {
    openMoodleCheck({
      runId: moodle.review.run_id,
      onClose: () => { store.emit('assessments'); store.emit('tasks'); store.emit('courses'); loadMoodle(); },
    });
  }

  function moodleCard() {
    if (!p.is_today || !MC.isVisible(moodle)) return null;
    const trouble = MC.problem(moodle);
    const added = MC.addedHeadline(moodle);
    const shown = MC.shownItems(moodle);
    const review = MC.reviewLine(moodle);
    const note = MC.viaNote(moodle);
    return card({
      title: MC.cardTitle(),
      className: 'today-moodle',
      tone: 'quiet',
      actions: [iconButton('x', 'Hide this Moodle notice', dismissMoodle, { size: 'sm' })],
      body: h('div.stack-sm',
        trouble ? h('div', { class: ['callout', trouble.tone === 'warn' && 'callout-accent'] }, icon('info'),
          h('div.stack-sm.grow',
            h('p.strong', trouble.title),
            h('p.small.muted', trouble.detail),
            trouble.action ? h('div', linkButton(trouble.action.label, trouble.action.href, { size: 'sm' })) : null)) : null,
        added ? h('div.stack-sm',
          h('div.row-between',
            h('p.strong', added),
            MC.canUndo(moodle) ? button('Undo', undoMoodle, { size: 'sm', variant: 'secondary', icon: 'repeat', title: 'Take these deadlines back out' }) : null),
          h('ul.list.today-moodle-items', shown.items.map((it) => h('li.list-item',
            h('div.list-item-main',
              h('span.list-item-title', it.title),
              it.due ? h('span.list-item-meta', it.due) : null)))),
          shown.more ? h('p.small.muted', `and ${shown.more} more`) : null) : null,
        review ? h('div.row-between',
          h('p', review),
          button('Review', reviewMoodle, { size: 'sm', variant: 'primary' })) : null),
      footer: h('p.small.muted', MC.lastCheckLine(moodle), note ? ` ${note}` : ''),
    });
  }

  function pastDueCard() {
    const items = p.past_due_assessments;
    if (!Array.isArray(items) || !items.length) return null;
    const set = async (a, status) => {
      await api.update('assessments', a.assessment_id, { status });
      store.emit('assessments');
    };
    const linked = (a) => api.list('tasks', { assessment_id: a.assessment_id });
    const mark = (a, status) => async () => {
      const before = await linked(a);
      await set(a, status);
      const undo = async () => {
        try {
          await set(a, 'upcoming');
          for (const t of statusesToRestore(before, await linked(a))) await api.update('tasks', t.id, { status: t.status });
          store.emit('tasks');
        } catch (err) { toast(err.message, { tone: 'error' }); }
      };
      toast(...markedToast(status, words(store.get('settings')).page, undo));
    };
    const changeDate = (a) => async () => {
      const saved = await formDialog({
        title: 'Change date',
        description: a.title,
        fields: [{ name: 'due', label: 'Due', type: 'datetime', required: true }],
        values: { due: a.due },
        onSubmit: (v) => api.update('assessments', a.assessment_id, { due: v.due }),
      });
      if (!saved) return;
      store.emit('assessments');
      store.emit('tasks');
      toast('Date changed.', { tone: 'success' });
    };
    return card({
      title: 'Not marked yet',
      className: 'today-unmarked',
      subtitle: `These were due and still show as upcoming. A quick answer keeps your ${words(store.get('settings')).container} view honest.`,
      body: h('ul.list', items.map((a) => {
        const course = a.course_id != null ? store.courseById(a.course_id) : null;
        return h('li.list-item',
          h('div.list-item-main',
            h('span.list-item-title', a.title),
            h('div.list-item-meta',
              course ? courseChip(course) : (a.course_code ? chip(a.course_code) : null),
              dueChip(a.due, nowStr()),
              a.type ? h('span', labelFor(ASSESSMENT_TYPES, a.type)) : null,
              a.weight ? h('span.num', `${a.weight}%`) : null)),
          h('div.list-item-actions',
            button('Submitted', mark(a, 'submitted'), { size: 'sm', icon: 'check' }),
            button('Missed', mark(a, 'missed'), { size: 'sm', variant: 'ghost' }),
            button('Change date', changeDate(a), { size: 'sm', variant: 'ghost' })));
      })),
    });
  }

  function reviewDayCard() {
    if (!p.is_today || !isReviewDay(p.date, store.setting('review_day', 6))) return null;
    return h('div.callout.callout-accent', icon('review'),
      h('div.stack-sm.grow',
        h('p.strong', 'Weekly review day. 15 minutes.'),
        h('p.small.muted', 'A short look back and one decision for next week. Nothing to prepare.'),
        h('div', linkButton('Open review', '#/review', { size: 'sm' }))));
  }

  // ------------------------------------------------------------ overdue
  function overdueCard() {
    const items = p.overdue || [];
    if (!items.length) return null;
    return card({
      title: 'Slipped past due',
      subtitle: 'That happens. Give each one a realistic new day instead of stacking them.',
      actions: items.length > 1 ? [button('Reschedule all', async () => {
        let moved = 0;
        let rethink = 0;
        let failed = 0;
        const dates = [];
        for (const it of items) {
          // Sequential on purpose: each move sees the previous ones, so they spread out.
          try {
            // eslint-disable-next-line no-await-in-loop
            const res = await rescheduleTask(it.task, { quiet: true });
            moved += 1;
            if (res && res.reschedule) {
              if (res.reschedule.needs_rethink) rethink += 1;
              if (res.reschedule.date) dates.push(res.reschedule.date);
            }
          } catch { failed += 1; } // keep going: one failure should not strand the rest
        }
        const sum = rescheduleSummary({ moved, spread: new Set(dates).size, rethink, failed });
        toast(sum.message, { tone: sum.tone, timeout: sum.timeout });
      }, { size: 'sm', variant: 'ghost', icon: 'repeat' })] : null,
      body: h('ul.list', items.map((it) => {
        const t = it.task;
        return h('li.list-item',
          checkButton(t),
          h('div.list-item-main',
            h('button.task-title-btn', { type: 'button', onClick: () => openTaskDialog(t) }, t.title),
            h('div.list-item-meta', taskMeta(t, { now: nowStr() })),
            reasonsList((it.reasons || []).filter((r) => r !== 'Overdue'))),
          h('div.list-item-actions',
            button('Reschedule realistically', () => rescheduleTask(t), { size: 'sm', icon: 'repeat' })));
      })),
    });
  }

  // ----------------------------------------------------------- schedule
  function fixedColor(f) {
    if (f.category) return categoryColor(f.category);
    if (f.course_id) return categoryColor('academic');
    if (f.kind === 'work') return categoryColor('research');
    return categoryColor('personal');
  }

  function attendanceControl(f) {
    let currentStatus = f.attendance || null;
    const date = f.date || p.date;
    const opts = [
      { value: 'present', label: 'Present' },
      { value: 'late', label: 'Late' },
      { value: 'absent', label: 'Absent' },
      { value: 'excused', label: 'Excused' },
    ];
    const group = h('div.attendance', { role: 'group', 'aria-label': `Attendance for ${f.title}` });
    const buttons = opts.map((o) => {
      const b = button(o.label, async () => {
        const prev = currentStatus;
        const { clearing, next } = attendanceClick(currentStatus, o.value);
        currentStatus = next;
        sync();
        try {
          if (clearing) await api.del(`attendance?event_id=${f.event_id}&date=${date}`);
          else await api.put('attendance', { event_id: f.event_id, date, status: next });
          store.emit('attendance', { event_id: f.event_id, date, status: next });
          if (clearing) toast('Cleared.');
          else if (next === 'absent') toast(`Logged as absent. It is data, not a verdict. ${words(store.get('settings')).page} shows how close you are to the limit.`);
          else if (next === 'excused') toast('Logged as excused.', { tone: 'success' });
          else toast(next === 'late' ? 'Logged as late. You still showed up.' : 'Logged. Thanks for showing up.', { tone: 'success' });
        } catch (err) {
          currentStatus = prev;
          sync();
          throw err;
        }
      }, { size: 'sm', variant: 'ghost', attrs: { 'aria-pressed': 'false' } });
      b.dataset.value = o.value;
      return b;
    });
    function sync() {
      for (const b of buttons) {
        const on = b.dataset.value === currentStatus;
        b.setAttribute('aria-pressed', String(on));
        b.classList.toggle('btn-ghost', !on);
        b.classList.toggle('btn-secondary', on);
      }
    }
    sync();
    group.append(...buttons);
    return group;
  }

  function scheduleRow(f, { withAttendance = true } = {}) {
    if (f.skipped) return skippedRow(f);
    const n = nowStr();
    const past = !f.all_day && f.end < n;
    const isNow = !f.all_day && f.start <= n && n < f.end;
    const course = f.course_id ? store.courseById(f.course_id) : null;
    const abs = takesAttendance(f) && f.course_id ? courseAbsences(p.risk, f.course_id) : null;
    return h('li', { class: ['schedule-item', past && 'is-past', isNow && 'is-now'] },
      h('span.schedule-time', f.all_day ? 'All day' : D.formatRange(f.start, f.end)),
      h('span', { class: ['schedule-bar', !f.confirmed && 'is-tentative'], style: { '--c': fixedColor(f) }, 'aria-hidden': 'true' }),
      h('div.schedule-main',
        h('span.strong', f.title),
        h('div.list-item-meta',
          course ? courseChip(course) : (f.course_code ? chip(f.course_code) : null),
          f.location ? h('span', f.location) : null,
          !f.confirmed ? chip('Tentative') : null,
          f.moved ? movedChip(occurrenceOf(f)) : null,
          abs ? chip(abs.text, { tone: abs.tone === 'danger' ? 'danger' : abs.tone === 'warn' ? 'warn' : 'neutral', title: 'Absences so far, out of the limit' }) : null,
          isNow ? chip('Now', { tone: 'accent' }) : null),
        withAttendance && takesAttendance(f) && !isFuture() ? attendanceControl(f) : null));
  }

  // A skipped class stays in the list, struck through, with a way back. No attendance buttons: it is not a class today.
  function skippedRow(f) {
    const course = f.course_id ? store.courseById(f.course_id) : null;
    return h('li', { class: ['schedule-item', 'is-skipped'] },
      h('span.schedule-time', f.all_day ? 'All day' : D.formatRange(f.start, f.end)),
      h('span', { class: 'schedule-bar', style: { '--c': fixedColor(f) }, 'aria-hidden': 'true' }),
      h('div.schedule-main',
        h('span.strong', f.title),
        h('div.list-item-meta',
          chip(skippedLabel(p.is_today)),
          course ? courseChip(course) : (f.course_code ? chip(f.course_code) : null)),
        h('div.schedule-skipped-actions',
          button('Restore', () => restoreOccurrence(occurrenceOf(f)), { size: 'sm', variant: 'secondary', icon: 'repeat' }))));
  }

  function scheduleCard() {
    const fixed = p.fixed || [];
    const required = fixed.filter((f) => takesAttendance(f) && !f.skipped).length;
    return card({
      title: 'Schedule',
      subtitle: fixed.length
        ? `${plural(fixed.filter((f) => !f.skipped).length, 'fixed item')}${required ? `, ${required} with attendance` : ''}${fixed.some((f) => f.skipped) ? `, ${fixed.filter((f) => f.skipped).length} skipped` : ''}`
        : 'Nothing fixed today.',
      actions: [linkButton('Calendar', '#/calendar', { size: 'sm', variant: 'ghost', iconRight: 'arrow-right' })],
      body: h('div.stack-sm',
        fixed.length ? h('ul', fixed.map((f) => scheduleRow(f)))
          : h('p.small.muted', isStudent() ? 'Add class times once, and they repeat every week until the term ends.' : 'Add weekly sessions once, and they repeat.'),
        prayerLine()),
    });
  }

  // Today's prayer times in one quiet line; the next one is highlighted.
  function prayerLine() {
    const list = p.prayers || [];
    if (!list.length) return null;
    const n = nowStr();
    const next = p.is_today ? nextPrayer(list, n) : null;
    return h('p.prayer-line.small', { 'aria-label': 'Prayer times' },
      list.map((pr) => h('span', { class: ['prayer-time', pr === next && 'is-next'] },
        `${pr.name} ${D.timePart(pr.start)}`)));
  }

  // ----------------------------------------------- office hours and grading
  /** Shown to whoever has office hours that day, or exam writing or grading that is late or due within a week. */
  function teachingCard() {
    const { officeHours, due } = todayTeaching({
      fixed: p.fixed, upcoming: p.upcoming, overdue: p.overdue,
      archivedIds: store.courses({ includeArchived: true }).filter((c) => c.archived).map((c) => c.id),
    });
    if (!officeHours.length && !due.length) return null;
    const n = nowStr();
    return card({
      title: 'Office hours and grading',
      body: h('ul.list',
        officeHours.map((f) => h('li.list-item',
          h('div.list-item-main',
            h('span.list-item-title', f.title),
            h('div.list-item-meta',
              h('span.num', D.formatRange(f.start, f.end)),
              f.course_id && store.courseById(f.course_id) ? courseChip(store.courseById(f.course_id)) : null,
              f.location ? h('span', f.location) : null)))),
        due.map((t) => h('li.list-item',
          h('div.list-item-main',
            h('a.list-item-title', { href: t.course_id ? `#/courses/${t.course_id}` : '#/tasks', style: { color: 'var(--text)', textDecoration: 'none' } }, t.title),
            h('div.list-item-meta',
              dueChip(t.due, n),
              t.course_id && store.courseById(t.course_id) ? courseChip(store.courseById(t.course_id)) : null))))),
    });
  }

  // ----------------------------------------------------------- upcoming
  function upcomingCard() {
    const items = p.upcoming || [];
    const shown = ui.showAllUpcoming ? items : items.slice(0, 7);
    const n = nowStr();
    return card({
      title: 'Next 7 days',
      subtitle: items.length ? `${plural(items.length, 'deadline')}` : null,
      body: items.length ? h('div.stack-sm',
        h('ul.list', shown.map((it) => {
          const course = it.course_id ? store.courseById(it.course_id) : null;
          const kindLabel = it.source === 'assessment' ? labelFor(ASSESSMENT_TYPES, it.kind) : labelFor(TASK_KINDS, it.kind);
          const href = it.source === 'assessment' && it.course_id ? `#/courses/${it.course_id}` : '#/tasks';
          return h('li.list-item',
            h('div.list-item-main',
              h('a.list-item-title', { href, style: { color: 'var(--text)', textDecoration: 'none' } }, it.title),
              h('div.list-item-meta',
                it.source === 'assessment' ? assessmentDueChip({ ...it, type: it.kind, status: 'upcoming' }, n) : dueChip(it.due, n),
                course ? courseChip(course) : (it.course_code ? chip(it.course_code) : null),
                kindLabel ? h('span', kindLabel) : null,
                it.weight ? h('span.num', `${it.weight}%`) : null,
                it.source === 'assessment' && it.postponed ? chip('Postponed, date to come', { tone: 'warn' })
                  : it.source === 'assessment' && it.confirmed === 0 ? chip('Not confirmed', { tone: 'warn' }) : null)),
            it.source === 'assessment' ? icon('flag', { size: 14, className: 'subtle' }) : null);
        })),
        items.length > 7 ? button(ui.showAllUpcoming ? 'Show fewer' : `Show all ${items.length}`, () => {
          ui.showAllUpcoming = !ui.showAllUpcoming;
          draw();
        }, { size: 'sm', variant: 'quiet' }) : null)
        : emptyState({ icon: 'calendar', title: 'Nothing due in the next 7 days', message: isStudent() ? 'If that seems too quiet, import a calendar file (.ics) in Settings.' : 'Add a due date to a task and it shows here.', compact: true }),
    });
  }

  // --------------------------------------------------------------- risk
  function riskCard() {
    const rows = p.risk || [];
    if (!rows.length) return null;
    const watch = rows.filter((r) => ['critical', 'high', 'medium'].includes(r.level));
    const unknown = rows.filter((r) => r.level === 'unknown');
    return card({
      title: `${words(store.get('settings')).page} to watch`,
      actions: [linkButton(words(store.get('settings')).page, '#/courses', { size: 'sm', variant: 'ghost', iconRight: 'arrow-right' })],
      body: h('div.stack-sm',
        watch.length ? h('ul.list', watch.map((r) => h('li.list-item',
          h('div.list-item-main',
            h('a.list-item-title', { href: `#/courses/${r.course_id}`, style: { color: 'var(--text)', textDecoration: 'none' } }, r.code),
            r.reasons && r.reasons.length ? h('span.small.muted', r.reasons[0]) : null),
          riskChip(r.level, { reasons: r.reasons }))))
          : (unknown.length < rows.length ? h('p.small.muted', 'No course is at risk right now.') : null),
        unknown.length ? h('div.callout', icon('clipboard'),
          h('div.stack-sm.grow',
            h('span', unknown.length === rows.length
              ? `All ${rows.length} courses still need a quick audit. One course at a time is enough.`
              : `${plural(unknown.length, 'course')} still ${unknown.length === 1 ? 'needs' : 'need'} an audit.`),
            routeVisible('triage', store.get('settings')) ? h('div', linkButton('Open Triage', '#/triage', { size: 'sm' })) : null)) : null),
    });
  }

  // ---------------------------------------------------------------- MVD
  function mvdView() {
    const m = p.mvd || {};
    const classes = (m.classes || []).filter(takesAttendance);
    const classesDone = classes.length === 0 || classes.every((c) => c.attendance);
    const session = m.academic_session;
    const blockMin = store.setting('block_min', 25);
    const sessionDone = (extras.focus || []).some((s) => (s.category === 'academic' || (session && s.task_id === session.task.id))
      && Number(s.minutes) >= Math.min(20, blockMin));
    const commitment = m.urgent_commitment;
    const commitmentDone = !commitment || commitment.done || commitment.task.status === 'done';
    const prep = m.prepare_tomorrow;
    const tomorrow = D.addDays(p.date, 1);
    const prepDone = !prep || (extras.tomorrowPlan && extras.tomorrowPlan.academic_task_id === prep.task.id);
    const all = classesDone && sessionDone && commitmentDone && prepDone;

    const item = (done, title, body, actions) => h('li', { class: ['mvd-item', done && 'is-done'] },
      h('span.check-btn', { 'aria-pressed': String(!!done), role: 'img', 'aria-label': done ? 'Done' : 'Not done yet' }, icon('check', { size: 12 })),
      h('div.stack-sm.grow',
        h('p.mvd-title', title),
        body,
        actions ? h('div.row', actions) : null));

    return h('div.layout-split',
      h('div.stack-lg',
        all ? card({
          tone: 'calm',
          label: 'Minimum viable day complete',
          body: h('div.done-card',
            h('span.done-card-icon', icon('coffee', { size: 20 })),
            h('div.stack-xs', h('h2.h3', 'Minimum viable day complete.'),
              h('p.muted', "That's a real day's work. You can stop here."))),
        }) : null,
        card({
          title: 'Minimum viable day',
          subtitle: 'These four are enough. Anything more is a bonus.',
          actions: [button('Back to a normal day', () => saveDayPlan(p.date, { mode: 'normal' }), { size: 'sm', variant: 'ghost' })],
          body: h('ol.mvd-list',
            item(classesDone, `Attend required ${words(store.get('settings')).classes}`,
              classes.length ? h('ul', classes.map((c) => scheduleRow(c))) : h('p.small.muted', `No required ${words(store.get('settings')).classes} today.`)),
            item(sessionDone, `One ${blockMin}-minute ${words(store.get('settings')).mainWork.toLowerCase()} session`,
              session ? h('div.stack-xs',
                h('span', session.task.title),
                h('div.slot-meta', taskMeta(session.task, { now: nowStr(), showCategory: false })),
                reasonsList(session.reasons))
                : h('p.small.muted', isStudent() ? 'Nothing academic is waiting. Review notes for any course for 25 minutes.' : 'Nothing is waiting. Pick one small next step.'),
              [sessionDone ? h('span.small.muted', 'Logged in Focus today.')
                : button(focusRunning() ? 'Resume focus' : `Start ${blockMin} min`, session ? startFocus('academic', session, blockMin) : () => { location.hash = focusRunning() ? '#/focus' : `#/focus?minutes=${blockMin}`; }, { size: 'sm', variant: 'primary', icon: 'play' })]),
            item(commitmentDone, 'One urgent commitment',
              commitment ? h('div.stack-xs',
                h('span', commitment.task.title),
                h('div.slot-meta', taskMeta(commitment.task, { now: nowStr() })))
                : h('p.small.muted', commitmentWords(store.get('settings')).urgent),
              commitment && !commitmentDone ? [button('Mark done', () => completeFromSlot('commitment', commitment), { size: 'sm', icon: 'check' })] : null),
            item(prepDone, "Prepare tomorrow's first task",
              prep ? h('div.stack-xs',
                h('span', prep.task.title),
                h('p.small.muted', prep.label || 'Open it and write its first step.'))
                : h('p.small.muted', `Nothing ${isStudent() ? 'academic ' : ''}queued for tomorrow. Write one line about where to start.`),
              prep && !prepDone ? [button("Set as tomorrow's first task", async () => {
                await saveDayPlan(tomorrow, { academic_task_id: prep.task.id });
                toast(`Set for ${D.formatDate(tomorrow, 'weekday')}. Tomorrow starts with a clear first step.`, { tone: 'success' });
              }, { size: 'sm' })] : null)),
        })),
      h('div.stack-lg', teachingCard(), upcomingCard()));
  }
}
