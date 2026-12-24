// Weekly review: eight short questions, with the facts Compass already knows beside each one.
// Week starts on the week_start setting. Data: GET|PUT /api/reviews/<week_start>, GET /api/reviews/<week_start>/prefill,
// GET /api/stats/week?start=, GET /api/reviews (history). Answers autosave; about 15 minutes is the goal.
// ?week=YYYY-MM-DD opens another week.

import { api, asList } from '../api.js';
import { store, currentDay, weekStartDay } from '../store.js';
import {
  h, mount, button, iconButton, chip, card, pageHeader, emptyState, asyncSection, toast,
  textarea, progressBar, riskChip, dueChip, icon, plural, categoryChip, debounce,
} from '../ui.js';
import { words, roleOf, reviewQuestions } from '../rolekit.js';
import { moduleOn, routeVisible } from '../modulekit.js';
import * as D from '../dates.js';

const QUESTIONS = [
  { key: 'q1', text: 'Which courses are at risk?', hint: 'Name them, and what each one needs this week.' },
  { key: 'q2', text: 'Were attendance warnings and deadlines addressed?', hint: 'What is settled, and what still needs an email or a conversation?' },
  { key: 'q3', text: 'What are the top 3 academic tasks for next week?', hint: 'Three is enough. Put the most important first.' },
  { key: 'q4', text: 'Which research deliverables are due?', hint: 'Anything promised to a supervisor or the team.' },
  { key: 'q5', text: 'What does my club need from me personally?', hint: 'Only what nobody else can do.' },
  { key: 'q6', text: 'What can I delegate or postpone?', hint: 'Name a person or a new date for each one.' },
  { key: 'q7', text: 'Did I make progress without sacrificing sleep or essential university work?', hint: 'An honest yes or no is plenty.' },
  { key: 'q8', text: 'What should I stop doing?', hint: 'One thing is a great answer.' },
];
/** The questions this role and its modules are asked, keeping any that already has an answer. */
const questionsFor = (answers) => reviewQuestions(QUESTIONS, store.get('settings'), answers);

function targetLabel(key, settings) {
  if (key === 'academic_blocks') return `${words(settings).mainWork} blocks`;
  return TARGET_LABEL[key] || key.replace(/_/g, ' ');
}

const TARGET_LABEL = {
  club_blocks: 'Club blocks', skill_sessions: 'Skill habit sessions',
};
const STATE = {
  below: { label: 'Below range', tone: 'info', line: 'Below the range is information, not a grade.' },
  in_range: { label: 'In range', tone: 'success' },
  above: { label: 'Above range', tone: 'warn', line: 'Above the range. Rest counts as work too.' },
};

const isStudent = () => roleOf(store.get('settings')) === 'student';
const clubAsked = () => isStudent() || moduleOn(store.get('settings'), 'club');

