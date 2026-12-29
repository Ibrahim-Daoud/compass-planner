// Settings: day rhythm, meals and prayer blocks, term, weekly targets, reminders and
// notifications, theme, allowed folders, Moodle (connect, V3 step 4), and data (export/import .ics, backup).
// Each control saves itself on change (PATCH /api/settings with one key).

import { api, saveSettings, refreshCourses } from '../api.js';
import { store, currentDay, weekStartDay } from '../store.js';
import {
  h, mount, button, iconButton, chip, card, pageHeader, errorState, loading, toast, input,
  selectEl, switchEl, segmented, daysPicker, icon, copyText, plural, linkButton, textarea, details,
  confirmDialog, field, formDialog,
} from '../ui.js';
import * as D from '../dates.js';
import { getTheme, setTheme } from '../app.js';
import { notificationState, enableNotifications, testReminder } from '../reminders.js';
import { coursesFromImport, importAdded, importHeadline, importNotes, unmatchedText } from '../icskit.js';
import { courseRowsToPayloads } from '../setupcourses.js';
import * as M from '../moodlekit.js';
import * as A from '../alertskit.js';
import * as I from '../inboundkit.js';
import * as P from '../prayerkit.js';
import { openMoodleCheck } from '../moodlediff.js';
import { modulesOf, MODULE_LABELS, prayerShown, prayerPatch, routeVisible } from '../modulekit.js';
import { navigate } from '../app.js';
import { roleCard } from '../rolecard.js';
import { openNewTerm } from '../newterm.js';
import { archivedOfTerm } from '../termkit.js';
import { words, roleOf, capital, phrases, settingsSections, leadShown, isWorkKind, ownTitle } from '../rolekit.js';

const SECTIONS = [
  { id: 'general', label: 'General' },
  { id: 'rhythm', label: 'Day rhythm' },
  { id: 'meals', label: 'Meals and prayer' },
  { id: 'term', label: 'Term' },
  { id: 'targets', label: 'Weekly targets' },
  { id: 'reminders', label: 'Reminders' },
  { id: 'alerts', label: 'Alerts' },
  { id: 'files', label: 'Folders' },
  { id: 'moodle', label: 'Moodle' },
  { id: 'email', label: 'Email' },
  { id: 'data', label: 'Data' },
];

const TARGETS = [
  { key: 'academic_blocks', label: 'Academic focus blocks', hint: 'Sessions of 25-50 minutes.' },
  { key: 'club_blocks', label: 'Club admin blocks', hint: 'Batch approvals 2-3 times a week.' },
  { key: 'skill_sessions', label: 'Skill habit sessions', hint: 'Optional, 20-30 minutes. The skill is named on the Career page.' },
];

const LEAD_LABELS = {
  exam: 'Exams', quiz: 'Quizzes', assignment: 'Assignments', lecture: 'Classes', default: 'Everything else',
};

