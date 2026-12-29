// Study: flashcard decks by course, a keyboard-first review session, exam countdowns,
// study guides found in the course folders, and "quiz me" prompts to paste into your AI assistant.
// Data: GET /api/flashcards/decks, /flashcards/due, POST /flashcards/<id>/review {grade 0-3},
// POST /flashcards/import {deck, text}, GET /api/assessments (exam types), GET /api/resources/scan.
// Review keys: Space flips, 1 Again, 2 Hard, 3 Good, 4 Easy. Only .html files count as study guides.

import { courseName, ownTitle } from '../rolekit.js';
import { api, asList } from '../api.js';
import { store, currentDay, withoutArchived } from '../store.js';
import {
  h, mount, button, iconButton, linkButton, chip, card, pageHeader, emptyState, asyncSection, toast, formDialog,
  confirmDialog, modal, selectEl, input, field, textarea, details, progressBar, courseChip, icon, kbd, plural,
  copyText, copyBlock, isTypingTarget,
} from '../ui.js';
import * as D from '../dates.js';
import { quizPrompt } from '../drafts.js';
import { examCountdowns, inProgressLabel } from '../examkit.js';

const GRADES = [
  { value: 0, label: 'Again', key: '1', line: 'You will see it again in this session.' },
  { value: 1, label: 'Hard', key: '2', line: 'It will come back soon.' },
  { value: 2, label: 'Good', key: '3', line: 'On track.' },
  { value: 3, label: 'Easy', key: '4', line: 'It can wait a while.' },
];
const EXAM_TYPES = 'exam,midterm,final';
const NEW_DECK = '__new__';