export async function render(root, ctx) {
  const thisWeek = D.weekStart(currentDay(), weekStartDay());
  const asked = ctx.query.get('week');
  const week = asked && D.isDateStr(asked) ? D.weekStart(asked, weekStartDay()) : thisWeek;
  const weekEnd = D.addDays(week, 6);
  const rel = week === thisWeek ? 'This week' : week === D.addDays(thisWeek, -7) ? 'Last week' : week === D.addDays(thisWeek, 7) ? 'Next week' : null;
  const go = (w) => { location.hash = `#/review${w === thisWeek ? '' : `?week=${w}`}`; };

  const answers = {};
  let loaded = false;
  let dirty = false;
  let saving = false;
  let statusEl = null;
  let countEl = null;
  let shown = QUESTIONS;
  const saveSoon = debounce(() => save({ quiet: true }), 900);

  const form = asyncSection(async () => {
    const [review, prefill] = await Promise.all([
      api.get(`reviews/${week}`),
      api.get(`reviews/${week}/prefill`, undefined, { quiet: true }).then((p) => ({ ok: true, p })).catch((e) => ({ ok: false, e })),
    ]);
    return { review, prefill };
  }, (data) => questionsBody(data), { loadingLabel: 'Opening the review', lines: 6 });
  const stats = asyncSection(() => api.get('stats/week', { start: week }), (s) => statsBody(s), { loadingLabel: 'Loading the week', lines: 4 });
  const history = asyncSection(() => api.get('reviews').then(asList), (rows) => historyBody(rows), { loadingLabel: 'Loading past reviews', lines: 3 });
  for (const t of ['tasks', 'focus', 'assessments', 'attendance']) store.on(t, () => stats.reload({ quiet: true }), { signal: ctx.signal });

  mount(root,
    pageHeader({
      eyebrow: rel ? `Weekly review · ${rel}` : 'Weekly review',
      title: `${D.formatDate(week, 'dm')} to ${D.formatDate(weekEnd, 'dm')}`,
      subtitle: 'About fifteen minutes. Short answers are fine, and leaving a question blank is fine too.',
      actions: [
        iconButton('chevron-left', 'Previous week', () => go(D.addDays(week, -7)), { variant: 'secondary' }),
        week !== thisWeek ? button('This week', () => go(thisWeek), { size: 'sm', variant: 'secondary' }) : null,
        iconButton('chevron-right', 'Next week', () => go(D.addDays(week, 7)), { variant: 'secondary' }),
      ],
    }),
    h('div.layout-split',
      h('div.stack-lg', form),
      h('div.stack-lg',
        card({ title: 'How the week went', subtitle: 'Targets are ranges, not quotas.', body: stats }),
        card({ title: 'Past reviews', body: history }))));

  return () => { if (dirty) save({ quiet: true }); saveSoon.cancel(); };

  // ------------------------------------------------------------ questions
  function questionsBody({ review, prefill }) {
    Object.assign(answers, review.answers || {});
    if (review.stop_doing && !answers.q8) answers.q8 = review.stop_doing;
    loaded = true;
    statusEl = h('span.save-status', { role: 'status', 'aria-live': 'polite' }, review.id ? 'Saved' : '');
    countEl = h('span.small.muted');
    const facts = prefill.ok ? prefill.p : null;
    shown = questionsFor(answers);
    const out = h('div.stack-lg',
      !prefill.ok ? h('div.callout', icon('info'), h('p', 'The facts beside each question did not load, but you can still write the review. Reload the page to try again.')) : null,
      h('ol.review-questions', shown.map((q, i) => questionCard(q, i, facts))),
      card({
        tone: 'quiet',
        body: h('div.row-between',
          h('div.stack-xs', countEl, statusEl),
          h('div.row', button('Save review', async () => {
            await save();
            toast('Review saved. That is it for this week; close the laptop if you can.', { tone: 'success' });
          }, { variant: 'primary', icon: 'check' }))),
      }));
    updateCount();
    return out;
  }

  function updateCount() {
    if (!countEl) return;
    const n = shown.filter((q) => String(answers[q.key] || '').trim()).length;
    countEl.textContent = n === 0 ? 'Nothing written yet. Start anywhere.' : `${n} of ${shown.length} answered`;
  }

  function questionCard(q, i, facts) {
    const ta = textarea({ rows: 4, value: answers[q.key] || '', 'aria-label': q.text, placeholder: 'Your answer' });
    ta.addEventListener('input', () => {
      answers[q.key] = ta.value;
      dirty = true;
      setStatus('Unsaved changes');
      updateCount();
      saveSoon();
    });
    return h('li.review-q',
      h('div.review-q-grid',
        h('div.stack-sm',
          h('h2.review-q-title', h('span.review-q-num', i + 1), q.text),
          h('p.small.muted', q.hint),
          ta),
        h('div.review-facts', { 'aria-label': `From your data for question ${i + 1}` },
          h('p.eyebrow', 'From your data'),
          facts ? factsFor(q.key, facts) : h('p.small.muted', 'Not available right now.'))));
  }

  function setStatus(text) {
    if (!statusEl) return;
    statusEl.textContent = text;
    statusEl.classList.toggle('is-saved', text.startsWith('Saved'));
  }

  async function save({ quiet = false } = {}) {
    if (!loaded || saving) {
      if (saving) saveSoon();
      return;
    }
    saving = true;
    dirty = false;
    setStatus('Saving...');
    try {
      const body = {
        answers: Object.fromEntries(QUESTIONS.map((q) => [q.key, String(answers[q.key] || '')])),
        stop_doing: String(answers.q8 || ''),
      };
      await api.put(`reviews/${week}`, body);
      setStatus(`Saved ${D.now().slice(11, 16)}`);
      store.emit('reviews');
      history.reload({ quiet: true });
    } catch (err) {
      dirty = true;
      setStatus('Not saved yet');
      if (!quiet) throw err;
      toast('The review did not save. It stays on this page; try Save review.', { tone: 'warn' });
    } finally {
      saving = false;
    }
  }

  // ------------------------------------------------------------ facts
  function none(text) { return h('p.small.muted', text); }
  function list(items) { return h('ul.review-fact-list', items.map((x) => h('li', x))); }

  function factsFor(key, f) {
    switch (key) {
      case 'q1': {
        const rows = (f.at_risk_courses && f.at_risk_courses.courses) || [];
        const audit = (f.at_risk_courses && f.at_risk_courses.needs_audit) || [];
        return h('div.stack-sm',
          rows.length ? list(rows.map((c) => h('div.stack-xs',
            h('div.row', h('a.strong', { href: `#/courses/${c.course_id}` }, c.code), riskChip(c.level)),
            h('span.small.muted', (c.reasons || []).join(' · '))))) : none(isStudent() ? 'No course is critical or high.' : 'Look for what is stuck, and what needs a next step.'),
          audit.length ? h('p.small.muted', `Still to audit: ${audit.join(', ')}. `, routeVisible('triage', store.get('settings')) ? h('a', { href: '#/triage' }, 'Open triage') : null) : null);
      }
      case 'q2': {
        const dn = (f.unresolved && f.unresolved.dn) || [];
        const missed = (f.unresolved && f.unresolved.missed) || [];
        if (!dn.length && !missed.length) return none(isStudent() ? 'No open attendance warnings or missed work on record.' : 'No missed work on record.');
        return h('div.stack-sm',
          dn.length ? list(dn.map((d) => h('span', h('a.strong', { href: `#/courses/${d.course_id}` }, d.code), ` · ${plural(d.dn_warnings, 'attendance warning')}`))) : null,
          missed.length ? list(missed.map((m) => h('span', h('a.strong', { href: `#/courses/${m.course_id}` }, m.code), ` · ${m.title}, ${D.formatDate(m.due, 'dm')} `,
            chip(m.recoverable === 'pending' ? 'Asked, waiting' : m.recoverable === 'yes' ? 'Needs a plan' : 'Ask about recovery', { tone: 'warn' })))) : null);
      }
      case 'q3': {
        const rows = f.next_week_deadlines || [];
        return rows.length ? list(rows.map((d) => h('div.stack-xs',
          h('span.strong', d.title),
          h('div.row-tight', d.course_code ? chip(d.course_code) : null, dueChip(d.due), d.weight != null ? chip(`${d.weight}%`) : null))))
          : none(isStudent() ? 'No dated academic deadlines next week. Add them on a course page if you know of any.' : 'No dated deadlines next week.');
      }
      case 'q4': {
        const rows = f.research_due || [];
        return rows.length ? list(rows.map((t) => h('div.stack-xs', h('span.strong', t.title), t.due ? dueChip(t.due) : null))) : none('No research deliverables due next week.');
      }
      case 'q5': {
        const rows = f.president_decisions || [];
        return rows.length ? h('div.stack-sm',
          list(rows.map((d) => h('div.stack-xs', h('span.strong', d.title), h('div.row-tight', d.portfolio ? chip(d.portfolio) : null, d.due ? dueChip(d.due) : null)))),
          h('a.small', { href: '#/club' }, 'Open the club board')) : none('No decision is waiting on you personally.');
      }
      case 'q6': {
        const tasks = (f.delegable && f.delegable.tasks) || [];
        const decisions = (f.delegable && f.delegable.decisions) || [];
        if (!tasks.length && !decisions.length) return none(clubAsked() ? 'Nothing obvious to hand over. Check the board if something feels heavy.' : 'Nothing obvious to hand over.');
        return h('div.stack-sm',
          h('p.small.muted', 'These look like someone else could take them:'),
          list([...decisions.map((d) => h('span', h('span.strong', d.title), ' ', chip('Decision'))), ...tasks.map((t) => h('span', h('span.strong', t.title), ' ', t.category ? categoryChip(t.category) : null))]),
          clubAsked() ? h('a.small', { href: '#/club' }, 'Delegate from the club board') : null);
      }
      case 'q7': {
        const s = f.sleep_proxy || {};
        return s.late_sessions
          ? h('p.small', `${plural(s.late_sessions, 'focus session')} started after ${s.sleep_time} (${D.durationLabel(s.minutes)}). Late nights cost the next day; it is worth noticing.`)
          : none(`No focus sessions logged after ${s.sleep_time || 'bedtime'} this week.`);
      }
      case 'q8': {
        const st = f.stats || {};
        const fc = st.focus || {};
        const t = st.tasks || {};
        return h('div.stack-xs',
          h('p.small', `${D.durationLabel(fc.total_min || 0)} of focus in ${plural(fc.sessions || 0, 'session')}.`),
          h('p.small.muted', `${t.done || 0} tasks done, ${t.rescheduled || 0} moved, ${t.missed || 0} past due.`),
          h('p.small.muted', 'Pick something that costs more than it gives. Stopping is a decision, not a failure.'));
      }
      default: return none('');
    }
  }

  // ------------------------------------------------------------ stats
  function statsBody(s) {
    const fc = s.focus || {};
    const t = s.tasks || {};
    const a = s.attendance || {};
    // A target of 0 to 0 with nothing counted is a section the user does not use: leave it out.
    const targets = Object.entries(s.targets || {}).filter(([, v]) => !(v && v.count === 0 && Array.isArray(v.target) && v.target.every((n) => n === 0)));
    const cats = Object.entries(fc.by_category || {}).sort((x, y) => y[1] - x[1]);
    const note = targets.map(([, v]) => STATE[v.state] && STATE[v.state].line).find(Boolean);
    return h('div.stack',
      h('div.row-loose',
        h('div.stat', h('span.stat-value', D.durationLabel(fc.total_min || 0)), h('span.stat-label', 'focused')),
        h('div.stat', h('span.stat-value', fc.sessions || 0), h('span.stat-label', fc.sessions === 1 ? 'session' : 'sessions')),
        h('div.stat', h('span.stat-value', t.done || 0), h('span.stat-label', 'tasks done'))),
      targets.length ? h('ul.list.review-targets', targets.map(([k, v]) => {
        const st = STATE[v.state] || STATE.below;
        const hi = v.target[1] || v.target[0] || 1;
        return h('li.review-target',
          h('div.row-between',
            h('span.small.strong', targetLabel(k, store.get('settings'))),
            chip(st.label, { tone: st.tone })),
          progressBar(v.count, Math.max(hi, v.count, 1), { label: targetLabel(k, store.get('settings')) }),
          h('span.xs.muted.num', `${v.count} so far · aim for ${v.target[0] === v.target[1] ? v.target[0] : `${v.target[0]} to ${v.target[1]}`}`));
      })) : null,
      note ? h('p.small.muted', note) : null,
      s.planning ? h('div.stack-xs',
        h('div.row-between', h('span.small.strong', 'Planning'), h('span.small.num', `${s.planning.minutes} of ${s.planning.target} min`)),
        progressBar(s.planning.minutes, Math.max(s.planning.target, 1), { label: 'Planning minutes' })) : null,
      cats.length ? h('div.stack-xs', h('span.small.muted', 'Where the time went'),
        h('div.row', cats.map(([c, m]) => h('span.row-tight', categoryChip(c), h('span.small.num', D.durationLabel(m)))))) : null,
      h('p.small.muted', `Tasks: ${t.done || 0} done, ${t.rescheduled || 0} moved, ${t.missed || 0} past due.`,
        isStudent() || a.present || a.late || a.absent || a.excused ? ` Classes: ${a.present || 0} present, ${a.late || 0} late, ${a.absent || 0} absent${a.excused ? `, ${a.excused} excused` : ''}.` : null));
  }

  // ------------------------------------------------------------ history
  function historyBody(rows) {
    const usable = rows.filter((r) => r.id != null);
    if (!usable.length) {
      return emptyState({ icon: 'review', compact: true, title: 'No reviews yet', message: 'Your first one will show up here. It does not need to be long.' });
    }
    return h('ul.list', usable.slice(0, 12).map((r) => {
      const n = Object.values(r.answers || {}).filter((v) => String(v || '').trim()).length;
      const current = r.week_start === week;
      return h('li.list-item',
        h('div.list-item-main',
          h('a.list-item-title', { href: `#/review?week=${r.week_start}`, 'aria-current': current ? 'true' : null }, `Week of ${D.formatDate(r.week_start, 'dm')}`),
          h('div.list-item-meta', chip(`${n} of ${questionsFor(r.answers || {}).length} answered`), r.stop_doing ? h('span.truncate', `Stop: ${r.stop_doing}`) : null)),
        current ? chip('Open', { tone: 'accent' }) : null);
    }));
  }
}