export async function render(root, ctx) {
  mount(root, pageHeader({ title: 'Settings' }), loading('Loading settings', { lines: 6 }));
  let s;
  try {
    s = await api.get('settings');
    store.set('settings', s);
  } catch (err) {
    mount(root, pageHeader({ title: 'Settings' }), errorState(err, () => render(root, ctx), { title: 'Settings did not load.' }));
    return undefined;
  }
  if (ctx.signal.aborted) return undefined;

  // Much of the wording below follows the role, which the role card can change: draw the page again when it does.
  // The same when prayer times come into or out of use, which adds or removes their rows.
  const role = roleOf(s);
  const prayerOn = prayerShown(s);
  const txt = phrases(s);
  const { container, containers, classes, mainWork } = words(s);
  const offRoleWatch = store.on('settings', (next) => {
    const roleChanged = roleOf(next) !== role;
    if (!roleChanged && prayerShown(next) === prayerOn) return;
    offRoleWatch();
    const at = window.scrollY;
    render(root, ctx).then(() => {
      if (roleChanged) root.querySelector('select[aria-label="What you use Compass for"]')?.focus();
      else window.scrollTo(0, at);
    });
  }, { signal: ctx.signal });

  // --------------------------------------------------------------- saving
  function status() {
    return h('span.save-status', { 'aria-live': 'polite' });
  }

  async function saveKey(key, value, statusEl) {
    if (statusEl) {
      statusEl.textContent = 'Saving…';
      statusEl.classList.remove('is-saved');
      statusEl.style.color = '';
    }
    try {
      s = await saveSettings({ [key]: value });
      if (statusEl) {
        statusEl.textContent = 'Saved';
        statusEl.classList.add('is-saved');
        setTimeout(() => { if (statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 2500);
      }
      return true;
    } catch (err) {
      if (statusEl) {
        statusEl.textContent = err.message;
        statusEl.style.color = 'var(--danger)';
      }
      toast(err.message, { tone: 'error' });
      return false;
    }
  }

  /** Save several settings in one request (the prayer city sets its coordinates and method together). */
  async function saveKeys(patch, statusEl) {
    if (statusEl) { statusEl.textContent = 'Saving…'; statusEl.style.color = ''; }
    try {
      s = await saveSettings(patch);
      if (statusEl) {
        statusEl.textContent = 'Saved';
        statusEl.classList.add('is-saved');
        setTimeout(() => { if (statusEl.textContent === 'Saved') statusEl.textContent = ''; }, 2500);
      }
      return true;
    } catch (err) {
      if (statusEl) { statusEl.textContent = err.message; statusEl.style.color = 'var(--danger)'; }
      toast(err.message, { tone: 'error' });
      return false;
    }
  }

  function row(label, hint, control, st = null) {
    return h('div.setting-row',
      h('div.setting-text', h('span.setting-label', label), hint ? h('span.setting-hint', hint) : null, st),
      h('div.setting-control', control));
  }

  /** Text/number/time input that saves on change. */
  function autoInput(key, attrs, parse = (v) => v) {
    const st = status();
    const el = input({ ...attrs, value: s[key] ?? '' });
    el.addEventListener('change', async () => {
      const v = parse(el.value);
      if (v === undefined) return;
      const ok = await saveKey(key, v, st);
      if (!ok) el.value = s[key] ?? '';
    });
    return { el, st };
  }

  const intParse = (v) => (v === '' ? undefined : Math.round(Number(v)));
  const coordParse = (v) => (v === '' ? null : Number(v));

  // ---------------------------------------------------------- sections
  function rhythm() {
    const wake = autoInput('wake_time', { type: 'time', 'aria-label': 'Wake time', style: 'max-width:140px' });
    const sleep = autoInput('sleep_time', { type: 'time', 'aria-label': 'Sleep time', style: 'max-width:140px' });
    const buffer = autoInput('buffer_min', { type: 'number', min: 0, max: 120, step: 5, 'aria-label': 'Buffer minutes', style: 'max-width:100px' }, intParse);
    const bmin = autoInput('block_min', { type: 'number', min: 5, max: 180, step: 5, 'aria-label': 'Shortest block', style: 'max-width:100px' }, intParse);
    const bmax = autoInput('block_max', { type: 'number', min: 5, max: 240, step: 5, 'aria-label': 'Longest block', style: 'max-width:100px' }, intParse);

    const ratioSt = status();
    const ratioVal = h('span.num.strong', `${Math.round((s.max_planned_ratio ?? 0.6) * 100)}%`);
    const ratio = input({ type: 'range', min: 0.3, max: 0.9, step: 0.05, value: s.max_planned_ratio ?? 0.6, 'aria-label': 'Share of free time to plan', style: 'max-width:180px;padding:0' });
    ratio.addEventListener('input', () => { ratioVal.textContent = `${Math.round(Number(ratio.value) * 100)}%`; });
    ratio.addEventListener('change', () => saveKey('max_planned_ratio', Math.round(Number(ratio.value) * 100) / 100, ratioSt));

    return [
      row('Wake time', 'Compass plans nothing before this.', wake.el, wake.st),
      row('Sleep time', 'After midnight is fine, for example 00:30.', sleep.el, sleep.st),
      row('Planned share of free time', 'Never plan every free hour. 60% leaves room for life and surprises.', h('div.row', ratio, ratioVal), ratioSt),
      row('Buffer between commitments', `Minutes kept free around ${classes} and meals.`, h('div.row', buffer.el, h('span.small.muted', 'min')), buffer.st),
      row('Shortest focus block', null, h('div.row', bmin.el, h('span.small.muted', 'min')), bmin.st),
      row('Longest focus block', 'Longer tasks are split into several blocks.', h('div.row', bmax.el, h('span.small.muted', 'min')), bmax.st),
    ];
  }

  function blockList(key, { addLabel, defaults }) {
    const st = status();
    let list = (s[key] || []).map((m) => ({ ...m }));
    const wrap = h('div.stack-sm', { style: { width: '100%' } });
    const draw = () => {
      mount(wrap,
        list.length ? list.map((m, i) => {
          const name = input({ value: m.name || '', placeholder: 'Name', 'aria-label': 'Name' });
          const start = input({ type: 'time', value: m.start || '', 'aria-label': `${m.name || 'Block'} start` });
          const end = input({ type: 'time', value: m.end || '', 'aria-label': `${m.name || 'Block'} end` });
          name.addEventListener('input', () => { m.name = name.value; });
          start.addEventListener('input', () => { m.start = start.value; });
          end.addEventListener('input', () => { m.end = end.value; });
          return h('div.meal-row', name, start, end,
            iconButton('x', `Remove ${m.name || 'row'}`, () => { list.splice(i, 1); draw(); }, { size: 'sm' }));
        }) : h('p.small.muted', 'None.'),
        h('div.row',
          button(addLabel, () => { list.push({ ...defaults }); draw(); }, { size: 'sm', variant: 'ghost', icon: 'plus' }),
          h('span.spacer'),
          st,
          button('Save', async () => {
            const clean = list.filter((m) => m.start && m.end).map((m) => ({ name: (m.name || '').trim(), start: m.start, end: m.end }));
            if (await saveKey(key, clean, st)) {
              list = clean.map((m) => ({ ...m }));
              draw();
            }
          }, { size: 'sm', variant: 'primary' })));
    };
    draw();
    return wrap;
  }

  function meals() {
    const prayerWrap = h('div');
    // --- prayer times block: city / method / Asr, a preview and the time zone in use
    let prayerOpts = null;
    let preview = null;
    let previewError = '';
    let previewSeq = 0;

    function prayerLocationRows() {
      const cities = prayerOpts.cities;
      const chosen = P.selectedCity(s, cities);
      const citySt = status();
      const city = selectEl(P.cityOptions(cities), chosen, { 'aria-label': 'City for prayer times' });
      city.addEventListener('change', async () => {
        const patch = P.patchForCity(city.value, cities, s);
        if (!Object.keys(patch).length) return;
        const ok = await saveKeys(patch, citySt);
        if (!ok) city.value = P.selectedCity(s, cities);
        refreshPreview();
        drawPrayer();
      });
      const rows = [row('City', 'Prayer times are worked out on this computer for this place. Pick Custom for any other place.', city, citySt)];
      if (chosen === P.CUSTOM) {
        const lat = autoInput('prayer_lat', { type: 'number', min: -90, max: 90, step: 'any', 'aria-label': 'Latitude', style: 'max-width:140px' }, coordParse);
        const lon = autoInput('prayer_lon', { type: 'number', min: -180, max: 180, step: 'any', 'aria-label': 'Longitude', style: 'max-width:140px' }, coordParse);
        for (const part of [lat, lon]) part.el.addEventListener('change', () => refreshPreview());
        rows.push(row('Latitude and longitude', 'In degrees. North and east are positive, for example 51.5 and -0.12 for London.',
          h('div.row', lat.el, lon.el), h('span', lat.st, lon.st)));
      }
      const methodSt = status();
      const method = selectEl(prayerOpts.methods.map((m) => ({ value: m.id, label: m.label })), s.prayer_method || prayerOpts.default_method,
        { 'aria-label': 'Calculation method' });
      method.addEventListener('change', async () => { await saveKey('prayer_method', method.value, methodSt); refreshPreview(); });
      const asrSt = status();
      const asr = selectEl(prayerOpts.asr.map((m) => ({ value: m.id, label: m.label })), s.prayer_asr || prayerOpts.default_asr,
        { 'aria-label': 'Asr calculation' });
      asr.addEventListener('change', async () => { await saveKey('prayer_asr', asr.value, asrSt); refreshPreview(); });
      rows.push(
        row('Calculation method', 'Sets the Fajr and Isha angles. Choosing a city picks the usual one for that country.', method, methodSt),
        row('Asr', 'Standard shadow length (1x) or Hanafi (2x).', asr, asrSt));
      return rows;
    }

    function prayerPreviewBlock() {
      if (!P.hasLocation(s)) {
        return h('p.small.muted', 'Choose a city to see today’s times. Until then only the extra prayer times below are used.');
      }
      if (previewError) return h('p.small', { style: { color: 'var(--danger)' } }, previewError);
      if (!preview) return h('p.small.muted', 'Working out today’s times…');
      return h('div.stack-sm',
        h('span.setting-label', `Today (${D.formatDate(preview.date)})`),
        h('div.row', { style: { flexWrap: 'wrap', gap: 'var(--s-16)' } },
          P.timeRows(preview).map((t) => h('span', { class: t.muted ? 'small muted' : 'small' }, `${t.name} `, h('span.num.strong', t.time)))));
    }

    async function refreshPreview() {
      const seq = ++previewSeq;
      preview = null;
      previewError = '';
      if (!P.hasLocation(s)) { drawPrayer(); return; }
      try {
        const got = await api.get(`prayer/preview?${P.previewQuery(s, currentDay())}`);
        if (seq === previewSeq) preview = got;
      } catch (err) {
        if (seq === previewSeq) previewError = err.message;
      }
      if (seq === previewSeq) drawPrayer();
    }

    function drawPrayer() {
      const autoSt = status();
      const auto = switchEl('Calculate prayer times for this place', s.prayer_auto !== false, async (on, box) => {
        const ok = await saveKey('prayer_auto', on, autoSt);
        if (!ok) box.checked = !on;
      });
      const length = autoInput('prayer_block_min', { type: 'number', min: 10, max: 90, step: 5, 'aria-label': 'Minutes per prayer', style: 'max-width:100px' }, intParse);
      mount(prayerWrap, s.prayer_blocks ? h('div.stack-sm', { style: { paddingTop: 'var(--s-12)' } },
        h('span.setting-label', 'Prayer times'),
        h('p.small.muted', P.zoneLine(prayerOpts && prayerOpts.zone)),
        prayerOpts ? prayerLocationRows() : h('p.small.muted', 'Loading…'),
        prayerOpts ? prayerPreviewBlock() : null,
        h('div.setting-row',
          h('div.setting-text', h('span.setting-label', 'Use the calculated times'),
            h('span.setting-hint', "Worked out for each date, so they follow the season and daylight saving. Friday Dhuhr is Jumu'ah (at least an hour)."), autoSt),
          h('div.setting-control', auto)),
        h('div.setting-row',
          h('div.setting-text', h('span.setting-label', 'Minutes per prayer'),
            h('span.setting-hint', 'From the adhan. Includes getting there, so no extra buffer is added.'), length.st),
          h('div.setting-control', length.el)),
        h('span.setting-label', 'Extra prayer times'),
        h('span.setting-hint', 'Optional fixed blocks on top of the calculated ones.'),
        blockList('prayer_times', { addLabel: 'Add prayer', defaults: { name: '', start: '12:00', end: '12:20' } })) : null);
    }

    function loadPrayerOptions() {
      api.get('prayer/options').then((o) => { prayerOpts = o; refreshPreview(); drawPrayer(); }).catch(() => { prayerOpts = null; });
    }
    // --- end prayer times block
    const mealRows = h('div.stack-sm',
      h('span.setting-label', 'Meals'),
      h('span.setting-hint', 'Kept free every day, with the buffer around them.'),
      blockList('meals', { addLabel: 'Add meal', defaults: { name: '', start: '13:30', end: '14:15' } }));
    if (!prayerShown(s)) return [mealRows];
    const prayerSt = status();
    const prayer = switchEl('Protect prayer times', !!s.prayer_blocks, async (on, box) => {
      const ok = await saveKey('prayer_blocks', on, prayerSt);
      if (!ok) box.checked = !on;
      drawPrayer();
    });
    drawPrayer();
    loadPrayerOptions();
    return [
      mealRows,
      h('div.setting-row', { style: { marginTop: 'var(--s-16)' } },
        h('div.setting-text', h('span.setting-label', 'Prayer blocks'), prayerSt),
        h('div.setting-control', prayer)),
      prayerWrap,
    ];
  }

  function term() {
    const end = autoInput('term_end', { type: 'date', 'aria-label': role === 'other' ? txt.termEndLabel : 'Term end', style: 'max-width:170px' }, (v) => v);
    const start = autoInput('term_start', { type: 'date', 'aria-label': 'Term starts', style: 'max-width:170px' }, (v) => {
      if (!v || !s.term_end || v <= s.term_end) return v;
      toast('The first day is after the last day.', { tone: 'error' });
      start.el.value = s.term_start || '';
      return undefined;
    });
    const daysSt = status();
    const days = daysPicker(s.class_days || [], debounceSave('class_days', daysSt), { label: txt.classDaysLabel });
    const reviewSt = status();
    const review = selectEl(D.DOW_LONG.map((d, i) => ({ value: i, label: d })), s.review_day ?? 6, { 'aria-label': 'Weekly review day', style: 'max-width:170px' });
    review.addEventListener('change', () => saveKey('review_day', Number(review.value), reviewSt));
    return [
      role === 'other' ? null : row('Term starts', 'New class times start from this date. Optional.', start.el, start.st),
      row(txt.termEndLabel, `Weekly ${classes} repeat until this date. Leave it empty if you do not know it yet.`, end.el, end.st),
      row(txt.classDaysLabel, txt.classDaysHint, days, daysSt),
      row('Weekly review day', '15 minutes to look back and plan the next week.', review, reviewSt),
    ];
  }

  function debounceSave(key, st) {
    let t = null;
    return (value) => {
      clearTimeout(t);
      t = setTimeout(() => saveKey(key, value, st), 400);
    };
  }

  function targets() {
    const wt = { ...(s.weekly_targets || {}) };
    const st = status();
    const save = () => saveKey('weekly_targets', wt, st);
    const mods = modulesOf(s);
    const habitName = ((s.career || {}).habit || {}).name;
    const shown = TARGETS.filter((t) => (t.key !== 'club_blocks' || mods.club) && (t.key !== 'skill_sessions' || mods.career))
      .map((t) => (t.key === 'skill_sessions' && habitName ? { ...t, label: `${habitName} sessions` } : t))
      .map((t) => (t.key === 'academic_blocks' ? { ...t, label: `${mainWork} focus blocks` } : t));
    const rows = shown.map((t) => {
      const [lo, hi] = Array.isArray(wt[t.key]) ? wt[t.key] : [0, 0];
      const a = input({ type: 'number', min: 0, max: 50, step: 1, value: lo, 'aria-label': `${t.label} minimum` });
      const b = input({ type: 'number', min: 0, max: 50, step: 1, value: hi, 'aria-label': `${t.label} maximum` });
      const onChange = () => {
        let x = Math.max(0, Math.round(Number(a.value) || 0));
        let y = Math.max(0, Math.round(Number(b.value) || 0));
        if (y < x) [x, y] = [y, x];
        a.value = x; b.value = y;
        wt[t.key] = [x, y];
        save();
      };
      a.addEventListener('change', onChange);
      b.addEventListener('change', onChange);
      return row(t.label, t.hint, h('div.pair-input', a, h('span.small.muted', 'to'), b, h('span.small.muted', 'a week')));
    });
    const plan = input({ type: 'number', min: 0, max: 600, step: 5, value: wt.planning_min ?? 15, 'aria-label': 'Planning minutes per week', style: 'max-width:100px' });
    plan.addEventListener('change', () => { wt.planning_min = Math.max(0, Math.round(Number(plan.value) || 0)); save(); });
    return [
      h('p.small.muted', { style: { marginBottom: 'var(--s-8)' } }, 'Targets, not quotas. A range keeps them realistic.'),
      ...rows,
      row('Planning time', 'Minutes for the weekly review.', h('div.row', plan, h('span.small.muted', 'min')), st),
    ];
  }

  function reminders() {
    const leads = { ...(s.reminder_leads || {}) };
    const keys = [...new Set(['exam', 'quiz', 'assignment', 'lecture', ...Object.keys(leads).filter((k) => k !== 'default'), 'default'])];
    const st = status();
    // Hidden rows stay in `leads`, which is saved whole.
    const shownKeys = keys.filter((k) => leadShown(k, s));
    const labelFor = (k) => (k === 'lecture' ? capital(classes) : LEAD_LABELS[k] || k.replace(/_/g, ' '));
    const rows = shownKeys.map((k) => {
      const el = input({ value: D.formatLeadList(leads[k] || []), placeholder: 'e.g. 1d 2h', 'aria-label': `Reminder times for ${labelFor(k)}`, style: 'max-width:200px' });
      el.addEventListener('change', async () => {
        const parsed = el.value.trim() === '' ? [] : D.parseLeadList(el.value);
        if (parsed === null) {
          st.textContent = 'Use values like 3d 1d 2h 15m.';
          st.style.color = 'var(--danger)';
          return;
        }
        if (k === 'default' && !parsed.length) {
          st.textContent = '"Everything else" needs at least one time.';
          st.style.color = 'var(--danger)';
          return;
        }
        leads[k] = parsed;
        if (await saveKey('reminder_leads', leads, st)) el.value = D.formatLeadList(parsed);
      });
      return row(labelFor(k), null, el);
    });

    const notifWrap = h('div.setting-control');
    const drawNotif = () => {
      const state = notificationState();
      const label = { granted: 'On', denied: 'Blocked in the browser', default: 'Off', unsupported: 'Not supported here' }[state];
      mount(notifWrap,
        chip(label, { tone: state === 'granted' ? 'success' : 'neutral', dot: true }),
        state === 'default' ? button('Turn on', async () => { await enableNotifications(); drawNotif(); }, { size: 'sm', variant: 'primary', icon: 'bell' }) : null,
        button('Test', () => testReminder(), { size: 'sm', variant: 'ghost' }));
    };
    drawNotif();
    return [
      h('p.small.muted', { style: { marginBottom: 'var(--s-8)' } }, 'How long before each item Compass reminds you. Write times like 3d 1d 2h 15m.'),
      ...rows,
      h('div', st),
      h('div.setting-row',
        h('div.setting-text', h('span.setting-label', 'Desktop notifications'),
          h('span.setting-hint', 'Shown while Compass is open in a tab. Without them, reminders appear inside Compass.')),
        notifWrap),
    ];
  }

  // Alerts (V3-DESIGN D16, D17): Windows notifications, Start with Windows, a test, the last few, the exam runway.
  function alerts() {
    const wrap = h('div.alerts');
    let st = null;
    const feedback = h('div.alerts-feedback', { 'aria-live': 'polite' });

    function say(text, tone = 'info') {
      mount(feedback, text ? h('p.small', { class: tone === 'danger' ? 'alerts-note alerts-note-danger' : 'alerts-note' }, text) : null);
    }

    async function refresh() {
      try {
        st = await api.get('alerts', undefined, { quiet: true });
      } catch {
        mount(wrap, h('p.small.muted', 'The alert settings did not load. Reload the page to try again.'));
        return;
      }
      draw();
    }

    async function switchTo(path, on, done) {
      say('');
      try {
        st = await api.post(`alerts/${path}`, { on });
        toast(done, { tone: 'success' });
      } catch (err) {
        say(err.message || 'That did not work.', 'danger');
      }
      draw();
    }

    async function sendTest() {
      say('');
      try {
        const res = await api.post('alerts/test', {});
        st = res;
        const view = A.testResult(res.test, res.host);
        say(view.text, view.tone);
      } catch (err) {
        say(err.message || 'That did not work.', 'danger');
      }
      draw();
    }

    async function planRunway() {
      say('');
      try {
        const res = await api.post('runway/plan', {});
        const view = A.runwayResult(res);
        say(view.text, view.tone === 'warn' ? 'danger' : 'info');
        store.emit('tasks');
        st = await api.get('alerts', undefined, { quiet: true });
      } catch (err) {
        say(err.message || 'That did not work.', 'danger');
      }
      draw();
    }

    function switchRow(label, hint, view, onPress) {
      return h('div.setting-row',
        h('div.setting-text',
          h('span.setting-label', label),
          h('span.setting-hint', view.text)),
        h('div.setting-control',
          chip(view.chip, { tone: view.tone, dot: true }),
          view.action ? button(view.actionLabel, () => onPress(view.action === 'on'), { size: 'sm', variant: view.action === 'on' ? 'primary' : 'ghost' }) : null));
    }

    function recentList() {
      const list = st.recent || [];
      return h('div.stack-xs',
        h('span.setting-label', 'Last notifications'),
        list.length
          ? h('ul.alerts-recent', list.map((n) => h('li.small', A.recentLine(n, st.host))))
          : h('p.small.muted', txt.alertsEmpty));
    }

    function runwayBlock() {
      const offer = A.runwayOffer(st.runway);
      if (!A.showRunwayRow(role, offer)) return null;
      return h('div.setting-row',
        h('div.setting-text',
          h('span.setting-label', 'Study sessions before exams'),
          h('span.setting-hint', A.RUNWAY_NOTE),
          offer ? h('span.setting-hint', offer.text) : null),
        offer ? h('div.setting-control', button(offer.label, planRunway, { size: 'sm', variant: 'primary' })) : null);
    }

    function draw() {
      const line = A.statusLine(st);
      const tone = A.statusTone(st);
      const names = A.hostLabels(st);
      const whereOff = A.whereToDisable(st.host);
      mount(wrap,
        h('div.callout.alerts-status', { 'data-tone': tone, role: 'status' },
          icon(tone === 'success' ? 'check' : 'bell'),
          h('span.strong', line)),
        switchRow(names.notifications, null, A.windowsView(st.windows, st.host), (on) => switchTo('windows', on, `${names.notifications} are ${on ? 'on' : 'off'}.`)),
        h('p.small.muted.alerts-note', txt.notificationNote || A.NOTIFICATION_NOTE),
        switchRow(names.startup, null, A.startupView(st.startup, st.host), (on) => switchTo('startup', on, A.startupDone(on, st.host))),
        h('div.setting-row',
          h('div.setting-text', h('span.setting-label', 'Check that it works'),
            h('span.setting-hint', 'Shows one now, so you can see what a reminder looks like.')),
          h('div.setting-control', button('Send a test notification', sendTest, { size: 'sm', variant: 'secondary', icon: 'bell' }))),
        feedback,
        recentList(),
        runwayBlock(),
        whereOff.length ? details({
          summary: 'Where to switch this off',
          body: h('ul.small.muted.alerts-where', whereOff.map((x) => h('li', x))),
        }) : null);
    }

    mount(wrap, loading('Checking alerts', { lines: 2 }));
    refresh();
    return [wrap];
  }

  // Email (V3-DESIGN 4.4, D12, D15): classic Outlook read on this computer, read only.
  function email() {
    const wrap = h('div.alerts.email');
    let st = null;
    let busy = false;
    const feedback = h('div.alerts-feedback', { 'aria-live': 'polite' });

    function say(text, tone = 'info') {
      mount(feedback, text ? h('p.small', { class: tone === 'danger' ? 'alerts-note alerts-note-danger' : 'alerts-note' }, text) : null);
    }

    async function refresh() {
      try {
        st = await api.get('email/status', undefined, { quiet: true });
      } catch {
        mount(wrap, h('p.small.muted', 'The email settings did not load. Reload the page to try again.'));
        return;
      }
      draw();
    }

    async function setOn(on) {
      say('');
      try {
        await saveSettings({ email: { enabled: on } });
        toast(on ? 'Compass will read your email every 30 minutes.' : 'Email updates are off.', { tone: 'success' });
      } catch (err) {
        say(err.message || 'That did not work.', 'danger');
      }
      refresh();
    }

    async function checkNow() {
      if (busy) return;
      busy = true;
      say('');
      const before = st && st.last_check;
      draw();
      try {
        await api.post('email/check', {});
        for (let i = 0; i < 40; i += 1) {
          await new Promise((resolve) => setTimeout(resolve, 3000));
          st = await api.get('email/status', undefined, { quiet: true });
          if (st.last_check !== before) break;
        }
        if (st.last_check === before) say('Outlook is still being read. The result will show here at the next check.');
        store.emit('assessments');
      } catch (err) {
        say(err.message || 'That did not work.', 'danger');
      }
      busy = false;
      draw();
    }

    function emailSwitch() {
      const sw = switchEl(null, I.isOn(st), (on) => setOn(on));
      sw.querySelector('input').setAttribute('aria-label', 'Read email every 30 minutes'); // the label sits in the row beside it
      return sw;
    }

    function draw() {
      const view = I.statusView(st);
      mount(wrap,
        h('div.callout.alerts-status', { 'data-tone': view.tone, role: 'status' },
          icon(view.tone === 'success' ? 'check' : 'info'),
          h('span.strong', view.text.replace('university account', txt.mailAccount))),
        h('p.small.muted.alerts-note', I.EMAIL_NOTE),
        h('div.setting-row',
          h('div.setting-text',
            h('span.setting-label', 'Read email every 30 minutes'),
            h('span.setting-hint', txt.emailHint)),
          h('div.setting-control', emailSwitch())),
        h('div.setting-row',
          h('div.setting-text', h('span.setting-label', 'Check email now'), h('span.setting-hint', I.lastLine(st))),
          h('div.setting-control', button(busy ? 'Reading…' : 'Check email now', checkNow, { size: 'sm', variant: 'secondary', disabled: busy }))),
        feedback,
        details({
          summary: 'One-time setup',
          body: h('ol.small.muted', I.SETUP_STEPS.map((x) => h('li', x.replace('university account', txt.mailAccount)))),
        }));
    }

    mount(wrap, loading('Checking email', { lines: 2 }));
    refresh();
    return [wrap];
  }

  // ------------------------------------------------ General
  function general() {
    const name = autoInput('profile_name', { 'aria-label': 'Your name', autocomplete: 'name', maxlength: 80, placeholder: 'Your name' }, (v) => v.trim());
    const uni = autoInput('university', { 'aria-label': txt.orgLabel, maxlength: 120, placeholder: txt.orgExample }, (v) => v.trim());
    const prog = autoInput('programme', { 'aria-label': txt.programmeLabel, maxlength: 120, placeholder: txt.programmeExample }, (v) => v.trim());
    const sid = autoInput('student_id', { 'aria-label': txt.idLabel, maxlength: 40, placeholder: 'Optional', inputmode: 'numeric' }, (v) => v.trim());

    const modSt = status();
    const mods = modulesOf(s);
    const modRows = Object.keys(MODULE_LABELS).map((key) => switchEl(MODULE_LABELS[key], mods[key], async (on, box) => {
      const next = { ...modulesOf(s), [key]: on };
      const ok = await saveKeys(prayerPatch(s, next), modSt);
      if (!ok) box.checked = !on;
    }));

    const weekSt = status();
    const weekStartSel = selectEl([{ value: 1, label: 'Monday' }, { value: 6, label: 'Saturday' }, { value: 0, label: 'Sunday' }], weekStartDay(s), { 'aria-label': 'Week starts on', style: 'max-width:170px' });
    weekStartSel.addEventListener('change', () => saveKey('week_start', Number(weekStartSel.value), weekSt));

    const theme = segmented({
      label: 'Theme',
      options: [{ value: 'auto', label: 'Match system' }, { value: 'light', label: 'Light' }, { value: 'dark', label: 'Dark' }],
      value: getTheme(),
      onChange: (v) => { setTheme(v); toast('Theme updated.'); },
    });

    const updSt = status();
    const updSwitch = switchEl('Check for new versions once a day', true, async (on, box) => {
      try {
        await api.put('update', { enabled: on });
        updSt.textContent = on ? 'On' : 'Off';
      } catch (err) {
        box.checked = !on;
        toast(err.message, { tone: 'error' });
      }
    }, { hint: 'Asks GitHub for the latest release number and nothing else. Compass never installs anything by itself.' });
    api.get('update', undefined, { quiet: true }).then((u) => { updSwitch.querySelector('input').checked = u.enabled !== false; }).catch(() => {});

    // Past terms (newest first); the block stays empty until there is one.
    const pastTerms = h('div');
    api.get('terms', undefined, { quiet: true }).then(({ past }) => {
      if (!past.length) return;
      const archived = store.courses({ includeArchived: true });
      mount(pastTerms, row('Past terms', `Their ${containers} are archived, not deleted.`, h('ul.small', past.map((t) => h('li',
        `${t.name}: ${t.start ? `${D.formatDate(t.start)} to ` : 'ended '}${D.formatDate(t.end)}, ${plural(t.count, `archived ${container}`)}`,
        archivedOfTerm(archived, t.name).map((c, i) => [i ? ', ' : ': ', h('a', { href: `#/courses/${c.id}` }, c.code)]))))));
    }).catch((err) => mount(pastTerms, h('p.small.muted', `Past terms did not load: ${err.message}`)));

    return [
      roleCard(),
      row('Your name', txt.nameHint, name.el, name.st),
      row(txt.orgLabel, null, uni.el, uni.st),
      row(txt.programmeLabel, null, prog.el, prog.st),
      row(txt.idLabel, 'Only used in email drafts. Stays on this computer.', sid.el, sid.st),
      h('div.setting-row', { style: { marginTop: 'var(--s-16)' } },
        h('div.setting-text', h('span.setting-label', 'Sections to show'),
          h('span.setting-hint', 'Switch off what you do not use. Nothing is deleted; turning one back on shows it again.'), modSt),
        h('div.setting-control', { style: { flexDirection: 'column', alignItems: 'flex-start' } }, modRows)),
      row('Week starts on', 'Sets the first day in the calendar, the weekly review and weekly totals.', weekStartSel, weekSt),
      row('Theme', 'Saved in this browser and on this computer.', theme),
      h('div.setting-row',
        h('div.setting-text', h('span.setting-label', 'Updates'), updSt),
        h('div.setting-control', updSwitch)),
      // Other has no terms; the row stays only for courses left over from another role.
      s.role === 'other' && !(s.term_end && store.courses().some((c) => !isWorkKind(c.kind))) ? null : row('New term', `Archive last term’s ${containers} and set the new dates. A backup is saved first.`,
        button('Start a new term', () => openNewTerm({ onDone: () => { offRoleWatch(); return render(root, ctx); } }), { size: 'sm', variant: 'secondary' })),
      pastTerms,
      row('First-run setup', 'Walk through the welcome questions again. Your data is not changed unless you change an answer.',
        button('Run setup again', () => navigate('#/setup'), { size: 'sm', variant: 'secondary' })),
    ];
  }

  // Backup and restore: a copy of everything as one file, and putting such a file back.
  function backupBlock() {
    const out = h('div', { 'aria-live': 'polite' });
    const fileIn = input({ type: 'file', accept: '.db,application/octet-stream', 'aria-label': 'Choose a Compass backup file', style: 'height:auto;padding:6px' });

    async function restore() {
      const file = fileIn.files && fileIn.files[0];
      if (!file) {
        toast('Choose a Compass backup file (.db) first.', { tone: 'warn' });
        return;
      }
      const ok = await confirmDialog({
        title: 'Replace your data with this file?',
        message: `Everything in Compass is replaced by the contents of ${file.name}. A copy of your current data is saved in the backups folder first, so this can be undone by restoring that copy.`,
        confirmLabel: 'Restore', danger: true,
      });
      if (!ok) return;
      const res = await api.post('restore', file);
      mount(out, h('div.callout.callout-accent', icon('check'),
        h('div.stack-sm.grow', h('span.strong', res.message || 'Restored.'),
          h('div.row', button('Reload Compass', () => location.reload(), { size: 'sm', variant: 'primary' })))));
    }

    return [
      row('Download a backup', `One file with all your ${containers}, tasks and settings. Keep it somewhere safe. It is not encrypted.`,
        h('a.btn.btn-secondary.btn-sm', { href: '/api/backup/download', download: '' }, icon('download'), h('span.btn-label', 'Download backup'))),
      h('div.setting-row',
        h('div.setting-text', h('span.setting-label', 'Restore from a file'),
          h('span.setting-hint.wrap-anywhere', `Use a file downloaded from Compass above, or one from the backups folder${store.get('backupsDir') ? ` (${store.get('backupsDir')})` : ''}. Only Compass databases are accepted.`)),
        h('div.setting-control', { style: { flexDirection: 'column', alignItems: 'stretch' } },
          fileIn, h('div.row-end', button('Restore', restore, { size: 'sm', variant: 'danger', icon: 'upload' })))),
      out,
    ];
  }

  function files() {
    let list = [...(s.allowed_roots || [])];
    const st = status();
    const wrap = h('div.stack-sm', { style: { width: '100%' } });
    const draw = () => {
      mount(wrap,
        list.map((p, i) => {
          const el = input({ value: p, 'aria-label': 'Folder path', placeholder: txt.folderExample });
          el.addEventListener('input', () => { list[i] = el.value; });
          return h('div.row.nowrap', el, iconButton('x', 'Remove folder', () => { list.splice(i, 1); draw(); }, { size: 'sm' }));
        }),
        h('div.row',
          button('Add folder', () => { list.push(''); draw(); }, { size: 'sm', variant: 'ghost', icon: 'plus' }),
          h('span.spacer'), st,
          button('Save', async () => {
            const clean = list.map((x) => x.trim()).filter(Boolean);
            if (await saveKey('allowed_roots', clean, st)) { list = clean; draw(); }
          }, { size: 'sm', variant: 'primary' })));
    };
    draw();
    return [
      h('p.small.muted', { style: { marginBottom: 'var(--s-8)' } }, `Compass only opens files inside these folders and the ${container} folders.`),
      wrap,
    ];
  }

  function moodle() {
    const wrap = h('div.stack');
    let st = null;
    let handler = null;
    let watch = null;

    async function refresh() {
      try {
        st = await api.get('moodle/status', undefined, { quiet: true });
        handler = await api.get('moodle/handler', undefined, { quiet: true }).catch(() => null);
      } catch (err) {
        st = null;
        mount(wrap, h('p.small.muted', err.message || 'Moodle status did not load.'),
          button('Try again', refresh, { size: 'sm', variant: 'ghost' }));
        return;
      }
      draw();
    }

    function message(box, text, tone) {
      mount(box, text ? h('p.small.moodle-msg', { class: tone === 'danger' ? 'is-danger' : '', role: tone === 'danger' ? 'alert' : null }, text) : null);
    }

    // With one-click connect on, the key arrives through tools/moodle_link.py; watch for it for 10 minutes.
    function watchConnect(before, feedback) {
      if (watch) clearInterval(watch);
      let tries = 0;
      watch = setInterval(async () => {
        tries += 1;
        if (!document.body.contains(wrap) || tries > 300) { clearInterval(watch); watch = null; return; }
        try {
          const s = await api.get('moodle/status', undefined, { quiet: true });
          if (M.connectedSince(s, before)) {
            clearInterval(watch); watch = null;
            toast(M.connectedLine(s) || 'Connected to Moodle.', { tone: 'success' });
            await refresh();
          }
        } catch { /* Compass busy or restarting: try again on the next tick */ }
      }, 2000);
      message(feedback, 'Waiting for Moodle… choose Open when your browser asks about Python.', 'info');
    }

    async function openMoodle(notice, feedback) {
      const res = await api.post('moodle/connect/start', {});
      if (M.handlerView(handler).state === 'on') watchConnect(st && st.connected_at, feedback);
      const win = window.open(res.launch_url, '_blank');
      if (win) win.opener = null;
      mount(notice, h('p.small.muted', win ? 'Moodle opened in a new tab. ' : 'Your browser blocked the new tab. ',
        h('a', { href: res.launch_url, target: '_blank', rel: 'noopener noreferrer' }, 'Open it again'),
        ' if you need to reload it. This link works for 10 minutes.'));
    }

    function connectBlock() {
      const notice = h('div');
      const feedback = h('div', { 'aria-live': 'polite' });
      const area = textarea({
        rows: 3, placeholder: 'moodlemobile://token=...', spellcheck: false, autocomplete: 'off',
      });
      async function connect() {
        const problem = M.pasteProblem(area.value);
        if (problem) { message(feedback, problem, 'danger'); return; }
        message(feedback, 'Checking with Moodle…', 'info');
        try {
          const res = await api.post('moodle/connect', { link: M.extractLink(area.value) });
          area.value = '';
          toast(res.message, { tone: 'success' });
          await refresh();
        } catch (err) {
          message(feedback, err.message, 'danger');
        }
      }
      const oneClick = M.handlerView(handler).state === 'on';
      const paste = h('div.stack-sm',
        ...(oneClick ? [] : [h('ol.moodle-steps', M.CONNECT_STEPS.map((t) => h('li', t)))]),
        h('div.moodle-paste', field('Paste the link', area)),
        h('div.row', button('Connect', connect, { variant: 'secondary' })));
      return h('div.stack-sm',
        oneClick ? h('ol.moodle-steps', M.ONE_CLICK_STEPS.map((t) => h('li', t))) : null,
        h('div.row', button('Open Moodle', () => openMoodle(notice, feedback), { variant: 'primary', icon: 'external' })),
        notice,
        feedback,
        oneClick ? details({ summary: 'Paste a link instead', body: paste }) : paste,
        h('ul.small.muted.moodle-notes', M.CONNECT_NOTES.map((t) => h('li', t))));
    }

    function handlerBlock() {
      const view = M.handlerView(handler);
      if (view.state === 'unavailable') return null;
      const feedback = h('div', { 'aria-live': 'polite' });
      async function act() {
        try {
          handler = view.action === 'remove' ? await api.del('moodle/handler') : await api.post('moodle/handler', {});
          toast(view.action === 'remove' ? 'One-click connect is off.' : 'One-click connect is on.', { tone: 'success' });
          draw();
        } catch (err) {
          message(feedback, err.message, 'danger');
        }
      }
      return h('div.stack-xs',
        h('div.setting-row',
          h('div.setting-text', h('span.setting-label', 'One-click connect'),
            h('span.setting-hint', view.text)),
          view.action ? h('div.setting-control', button(view.actionLabel, act, { size: 'sm', variant: view.action === 'remove' ? 'ghost' : 'secondary' })) : null),
        view.state === 'off' ? h('p.small.muted', "Set up lets Windows hand Moodle's sign-in link to Compass, so you skip F12. It adds one setting for your Windows account only, and Turn off removes it.") : null,
        feedback);
    }

    function fallbackBlock() {
      const feedback = h('div', { 'aria-live': 'polite' });
      const link = input({
        type: 'text', placeholder: 'https://moodle.example.edu/calendar/export_execute.php?...',
        autocomplete: 'off', spellcheck: false,
      });
      async function save() {
        if (!M.looksLikeCalendarUrl(link.value)) {
          message(feedback, 'That is not the calendar link. It starts with https://moodle.example.edu/calendar/export_execute.php', 'danger');
          return;
        }
        try {
          await api.put('moodle/fallback', { url: link.value.trim() });
          link.value = '';
          await refresh();
          toast('Calendar link saved.', { tone: 'success' });
        } catch (err) {
          message(feedback, err.message, 'danger');
        }
      }
      async function remove() {
        await api.del('moodle/fallback');
        toast('Calendar link removed.');
        await refresh();
      }
      return details({
        summary: 'Calendar link instead (deadlines only)',
        open: !!(st && st.fallback_ics),
        body: h('div.stack-sm',
          h('p.small.muted', 'If you would rather not use a key: in Moodle open Calendar, then Export calendar, pick the events and time, then Get calendar URL. Paste it here. Compass keeps it as safely as the key and reads deadlines from it, nothing else.'),
          h('p.small', M.fallbackLine(st)),
          h('div.moodle-paste', field('Calendar link', link)),
          feedback,
          h('div.row',
            button('Save link', save, { size: 'sm', variant: 'secondary' }),
            st && st.fallback_ics ? button('Remove link', remove, { size: 'sm', variant: 'ghost' }) : null)),
      });
    }

    // Checking Moodle (V3 step 5): read it, review the changes, apply the ones you tick. Nothing is applied by itself.
    function checkBlock() {
      const pending = M.pendingLine(st);
      return h('div.stack-sm',
        h('div.row',
          button('Check Moodle now', () => openMoodleCheck({ onClose: () => { refresh(); } }), { variant: 'primary', icon: 'repeat' }),
          h('span.small.muted', M.lastCheckLine(st), pending ? ` ${pending}` : '')),
        h('p.small.muted', M.ATTENDANCE_NOTE),
        coursesBlock());
    }

    // The Moodle courses Compass has seen, and which Compass course each one belongs to.
    function coursesBlock() {
      const box = h('div.stack-sm');
      async function load() {
        let list = [];
        try {
          list = await api.get('moodle/courses', undefined, { quiet: true });
        } catch {
          return;
        }
        if (!list.length) { mount(box); return; }
        const todo = M.unmapped(list);
        mount(box, details({
          summary: todo.length ? `${capital(containers)} (${todo.length} to link)` : capital(containers),
          open: todo.length > 0,
          body: h('ul.list', list.map(courseRow)),
        }));
      }
      function courseRow(c) {
        const view = M.courseStateView(c);
        const pick = selectEl(M.mappingOptions(store.courses(), c), M.mappingValue(c), { 'aria-label': `Compass ${container} for ${c.shortname || c.fullname}` });
        pick.addEventListener('change', async () => {
          const body = M.mappingBody(pick.value);
          if (!body) return;
          try {
            await api.put(`moodle/courses/${c.moodle_id}`, body);
            toast('Saved.', { tone: 'success' });
            await refresh();
          } catch (err) {
            toast(err.message || 'That did not save.', { tone: 'warn' });
          }
        });
        return h('li.list-item.moodle-course',
          h('div.list-item-main',
            h('span.list-item-title', c.shortname || c.fullname),
            h('div.list-item-meta', chip(view.text, { tone: view.tone }), c.fullname && c.fullname !== c.shortname ? h('span', c.fullname) : null)),
          h('div.list-item-actions', pick));
      }
      load();
      return box;
    }

    async function disconnect() {
      const ok = await confirmDialog({
        title: 'Disconnect from Moodle?',
        message: 'Compass forgets the key. Your phone app is not affected. You can connect again any time.',
        confirmLabel: 'Disconnect', danger: true,
      });
      if (!ok) return;
      await api.del('moodle/connect');
      toast('Disconnected. The key was removed from this computer.');
      await refresh();
    }

    // The site address comes from the moodle_url setting: nothing is built in.
    function addressBlock() {
      const st2 = status();
      const el = input({
        type: 'url', value: s.moodle_url || '', placeholder: txt.moodleExample,
        autocomplete: 'off', spellcheck: false, 'aria-label': 'Moodle address',
      });
      el.addEventListener('change', async () => {
        if (await saveKey('moodle_url', el.value.trim(), st2)) draw();
        else el.value = s.moodle_url || '';
      });
      return row('Moodle address', `The web address of ${txt.moodleSite} site, starting with https://. Works with any Moodle site that allows the mobile web service.`, el, st2);
    }

    function draw() {
      if (!s.moodle_url) {
        mount(wrap, addressBlock(), h('p.small.muted', `Enter ${txt.moodleSite} address above. The connection steps appear once it is set.`));
        return;
      }
      const view = M.statusView(st);
      const head = h('div.stack-xs',
        h('div.row', chip(view.chip, { tone: view.tone, dot: true }), h('span.strong', view.headline)),
        h('p.small.muted', view.detail));
      if (view.state === 'unavailable') {
        mount(wrap, head);
        return;
      }
      mount(wrap,
        addressBlock(),
        head,
        handlerBlock(),
        view.state === 'connected'
          ? h('div.stack-sm',
            checkBlock(),
            h('div.row', button('Disconnect', disconnect, { size: 'sm', variant: 'ghost' })),
            details({ summary: 'Get a new key', body: connectBlock() }))
          : connectBlock(),
        fallbackBlock());
    }

    mount(wrap, loading('Checking Moodle', { lines: 2 }));
    refresh();
    return [wrap];
  }

  function data() {
    const result = h('div');
    const fileIn = input({ type: 'file', accept: '.ics,text/calendar', 'aria-label': 'Choose an .ics file', style: 'height:auto;padding:6px' });
    const courseSel = selectEl([{ value: '', label: `Match ${containers} automatically` }, ...store.courses().map((c) => ({ value: c.id, label: `Put unmatched items in ${c.code}` }))], '', { 'aria-label': `Default ${container}`, style: 'max-width:300px' });

    async function runImport() {
      const file = fileIn.files && fileIn.files[0];
      if (!file) {
        toast('Choose an .ics calendar file first.', { tone: 'warn' });
        return;
      }
      const text = await file.text();
      const body = { text };
      if (courseSel.value) body.course_id = Number(courseSel.value);
      const res = await api.post('import/ics', body);
      store.emit('assessments');
      if (res.classes) store.emit('events');
      const unmatched = res.unmatched || [];
      // Courses the file names that are not here yet (never when everything unmatched was sent to one course).
      const found = courseSel.value ? [] : coursesFromImport(unmatched, roleOf(s), store.courses().map((c) => c.code));
      const triage = routeVisible('triage', store.get('settings') || s);
      // The suggestions come from event names, so they are shown to be checked before anything is added.
      const addFound = async () => {
        const saved = await formDialog({
          title: `Add ${containers} and import again`,
          description: `Check each one. Keep the code as the calendar writes it, so its items can be matched. Clear a code to leave that ${container} out.`,
          fields: found.flatMap((c, i) => [
            { name: `code_${i}`, label: 'Code', type: 'text' },
            { name: `title_${i}`, label: 'Title', type: 'text' },
          ]),
          values: Object.fromEntries(found.flatMap((c, i) => [[`code_${i}`, c.code], [`title_${i}`, ownTitle(c)]])),
          submitLabel: 'Add and import',
          onSubmit: async (v) => {
            const rows = found.map((c, i) => ({ code: v[`code_${i}`] || '', title: v[`code_${i}`] ? v[`title_${i}`] : '' }));
            const { courses, errors } = courseRowsToPayloads(rows, store.courses().map((c) => c.code), { kind: found[0].kind });
            if (errors.length) throw new Error(errors.join('. '));
            if (!courses.length) throw new Error(`Keep at least one code, or press Cancel.`);
            try {
              for (const course of courses) await api.post('courses', course);
            } finally {
              await refreshCourses();
            }
          },
        });
        if (saved) await runImport();
      };
      mount(result, h('div.callout.callout-accent', icon('check'),
        h('div.stack-sm.grow',
          h('span.strong', importHeadline(res)),
          ...[...importAdded(res), ...importNotes(res)].map((note) => h('span.small', note)),
          unmatched.length ? h('div.stack-xs',
            h('span.small', unmatchedText(unmatched.length, { container, triage, none: !store.courses().length })),
            h('ul.small.muted', unmatched.slice(0, 8).map((u) => h('li', typeof u === 'string' ? u : (u.summary || u.title || JSON.stringify(u))))),
            found.length ? h('div.row', button(`Add ${found.map((c) => c.code).join(', ')} and import again…`, addFound, { size: 'sm', variant: 'primary' })) : null) : null,
          h('div.row', triage ? linkButton('Review deadlines in Triage', '#/triage?step=3', { size: 'sm' })
            : linkButton('Open Calendar', '#/calendar', { size: 'sm' })))));
      toast('Calendar imported.', { tone: 'success' });
    }

    const backupOut = h('div');
    const healthEl = h('span.small.muted', '');
    api.get('health', undefined, { quiet: true }).then((x) => { healthEl.textContent = `Compass ${x.version || ''}`.trim(); }).catch(() => {});

    return [
      row('Export calendar (.ics)', 'For Outlook or your phone. Includes reminders.',
        h('div.row',
          h('a.btn.btn-secondary.btn-sm', { href: '/api/export.ics?scope=all', download: '' }, icon('download'), h('span.btn-label', 'Everything')),
          h('a.btn.btn-ghost.btn-sm', { href: '/api/export.ics?scope=academic', download: '' }, h('span.btn-label', `${mainWork} only`)))),
      h('div.setting-row',
        h('div.setting-text', h('span.setting-label', 'Import a calendar (.ics)'),
          h('span.setting-hint', txt.importHint)),
        h('div.setting-control', { style: { flexDirection: 'column', alignItems: 'stretch' } },
          fileIn, courseSel,
          h('div.row-end', button('Import', runImport, { size: 'sm', variant: 'primary', icon: 'upload' })))),
      result,
      ...backupBlock(),
      row('Automatic backups', 'Compass also backs up on every start (newest 14 kept).',
        h('div.stack-sm', { style: { alignItems: 'flex-end' } },
          button('Back up now', async () => {
            const res = await api.post('backup', {});
            mount(backupOut, h('div.row', h('code.small.wrap-anywhere', res.path), iconButton('copy', 'Copy backup path', () => copyText(res.path), { size: 'sm' })));
            if (res.damaged) toast('Your data file is damaged, so this copy is not a good backup. Restore an older one.', { tone: 'error' });
            else toast('Backup saved.', { tone: 'success' });
          }, { size: 'sm' }),
          backupOut)),
      row('Version', null, healthEl),
    ];
  }

  const builders = { general, rhythm, meals, term, targets, reminders, alerts, files, moodle, email, data };
  const sections = settingsSections(SECTIONS, s);
  const nav = h('nav.settings-nav', { 'aria-label': 'Settings sections' },
    sections.map((sec) => button(sec.label, () => {
      const el = document.getElementById(`settings-${sec.id}`);
      if (el) el.scrollIntoView({ behavior: 'smooth', block: 'start' });
    }, { size: 'sm', variant: 'ghost' })));

  mount(root,
    pageHeader({ title: 'Settings', subtitle: 'Changes save as you go.' }),
    nav,
    h('div.stack-lg', sections.map((sec) => card({
      id: `settings-${sec.id}`,
      title: sec.label,
      body: h('div', builders[sec.id]()),
    }))));

  const section = ctx.query.get('section');
  if (section) {
    const el = document.getElementById(`settings-${section}`);
    if (el) requestAnimationFrame(() => el.scrollIntoView({ block: 'start' }));
  }
  return undefined;
}