export async function render(root, ctx) {
  const ui = { session: null };
  const wantDeck = ctx.query.get('deck');

  const decks = asyncSection(() => api.get('flashcards/decks').then(asList), (rows) => decksBody(rows), { loadingLabel: 'Loading decks', lines: 3 });
  const exams = asyncSection(
    () => api.list('assessments', { status: 'upcoming', type: EXAM_TYPES, order: 'due' }),
    (rows) => examsBody(examCountdowns(withoutArchived(rows, store.courses({ includeArchived: true })), D.now(), currentDay())), { loadingLabel: 'Loading exams', lines: 2 });
  const guides = asyncSection(loadGuides, (data) => guidesBody(data), { loadingLabel: 'Looking in your course folders', lines: 3 });
  store.on('flashcards', () => decks.reload({ quiet: true }), { signal: ctx.signal });
  store.on('assessments', () => exams.reload({ quiet: true }), { signal: ctx.signal });
  store.on('courses', () => guides.reload({ quiet: true }), { signal: ctx.signal });

  const sessionHost = h('div');
  const home = h('div');
  mount(root, home, sessionHost);
  drawHome();

  document.addEventListener('keydown', onKey, { signal: ctx.signal });
  if (wantDeck) startReview(wantDeck === 'all' ? '' : wantDeck, { quietEmpty: true });

  // ------------------------------------------------------------ home
  function drawHome() {
    sessionHost.hidden = true;
    home.hidden = false;
    mount(home,
      pageHeader({
        title: 'Study',
        subtitle: 'Short, regular review beats long cramming. A few cards a day is a good day.',
        actions: [
          button('Add card', () => addCardDialog(), { size: 'sm', icon: 'plus' }),
          button('Import list', () => importDialog(), { size: 'sm', icon: 'upload' }),
        ],
      }),
      h('div.layout-split',
        h('div.stack-lg',
          card({ title: 'Flashcards', subtitle: 'Decks follow your course codes.', body: decks }),
          card({ title: 'Study guides', subtitle: 'HTML guides found in your course folders.', body: guides })),
        h('div.stack-lg',
          card({ title: 'Exam countdowns', body: exams }),
          card({
            title: 'Quiz me with your AI assistant',
            body: h('div.stack-sm',
              h('p.small.muted', 'Copies a prompt that asks one question at a time and explains each answer. Paste it into your AI assistant.'),
              button('Copy quiz-me prompt for your AI assistant', () => quizDialog({}), { icon: 'copy', className: 'btn-block' })),
          }))));
  }

  // ------------------------------------------------------------ decks
  function decksBody(rows) {
    const due = rows.reduce((n, d) => n + (Number(d.due) || 0), 0);
    if (!rows.length) {
      return emptyState({
        icon: 'layers', title: 'No flashcards yet',
        message: 'Add a card from a slide you keep forgetting, or paste a list as "front | back" lines.',
        action: h('div.row', button('Add a card', () => addCardDialog(), { variant: 'primary', size: 'sm', icon: 'plus' }), button('Import a list', () => importDialog(), { size: 'sm', icon: 'upload' })),
      });
    }
    return h('div.stack',
      due
        ? h('div.callout.callout-accent', icon('layers'),
          h('div.stack-sm',
            h('p', `${plural(due, 'card')} due today across ${plural(rows.filter((d) => d.due > 0).length, 'deck')}.`),
            h('div', button(`Review all due (${due})`, () => startReview(''), { variant: 'primary', size: 'sm', icon: 'play' }))))
        : h('div.callout', icon('check'), h('p', 'Nothing due right now. Come back tomorrow; a short session is plenty.')),
      h('ul.list', rows.map((d) => {
        const course = store.courses().find((c) => c.code === d.deck);
        return h('li.list-item',
          h('div.list-item-main',
            h('span.list-item-title', course ? courseChip(course) : d.deck, course && ownTitle(course) ? h('span.small.muted', ` ${course.title}`) : null),
            h('div.list-item-meta',
              d.due > 0 ? chip(`${d.due} due`, { tone: 'accent' }) : chip('None due'),
              chip(`${d.new} new`), h('span', plural(d.total, 'card')))),
          h('div.list-item-actions',
            d.due > 0 ? button('Review', () => startReview(d.deck), { size: 'sm', variant: 'primary' }) : null,
            iconButton('plus', `Add a card to ${d.deck}`, () => addCardDialog(d.deck), { size: 'sm' })));
      })));
  }

  async function knownDecks() {
    try {
      const rows = asList(await api.get('flashcards/decks', undefined, { quiet: true }));
      return [...new Set([...rows.map((r) => r.deck), ...store.courses().map((c) => c.code)])];
    } catch {
      return store.courses().map((c) => c.code);
    }
  }

  function deckFields(names, current) {
    const options = [...names.map((n) => ({ value: n, label: n })), { value: NEW_DECK, label: 'New deck...' }];
    return [
      { name: 'deck_choice', label: 'Deck', type: 'select', options },
      { name: 'deck_new', label: 'New deck name', type: 'text', placeholder: 'e.g. CS 101 Midterm', show: (v) => v.deck_choice === NEW_DECK },
    ].map((f) => ({ ...f, default: f.name === 'deck_choice' ? (current && names.includes(current) ? current : (names[0] || NEW_DECK)) : undefined }));
  }

  const pickDeck = (v) => {
    const name = v.deck_choice === NEW_DECK ? (v.deck_new || '').trim() : v.deck_choice;
    if (!name) throw new Error('Give the deck a name.');
    return name;
  };

  async function addCardDialog(deck) {
    const names = await knownDecks();
    let again = false;
    let last = deck || '';
    for (let i = 0; i < 50; i += 1) {
      again = false;
      let wantAnother = false; // set by "Add and another"; only counts once the card is really saved
      let entered = false;
      const saved = await formDialog({
        title: 'Add a card',
        description: 'One idea per card. Short answers stick best.',
        fields: [
          ...deckFields(names, last),
          { name: 'front', label: 'Front (the question)', type: 'textarea', rows: 2, required: true, full: true, autofocus: true },
          { name: 'back', label: 'Back (the answer)', type: 'textarea', rows: 3, required: true, full: true },
        ],
        values: { deck_choice: last && names.includes(last) ? last : undefined },
        submitLabel: 'Add card',
        extraActions: (c, form) => [button('Add and another', () => {
          wantAnother = true;
          entered = false;
          form.el.requestSubmit();
          // The form's own checks failed before saving: this was not an "and another" submit.
          if (!entered) wantAnother = false;
        }, { variant: 'ghost' })],
        onSubmit: async (v) => {
          entered = true;
          const another = wantAnother;
          wantAnother = false; // a later plain "Add card" click must close the dialog
          const name = pickDeck(v); // throws on a missing deck name: again stays false
          last = name;
          if (!names.includes(name)) names.push(name);
          const saved = await api.create('flashcards', { deck: name, front: v.front.trim(), back: v.back.trim() });
          again = another;
          return saved;
        },
      });
      if (!saved) return;
      store.emit('flashcards');
      toast('Card added.', { tone: 'success' });
      if (!again) return;
    }
  }

  async function importDialog(deck) {
    const names = await knownDecks();
    const result = await formDialog({
      title: 'Import cards',
      description: 'One card per line, with a vertical bar between the sides: front | back',
      fields: [
        ...deckFields(names, deck),
        { name: 'text', label: 'Cards', type: 'textarea', rows: 9, required: true, full: true, placeholder: 'What is a prime number? | A whole number above 1 with exactly two divisors\nWhat is H2O? | Water' },
      ],
      submitLabel: 'Import',
      size: 'lg',
      onSubmit: (v) => api.post('flashcards/import', { deck: pickDeck(v), text: v.text }),
    });
    if (!result) return;
    store.emit('flashcards');
    const skipped = result.skipped || [];
    toast(`${plural(result.created, 'card')} added to ${result.deck}.${skipped.length ? ` ${plural(skipped.length, 'line')} skipped.` : ''}`, { tone: 'success' });
    if (skipped.length) {
      modal({
        title: 'These lines were skipped',
        description: 'Each card needs a front and a back separated by " | ".',
        body: h('ul.list', skipped.map((l) => h('li.list-item', h('span.small.wrap-anywhere', l)))),
      });
    }
  }

  // ------------------------------------------------------------ review
  async function startReview(deck, { quietEmpty = false } = {}) {
    let cards;
    try {
      cards = asList(await api.get('flashcards/due', { deck: deck || undefined, limit: 60 }));
    } catch (err) {
      if (!quietEmpty) throw err;
      return;
    }
    if (!cards.length) {
      if (!quietEmpty) toast('Nothing due in this deck. That is a good place to be.', { tone: 'info' });
      return;
    }
    ui.session = { deck, queue: cards, flipped: false, reviewed: 0, total: cards.length, counts: [0, 0, 0, 0], busy: false, note: '' };
    drawSession();
  }

  function endSession() {
    ui.session = null;
    drawHome();
    decks.reload({ quiet: true });
  }

  function drawSession() {
    const s = ui.session;
    home.hidden = true;
    sessionHost.hidden = false;
    const header = pageHeader({
      eyebrow: 'Review',
      title: s.deck || 'All due cards',
      subtitle: 'Space flips the card. Then 1 Again, 2 Hard, 3 Good, 4 Easy.',
      actions: [button('Back to Study', () => endSession(), { size: 'sm', variant: 'ghost', icon: 'chevron-left' })],
    });
    if (!s.queue.length) {
      const done = s.reviewed;
      mount(sessionHost, header, card({
        tone: 'calm',
        body: h('div.stack-lg.flash-done',
          emptyState({
            icon: 'check', title: 'That is today\'s review done',
            message: `${plural(done, 'card')} reviewed. You can stop here; the cards you found hard will come back soon.`,
          }),
          h('div.row.row-loose.flash-tally', GRADES.map((g) => h('div.stat', h('span.stat-value', s.counts[g.value]), h('span.stat-label', g.label)))),
          h('div.row', button('Back to Study', () => endSession(), { variant: 'primary' }))),
      }));
      return;
    }
    const c = s.queue[0];
    const course = store.courses().find((x) => x.code === c.deck);
    const remaining = s.queue.length;
    mount(sessionHost, header, card({
      body: h('div.stack-lg.flash-session',
        h('div.stack-xs',
          h('div.row-between',
            h('span.small.muted.num', `${s.reviewed} done · ${remaining} left`),
            h('div.row-tight', course ? courseChip(course) : chip(c.deck), c.lapses > 0 ? chip(`Missed ${c.lapses}×`, { title: 'Times you pressed Again' }) : null)),
          progressBar(s.reviewed, s.reviewed + remaining, { label: 'Review progress' })),
        h('div', { class: ['flash-card', s.flipped && 'is-flipped'], 'aria-live': 'polite' },
          h('p.eyebrow', 'Question'),
          h('p.flash-text', c.front),
          s.flipped ? h('div.flash-answer', h('p.eyebrow', 'Answer'), h('p.flash-text', c.back)) : null),
        s.note ? h('p.small.muted.flash-note', { role: 'status' }, s.note) : null,
        s.flipped
          ? h('div.flash-grades', { role: 'group', 'aria-label': 'How well did you know it?' }, GRADES.map((g) => button([g.label, kbd(g.key)], () => grade(g.value), {
            variant: g.value === 2 ? 'primary' : 'secondary', disabled: s.busy,
            attrs: { 'aria-keyshortcuts': g.key, title: `${g.label} (${g.key})` },
          })))
          : h('div.row', button('Show answer', () => flip(), { variant: 'primary', attrs: { 'aria-keyshortcuts': 'Space' } }), h('span.small.subtle', 'or press Space')),
        h('div.row-between',
          h('div.row-tight',
            iconButton('edit', 'Edit this card', () => editCard(c), { size: 'sm' })),
          button('End session', () => endSession(), { size: 'sm', variant: 'ghost' }))),
    }));
  }

  function flip() {
    const s = ui.session;
    if (!s || s.flipped || !s.queue.length) return;
    s.flipped = true;
    drawSession();
  }

  async function grade(value) {
    const s = ui.session;
    if (!s || !s.flipped || s.busy || !s.queue.length) return;
    s.busy = true;
    const c = s.queue[0];
    try {
      const updated = await api.post(`flashcards/${c.id}/review`, { grade: value });
      s.queue.shift();
      s.reviewed += 1;
      s.counts[value] += 1;
      if (value === 0) s.queue.push({ ...c, ...(updated || {}) });
      s.note = value === 0 ? GRADES[0].line : value === 1 ? 'Hard is useful information. It will come back soon.'
        : `${GRADES[value].line}${updated && updated.interval_days ? ` Next in ${updated.interval_days} ${updated.interval_days === 1 ? 'day' : 'days'}.` : ''}`;
      s.flipped = false;
      store.emit('flashcards');
    } catch (err) {
      toast(err.message || 'That grade did not save. Try again.', { tone: 'error' });
    } finally {
      s.busy = false;
      if (ui.session === s) drawSession();
    }
  }

  async function editCard(c) {
    const saved = await formDialog({
      title: 'Edit card',
      fields: [
        { name: 'front', label: 'Front', type: 'textarea', rows: 3, required: true, full: true, autofocus: true },
        { name: 'back', label: 'Back', type: 'textarea', rows: 4, required: true, full: true },
      ],
      values: c,
      extraActions: (ctrl) => [button('Delete card', async () => {
        ctrl.close(null);
        const ok = await confirmDialog({ title: 'Delete this card?', message: 'It will be removed from the deck for good.', confirmLabel: 'Delete', danger: true });
        if (!ok) return;
        await api.remove('flashcards', c.id);
        const s = ui.session;
        if (s) { s.queue = s.queue.filter((x) => x.id !== c.id); s.flipped = false; drawSession(); }
        store.emit('flashcards');
        toast('Card deleted.');
      }, { variant: 'ghost', icon: 'trash' })],
      onSubmit: (v) => api.update('flashcards', c.id, { front: v.front.trim(), back: v.back.trim() }),
    });
    if (saved && ui.session) {
      Object.assign(c, { front: saved.front, back: saved.back });
      drawSession();
      toast('Saved.', { tone: 'success' });
    }
  }

  function onKey(e) {
    const s = ui.session;
    if (!s || e.ctrlKey || e.metaKey || e.altKey || e.defaultPrevented) return;
    if (document.querySelector('dialog[open]') || isTypingTarget(e.target)) return;
    if (e.key === ' ' || e.key === 'Spacebar') {
      if (e.target && e.target.tagName === 'BUTTON') return;
      e.preventDefault();
      if (!s.flipped) flip();
    } else if (s.flipped && ['1', '2', '3', '4'].includes(e.key)) {
      e.preventDefault();
      grade(Number(e.key) - 1);
    }
  }

  // ------------------------------------------------------------ exams
  function examsBody(rows) {
    if (!rows.length) {
      return emptyState({
        icon: 'clipboard', compact: true, title: 'No exams on the list',
        message: 'Add midterms and finals on a course page, or import a calendar file (.ics) in Settings.',
        action: linkButton('Open courses', '#/courses', { size: 'sm', variant: 'secondary' }),
      });
    }
    return h('ul.list', rows.map((a) => {
      const course = store.courseById(a.course_id);
      const days = a.days;
      const label = a.inProgress ? 'Now' : days === null ? '?' : days <= 0 ? 'Today' : days === 1 ? 'Tomorrow' : `${days} days`;
      return h('li.list-item',
        h('div', { class: ['exam-count', days !== null && days <= 3 && 'is-near'] }, h('span', { class: !a.inProgress && days > 1 ? 'exam-count-value' : 'exam-count-word' }, !a.inProgress && days > 1 ? days : label), !a.inProgress && days > 1 ? h('span.exam-count-unit', 'days') : null),
        h('div.list-item-main',
          h('span.list-item-title', a.title),
          h('div.list-item-meta', course ? courseChip(course) : null, h('span', a.postponed ? 'Postponed, date to come' : D.formatDateTime(a.due)), a.inProgress ? chip(inProgressLabel(a), { tone: 'accent', icon: 'clock' }) : null, a.weight != null ? chip(`${a.weight}%`) : null),
          h('div.row', { style: { marginTop: 'var(--s-4)' } },
            button('Quiz me', () => quizDialog({ courseId: a.course_id, topic: a.title }), { size: 'sm', variant: 'ghost', icon: 'copy' }),
            course ? linkButton('Course', `#/courses/${course.id}`, { size: 'sm', variant: 'ghost' }) : null)));
    }));
  }

  // ------------------------------------------------------------ guides
  async function loadGuides() {
    const list = store.courses().filter((c) => c.folder_path);
    const results = await Promise.allSettled(list.map((c) => api.get('resources/scan', { course_id: c.id }, { quiet: true }).then(asList)));
    return list.map((course, i) => ({
      course,
      files: results[i].status === 'fulfilled' ? results[i].value.filter((f) => f.ext === 'html') : [],
      failed: results[i].status === 'rejected',
    }));
  }

  function guidesBody(groups) {
    if (!groups.length) {
      return emptyState({
        icon: 'book', title: 'No course folders linked',
        message: 'Link a course\'s folder on its page and its HTML study guides appear here.',
        action: linkButton('Open courses', '#/courses', { size: 'sm', variant: 'secondary' }),
      });
    }
    const withGuides = groups.filter((g) => g.files.length);
    if (!withGuides.length) {
      return emptyState({
        icon: 'inbox', compact: true, title: 'No HTML study guides yet',
        message: 'Put .html guides in a course folder (for example in a Midterm 1 subfolder) and they show up here.',
      });
    }
    const q = input({ type: 'search', placeholder: 'Search guides', 'aria-label': 'Search study guides', class: 'input-sm' });
    const host = h('div.stack');
    const draw = () => {
      const needle = q.value.trim().toLowerCase();
      const shown = withGuides.map((g) => ({ ...g, files: g.files.filter((f) => !needle || f.rel.toLowerCase().includes(needle) || g.course.code.toLowerCase().includes(needle)) })).filter((g) => g.files.length);
      mount(host, shown.length ? shown.map((g) => details({
        open: !!needle || withGuides.length === 1,
        summary: `${g.course.code} (${g.files.length})`,
        body: h('ul.list', g.files.map((f) => h('li.list-item',
          h('div.list-item-main',
            h('span.list-item-title.wrap-anywhere', f.name.replace(/\.html?$/i, '')),
            h('div.list-item-meta', f.rel.includes('/') ? h('span.truncate', f.rel.slice(0, f.rel.lastIndexOf('/'))) : null, h('span', D.formatDate(f.modified, 'dm')))),
          h('div.list-item-actions',
            button('Open', async () => { await api.post('open', { path: f.path }); toast('Opening in your browser.', { tone: 'success' }); }, { size: 'sm', variant: 'secondary' }),
            iconButton('copy', `Copy a quiz-me prompt for ${f.name}`, () => copyText(quizPrompt({ course: g.course, guide: f.name.replace(/\.html?$/i, '') }),
              { success: 'Quiz prompt copied. Paste it into your AI assistant along with the guide text.' }), { size: 'sm' }))))),
      })) : h('p.small.muted', 'No guide matches that.'));
    };
    q.addEventListener('input', draw);
    draw();
    return h('div.stack-sm', q, host);
  }

  // ------------------------------------------------------------ quiz prompt
  function quizDialog({ courseId = '', topic = '' } = {}) {
    const courses = store.courses();
    const sel = selectEl(courses.map((c) => ({ value: c.id, label: courseName(c) })), courseId || (courses[0] && courses[0].id) || '', { 'aria-label': 'Course' });
    const topicIn = input({ value: topic, placeholder: 'A chapter, topic or exam name (optional)', 'aria-label': 'Topic' });
    const countIn = input({ type: 'number', min: 3, max: 30, value: 10, 'aria-label': 'Number of questions', class: 'input-sm' });
    const out = h('div');
    const redraw = () => {
      const course = courses.find((c) => String(c.id) === String(sel.value)) || null;
      mount(out, copyBlock(quizPrompt({ course, topic: topicIn.value, count: Math.max(3, Math.min(30, Number(countIn.value) || 10)) }),
        { label: 'Copy prompt', rows: 8, success: 'Prompt copied. Paste it into your AI assistant.' }));
    };
    [sel, topicIn, countIn].forEach((el) => { el.addEventListener('input', redraw); el.addEventListener('change', redraw); });
    redraw();
    modal({
      title: 'Quiz-me prompt for your AI assistant',
      description: 'Your AI assistant asks one question at a time and explains each answer.',
      size: 'lg',
      body: h('div.stack',
        h('div.form-grid', field('Course', sel), field('Questions', countIn), field('Topic', topicIn, { full: true })),
        out),
    });
  }
}
