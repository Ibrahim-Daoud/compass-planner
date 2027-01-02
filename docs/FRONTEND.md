# Compass frontend guide

Vanilla ES modules, no build step, no packages, no CDN, system fonts. Everything lives in `web/`.
Read this, then `web/js/views/tasks.js` (the shortest complete view) before building a new view.
API shapes: `docs/API-NOTES.md`.

## Files

| File | What it is |
|---|---|
| `index.html` | Shell markup (`#app`, `#topbar`, `#sidebar`, `#view`, `#toasts`) |
| `js/theme.js` | Theme pre-paint script (plain `<script>`, not a module; the CSP allows no inline script) |
| `css/app.css` | Design tokens + every component class. No inline `<style>` in views. The CSP blocks `style="..."` attributes: pass `style` to `h()` / `svg()`, which set it from script. `h()` and `svg()` drop any `href` that is not http(s) or relative |
| `js/app.js` | Boot (`GET /api/bootstrap` into the store), hash router, shell, shortcuts, theme. Exports `ROUTES`, `navigate`, `parseHash`, `getTheme`, `setTheme` |
| `js/api.js` | fetch wrapper |
| `js/ui.js` | DOM helpers, dialogs, toasts, form builder, chips, constants |
| `js/dates.js` | Pure date helpers (wall-time strings) |
| `js/store.js` | Cached state + pub/sub |
| `js/taskkit.js` | Shared task UI and actions (dialogs, complete, reschedule, chips) |
| `js/reminders.js` | Reminder polling + Notification API |
| `js/scoring.js`, `js/overlap.js` | Pure helpers (client score mirror, calendar overlap layout) |
| `js/views/*.js` | One module per route |

Stubs to replace: `courses.js`, `focus.js`, `study.js`, `club.js`, `review.js`, `career.js`. Each stub's
header comment repeats its SPEC section 8 brief.

## View contract and routing

```js
export async function render(root, ctx) {
  // build into `root` (a fresh <div> per navigation; never touch #view directly)
  return () => { /* optional cleanup: timers, document listeners */ };
}
// ctx = { params: { id, segments }, query: URLSearchParams, path, route, signal }
```

- Routes are `#/<name>[/<id>...][?query]`, e.g. `#/courses/3`, `#/focus?task=12&minutes=25`.
  `params.id` is the first segment after the name (`'3'`, a string). New routes go in `ROUTES` in `app.js`
  (name, label, icon, group, `g` shortcut letter); the module must be `js/views/<name>.js`.
- `ctx.signal` aborts when the user leaves. Pass it to store listeners (`store.on(topic, fn, { signal: ctx.signal })`)
  and they clean themselves up. Check `ctx.signal.aborted` after awaits before mounting.
- The router shows a skeleton until the module loads, and a calm error with retry if `render` throws.
  Still handle your own loading and errors per section so one failing request never blanks the page
  (`asyncSection` does this for you).
- Navigate with `location.hash = '#/tasks'` or `navigate('#/tasks')` from `app.js`.

Links other views already make, which the new views must honour:
- `#/focus?task=<id>&minutes=<n>` (Today, Triage, Tasks, Calendar blocks). Both params optional.
- `#/courses/<id>` (Today risk card, upcoming list, reminders). Onboarding links to `#/courses`, `#/club`.
- `#/settings?section=data` scrolls Settings to a section; `#/triage?step=3` opens a Triage step.

## Store (`js/store.js`)

`import { store, currentDay } from '../store.js'`

| Call | Does |
|---|---|
| `store.get(key)` / `store.set(key, value)` / `store.update({...})` | State; `set` emits `key` as a topic |
| `store.on(topic, fn, { signal })` -> `off()` | Listen; `'*'` hears everything. `fn(detail, topic)` |
| `store.emit(topic, detail?)` | Tell open views something changed |
| `store.setting(key, fallback)` | Read `settings[key]` |
| `store.courses({ includeArchived })`, `store.courseById(id)`, `store.personById(id)` | Lookups (id may be string or number) |
| `currentDay(now?, settings?)` | The logical day (rolls over at `sleep_time` when it is after midnight), matching the server. Every view uses this for "today", never `dates.todayStr()` (a test enforces it) |

Keys set at boot: `settings`, `courses`, `people`, `today` (date), `todayPayload`, `now`, `onboarding`.
**Pattern:** after any write, `store.emit('<collection>')`. Views subscribe to the topics they show and
reload quietly. Topics in use: `tasks events assessments courses settings dayplan attendance focus onboarding theme`;
add `decisions people flashcards reviews opportunities resources` the same way.

## API (`js/api.js`)

`import { api, asList, refreshCourses, refreshSettings, saveSettings, ApiError, qs } from '../api.js'`

| Call | Request |
|---|---|
| `api.get(path, params?, { quiet, signal })` | `GET /api/<path>?<params>` |
| `api.post(path, body)`, `api.put`, `api.patch`, `api.del(path)` | JSON body, sends `X-Compass: 1` |
| `api.list(coll, filters)` -> array | `GET /api/<coll>?...` |
| `api.one(coll, id)`, `api.create(coll, data)`, `api.update(coll, id, data)`, `api.remove(coll, id)` | Generic CRUD |
| `refreshCourses()` / `refreshSettings()` / `saveSettings(partial)` | Refetch or PATCH and update the store |

Errors throw `ApiError` (`message` is the server's `error` text, plus `status`, `data`). A network failure shows
one toast ("server is not reachable") and throws with `err.handled = true`. Buttons made with `button()`
already turn thrown errors into toasts.

Server rules that bite: unknown fields are a 400; **text columns (notes, location, standing_note, category on
events, ...) must be `''`, never `null`**; booleans go as `0/1` or `true/false`; datetimes are `YYYY-MM-DDTHH:MM`.

## UI helpers (`js/ui.js`)

Element building (never use `innerHTML` with data):
- `h(tag, attrs?, ...children)`: tag may carry classes/id (`'div.card.stack'`, `'h2#title'`). attrs: `class`
  (string/array/object), `style` (object, `--vars` ok), `dataset`, `onClick` etc., `ref(el)`, `text`, booleans.
  Children: strings, numbers, nodes, arrays, `null`/`false` skipped.
- `svg(tag, attrs, ...children)`, `mount(root, ...children)` (replace), `clear(el)`, `frag(...)`, `uid(prefix)`,
  `escapeHtml(s)`, `debounce(fn, ms)` (has `.cancel()`), `plural(n, 'task')`, `srOnly(text)`, `isTypingTarget(el)`.
- `local.get(key, fallback)`, `local.set(key, value)`, `local.remove(key)`: localStorage under `compass.`, try/catch,
  JSON. Only for per-browser conveniences (filters, wizard step).
- `icon(name, { size = 16, label })`. Names: `ICON_NAMES` (compass today calendar tasks book clipboard timer layers users
  review briefcase settings plus chevron-left/right/down x check flag clock trash edit copy menu play bell keyboard
  arrow-right external info alert more coffee mail download upload search repeat swap pin shield leaf inbox sun moon monitor dot).

Buttons and controls:
- `button(label, onClick, { variant, size, icon, iconRight, title, disabled, className, attrs })`.
  variant: `primary` (one per area), `secondary` (default), `ghost`, `quiet` (accent text), `danger`. size `sm`.
  An async `onClick` shows a busy state and toasts errors.
- `iconButton(icon, accessibleLabel, onClick, opts)`, `linkButton(label, href, opts)`, `kbd('n')`.
- `segmented({ options, value, onChange, label, size })` (aria-pressed buttons; `.setValue(v)`),
  `switchEl(label, checked, onChange(checked, box), { hint })`, `checkbox(label, checked)` (`.control` is the input),
  `daysPicker(values, onChange)` (0 = Sun; `.getValue()`), `input(attrs)`, `textarea(attrs)`,
  `selectEl(options, value, attrs)`, `field(label, control, { hint, full })`, `normOptions(opts)`.

Forms and dialogs:
- `buildForm(fields, values)` -> `{ el, read(), validate(), setError(msg), controls }`. Field:
  `{ name, label, type, options, required, hint, placeholder, min, max, step, rows, autofocus, full, default,
  show(values), parse(raw), validate(value, values), attrs }`. Types: `text textarea email url number date time
  datetime select checkbox switch days range hidden custom heading`. `read()` gives numbers as `Number|null`,
  checkboxes as booleans, text as strings (`''` when empty), empty dates as `null`, `days` as `number[]`.
- `formDialog({ title, description, fields, values, submitLabel, onSubmit(values), extraActions(ctrl, form), size })`
  -> Promise of `onSubmit`'s result, or `null` if cancelled. Throw inside `onSubmit` to keep it open with the message.
- `modal({ title, description, body, footer, size: 'sm'|'md'|'lg', dismissible })` -> `{ el, close(v), result }`
  (native `<dialog>`, Esc/backdrop close, focus returns to opener). `body`/`footer` may be functions of `ctrl`.
- `confirmDialog({ title, message, confirmLabel, danger })` -> Promise<boolean>.
- `toast(message, { tone: 'info'|'success'|'warn'|'error', title, action: { label, onClick }, timeout, focusAction })`. `focusAction: true` moves the focus to the action button (for one asked for from the keyboard).

Layout pieces:
- `pageHeader({ eyebrow, title, subtitle, actions })` (every view starts with one).
- `card({ title, subtitle, actions, body, footer, tone: 'accent'|'calm'|'quiet', id, label })`.
- `emptyState({ icon, title, message, action, compact })`, `loading(label, { lines })`, `errorState(err, retry)`,
  `asyncSection(load, render(data, reload), { loadingLabel, lines })` -> node with `.reload()`.
- `details({ summary, body, open })`, `progressBar(value, max, { label, tone: 'success' })`, `divider()`.
- `copyText(text, { success })`, `copyBlock(text, { label, rows })` (readonly textarea + Copy) for email drafts and
  "Copy prompt for Claude" buttons. Compass never sends anything itself.

Colors and chips:
- `chip(text, { tone: 'neutral'|'accent'|'success'|'warn'|'danger'|'info', color, icon, dot, title })`.
- `categoryChip(cat)`, `categoryColor(cat)` -> `var(--cat-<cat>)`, `categoryLabel(cat)`.
- `riskChip(level, { reasons })` (reasons become the tooltip), `riskColor(level)`, `riskLabel(level)`
  (`unknown` reads "Needs audit").
- `courseChip(course)` (code with the course's own color dot), `dueChip(due, now)` (relative label, overdue is warm amber,
  not red), `dot(color)`.
- Constants: `CATEGORIES RISK_LEVELS STANDINGS TASK_KINDS CONSEQUENCES ASSESSMENT_TYPES EVENT_KINDS`
  (`{value, label}` lists), `labelFor(list, value)`.

For a custom element tinted by category, set `style: { '--chip': categoryColor(cat) }` with class `chip-tinted`,
or use `--c` with the calendar/schedule classes. Course colors (`course.color`) are only for small dots.

## Task kit (`js/taskkit.js`)

`openTaskDialog(task|null, { defaults, title })`, `quickAdd(defaults)`, `completeTask(task)` (uses `/complete`, handles
recurrence), `reopenTask`, `rescheduleTask(task, { toDate, quiet, missed })` (realistic engine reschedule; toast
"Rescheduled to Tue. That's the system working."; after 3 moves offers split / drop / ask for help), `rethinkDialog`,
`splitTask`, `dropTask`, `deleteTask`, `delegateTask`, `saveDayPlan(date, partial)`, `taskMeta(task, opts)` (chip row),
`reasonsList(reasons)`, `scorePill(score)`, `checkButton(task)` (round done toggle), `focusHref(task, minutes)`,
`courseOptions()`, `TASK_STATUSES`, `isOpen`, `isOverdue`, `helpMessage(task)`.

## Dates (`js/dates.js`)

All values are local wall-time strings: `'YYYY-MM-DD'` and `'YYYY-MM-DDTHH:MM'`. 0 = Sunday. Pure and unit-tested.

`now()`, `todayStr()`, `isDateStr`, `isDateTimeStr`, `hasTime`, `normalize`, `wallMs`, `fromWallMs`, `toDate`,
`toDateStr(Date)`, `toDateTimeStr(Date)`, `datePart`, `timePart`, `joinDateTime(date, time)`, `addDays(s, n)`
(keeps format), `addMinutes`, `diffMinutes(a, b)`, `diffDays(a, b)`, `dayOfWeek`, `weekStart` (Sunday), `weekDays`,
`isSameDay`, `compareISO` (nulls last), `timeToMin('08:30')`, `minToTime(510, wrap)`, `minuteOfDay`,
`logicalToday(now, sleep, wake)`, `formatDate(s, 'short'|'long'|'full'|'dm'|'dmy'|'weekday'|'iso')`, `formatTime`,
`formatDateTime`, `formatRange(start, end)`, `durationLabel(min)`, `relative(target, now)` ("in 20 h",
"tomorrow 09:00", "Tue 09:00", "overdue 2 d"), `dueState` (`overdue|soon|near|week|later|none`), `greeting`,
`formatLead`, `formatLeadList`, `parseLeadList('3d 1d 2h')`, `floorTo`, `overlaps`. Constants `DOW_SHORT`, `DOW_LONG`,
`MONTH_SHORT`, `MONTH_LONG`.

## CSS conventions (`css/app.css`)

Tokens (use these, never raw hex): `--bg --surface --surface-2 --surface-3 --border --border-strong --text --text-2
--text-3 --accent --accent-hover --accent-text --accent-soft --accent-soft-2 --on-accent --success --warn --danger --info
--cat-<category> --risk-<level>`; spacing `--s-4 --s-8 --s-12 --s-16 --s-24 --s-32 --s-48` (8px grid); radii
`--r-sm --r-md --r-lg --r-xl --r-pill`; type `--fs-xs ... --fs-2xl`; `--shadow-sm|md|lg`. Dark mode redefines the
same tokens (OS preference, or `data-theme` on `<html>`), so token-only CSS is dark-ready. All text pairs pass 4.5:1.

Primitives:
- Stacks: `.stack` (16px gap), `.stack-xs` 4, `.stack-sm` 8, `.stack-lg` 24, `.stack-xl` 32.
- Rows: `.row` (8px, wraps), `.row-tight`, `.row-loose`, `.row-between`, `.row-end`, `.nowrap`, `.grow`, `.spacer`.
- Grids: `.grid` (auto-fill 260px cards), `.grid-2`, `.grid-3` (from 900px), `.layout-split` (main + side from 1080px).
- Text: `.muted`, `.subtle`, `.small`, `.xs`, `.strong`, `.num` (tabular), `.truncate`, `.eyebrow`, `.h2 .h3 .h4`.
- Lists: `ul.list > li.list-item > .list-item-main (.list-item-title, .list-item-meta) + .list-item-actions`.
- Other: `.callout` (`.callout-accent`), `.table-wrap > table.table`, `.stat .stat-value .stat-label`, `.reasons`,
  `.score`, `.check-btn`, `.kbd`, `.progress`, `.form-grid`, `.field`, `.input`, `.input-sm`.
- View-specific blocks are prefixed (`today-`, `slot-`, `tl-`, `cal-`, `agenda-`, `task-`, `triage-`/`step-`,
  `setting-`). Prefix new ones too (`course-card-`, `focus-`, `deck-`, `board-`, `review-`, `career-`), and add them
  at the end of `app.css` under a `/* === VIEWNAME */` banner.

Layout rules: sidebar collapses to a top bar under 800px; nothing may scroll horizontally at 375px (use
`minmax(0, 1fr)` columns and `min-width: 0` on flex children; wide tables go in `.table-wrap`). Keep one primary button
per area. Focus rings come from `:focus-visible` globally; do not remove outlines.

## Accessibility

Real `<button>`s for actions and `<a href>` for navigation; every icon-only button via `iconButton` (it sets
`aria-label`); form controls through `field()`/`buildForm` (labels are wired). Toggle groups use `aria-pressed`.
Toasts are in an `aria-live` region already. Dialogs are native `<dialog>` via `modal()`. Global shortcuts ignore
typing in inputs and open dialogs: `g t/c/k/a/o/s/i/e/w/r/,`, `t` Tell Compass, `n` quick add, `f` focus, `?` help.

## Copy tone

Short, warm, direct. No guilt, no hype, no exclamation marks. A missed day is data. Say what happened and what's next.
- Good: "Rescheduled to Tue. That's the system working." / "Today's three are done. You can stop here." /
  "Logged as absent. It is data, not a verdict." / "Not sure yet is a fine answer."
- Avoid: "You failed to...", "Overdue!!", "Don't forget!", "Great job!!!", "You're behind".
- Empty states suggest one next step. Errors say what didn't load and offer "Try again".
- Optional things are framed as optional ("if you feel like it"); never auto-add work after something is finished.

## Example view

```js
import { api } from '../api.js';
import { store } from '../store.js';
import { h, mount, pageHeader, card, asyncSection, button, emptyState, toast, chip } from '../ui.js';
import * as D from '../dates.js';

export async function render(root, ctx) {
  const list = asyncSection(
    () => api.list('decisions', { status: 'open,delegated,waiting' }),
    (rows) => (rows.length
      ? h('ul.list', rows.map((d) => h('li.list-item',
        h('div.list-item-main',
          h('span.list-item-title', d.title),
          h('div.list-item-meta', d.due ? chip(D.relative(d.due)) : null, d.needs_president ? chip('Needs you', { tone: 'accent' }) : null)),
        h('div.list-item-actions', button('Decided', async () => {
          await api.update('decisions', d.id, { status: 'decided' });
          store.emit('decisions');
          toast('Marked as decided.', { tone: 'success' });
        }, { size: 'sm' })))))
      : emptyState({ icon: 'users', title: 'Nothing waiting on you', message: 'New decisions show up here.' })),
  );
  store.on('decisions', () => list.reload({ quiet: true }), { signal: ctx.signal });
  mount(root,
    pageHeader({ title: 'Club', subtitle: 'Decisions only you can make.' }),
    card({ title: 'Open decisions', body: list }));
}
```

## Tests

`node --test tests/web` runs every `tests/web/*.test.mjs` (via `tests/web/index.js`). Keep new pure logic (no DOM) in
its own module and add tests there. Run `node --check` on every file you touch.

## Modules added after v1 review (16 Oct 2026)

| File | What it holds |
|---|---|
| `js/focuscore.js` | Pure focus-timer maths: remaining time, done/stale/interrupted checks, the `lastSeen` heartbeat, `totalsByCategory`, `lastDays` (the Focus page's "Last 7 days" card: per day and per course), and `taskLabels` (the task picker: tasks of one name carry their due date). |
| `js/drafts.js` | Instructor email drafts, study and quiz-me prompts for Claude, delegation messages. |
| `js/reminderpick.js` | `selectReminders`: shows only the latest missed lead per item after sleep. |
| `js/recurnext.js` | Remembers the next copy of a weekly task, so Undo or reopen can remove it. |
| `js/absences.js` | Absence bar tone (amber from 50% of the limit, red from 75% or with one left). |
| `js/tell.js` | The Tell box (V3 step 2): `openTell({text})`, `tellButton()`. One dialog with the sentence field, an answer area (question buttons, reply or "what now") and the preview card with a checkable row per change, Edit, Cancel and Apply. After Apply it emits store topics and shows an Undo toast for 12 s. `t` opens it from any page (wired in `app.js`, also a sidebar button and a top-bar icon on phones). |
| `js/tellkit.js` | Pure helpers for the Tell box, node-tested in `tests/web/tellkit.test.mjs`: rows and their state, counts and the Apply label, the `/apply` selections, Edit field lists (`editFields`) and the form-to-overlay mapping, topics to emit (`topicsFor`), toast messages, the what-now lines, key rules (`shouldOpenOnKey`, `isSendKey`). |
| `js/icskit.js` | What to say after a calendar import, and which courses the file names that are not added yet (Settings and the setup wizard), node-tested in `tests/web/icskit.test.mjs`. |
| `js/moodlediff.js` | "Check Moodle now" and the diff dialog (V3 step 5): `openMoodleCheck({ runId?, onClose? })`, `checkButton()`. One dialog that starts the check (`POST /api/moodle/sync`), polls the run once a second ("Reading grades (3 of 8)"), then lists the changes in groups (New deadlines, Already in Compass, Changed on Moodle, Submitted or graded, Course totals) as checkable rows in the Tell box's row style, with a Select all / Clear per group and a footer line for what could not be linked, what was left out and the attendance note. Apply sends the ticked keys to `POST /api/moodle/runs/<id>/apply`, then the dialog shows "N changes made." with Undo (`POST /api/assistant/undo/<log_id>`) and Done; closing it with something applied keeps an Undo toast for 12 s. Cancel / closing puts the proposal aside (`assistant/dismiss`). Nothing is applied until Apply. |
| `js/moodlediffkit.js` | Pure helpers for that dialog, node-tested in `tests/web/moodlediffkit.test.mjs`: `runState` (running / error / empty / ready / closed), `rowsFromRun`, `groupRows`, `groupState` / `setGroup` / `groupToggleLabel`, `applyLabel`, `selectedKeys`, `topicsFor`, `summaryLine`, `checkedLine`, `mappingLine`, `historyLine`, `goneLines`, `errorText`, `partialErrors`, `pollDone`, `undoMessage`, and `ATTENDANCE_NOTE`. Row ticking reuses `tellkit.js` (`setChecked`, `rowState`, `selectedRows`). |
| `js/todaykit.js` | Today helpers, such as the bulk-reschedule summary. |
| `js/setupcourses.js` `duplicateCodeProblem` | The course form refuses a second current course with the same code and type when it is one you take. A lab may share its lecture's code, and an archived course's code can be used again. |
| `js/examkit.js` `beforeTermWarning`, `SCORE_FIELDS` | The course page and the Calendar share the Score / Out of fields of a graded assessment. Saving an upcoming date from before the term started says to check the year (it is still saved). |
| `js/store.js` `archivedOnly` | The Courses page ends with "Archived courses (n)", a closed list of links, so a course archived by hand or with a term can be opened and brought back. |
| `js/store.js` `withoutArchived` | Leaves out the rows of archived courses (Tasks, Focus picker, Today's and Study's exams, Triage deadlines). Tasks also files the prep of a running exam under Today with an "Exam in progress" chip, not under Past due (`examkit.runningExamIds`). Tasks hides archived ones with a "N tasks from archived courses are hidden. Show them" line under the list; a `#/tasks?course=<id>` link to an archived course shows them. The task form keeps a task's archived course in its Course list, so saving does not unlink it. |
| `js/examkit.js` | `examEnd` / `isInProgress` / `inProgressLabel`: an exam starts at `due` and lasts `duration_min` (2 hours if empty), the same rule as `engine.exam_end`. `ui.assessmentDueChip` shows "In progress until HH:MM" instead of "overdue". `examsAhead`: the exams, midterms and finals still ahead or in progress (21 days), nearest first, with a countdown label and how many of their study sessions are done. `studyPlan` turns the same rows and tasks into the day-by-day "Study plan" card (today to the last exam; a missed session moves to today), which also carries the "Plan study sessions" button when `GET /api/runway` has an offer. Behind Today's "Exams ahead" card, which reads `GET /api/assessments?status=upcoming` and `GET /api/tasks?kind=study` after the page's own data. |
| `js/moodlekit.js` | Pure helpers for Settings > Moodle (V3 step 4), node-tested in `tests/web/moodlekit.test.mjs`: `extractLink` (finds `moodlemobile://token=...` in pasted text), `pasteProblem`, `looksLikeCalendarUrl`, `statusView` (unavailable / connected / disconnected: chip, tone, headline, detail), `connectedLine`, `fallbackLine`, and the plain-language `CONNECT_STEPS` / `CONNECT_NOTES`. Step 5 adds `lastCheckLine`, `pendingLine`, `ATTENDANCE_NOTE` and the course-mapping helpers (`unmapped`, `mappingValue`, `mappingBody`, `mappingOptions`, `courseStateView`). |
| `js/prayerkit.js` | Pure helpers for Settings > Meals and prayer > Prayer times, node-tested in `tests/web/prayerkit.test.mjs`: `cityOptions`, `selectedCity`, `patchForCity` (a city sets its coordinates and usual method together; Custom keeps typed numbers), `hasLocation`, `previewQuery`, `zoneLine` ("Time zone: UTC+03:00 (Arab Standard Time) (from Windows)"), `timeRows`. The block in `views/settings.js` (`meals()`) reads `GET prayer/options` and `GET prayer/preview`. |

**Rule (enforced by `tests/web/hoisting.test.mjs`):** inside `render()`, any helper defined after the first top-level `await` must be a `function` declaration, never a `const` arrow. Arrow consts there are still in the temporal dead zone when `draw()` runs, and the page blanks.

Course page, Attendance: "Recent classes" covers the last four weeks; every row of "Full log" has the same buttons (`markFromRecord`), so an older mark, or one
left behind by a changed class time, can still be changed or cleared.

`api.remove('events'|'courses', id)` handles the server's attendance guard (409). It asks once, then retries with `?force=1`.

## Settings > Moodle (V3 step 4)

`views/settings.js` has a `moodle` section (between Folders and Data). It reads `GET /api/moodle/status` only, so the key never reaches the browser.
Not connected: four plain steps, an **Open Moodle** button (`POST moodle/connect/start`, then `window.open` of `launch_url`; if the browser blocks the tab an
"Open it again" link is shown), a paste box and **Connect** (`POST moodle/connect {link}`; the pasted text is cleared, errors show inline and success shows a toast).
Connected: "Connected as Test Student (user 4242).", **Disconnect** (confirm dialog, `DELETE moodle/connect`) and a "Get a new key" disclosure with the same steps (for when the key expires).
Both states have a "Calendar link instead (deadlines only)" disclosure (`PUT/DELETE moodle/fallback`). If `available` is false the section only says Moodle is switched off and why.
Its helpers (`moodle`, `connectBlock`, `fallbackBlock`, `refresh`, `draw`, ...) are function declarations, as the hoisting test requires. CSS is under `/* === MOODLE */` (`moodle-steps`, `moodle-paste`, `moodle-notes`, `moodle-msg`), tokens only.
Checked at 375 px and in dark mode: no horizontal overflow. The confirm dialog resolves on the native `close` event, so in a hidden browser window (automated checks) it can look stuck; that is how `modal()` already works.

### Check Moodle (V3 step 5)

When connected, Settings > Moodle shows **Check Moodle now** (primary button), "Last checked Sat 17 Oct, 15:00. 4 updates are waiting for you." (from `moodle/status`), the attendance line
("Attendance isn't available through Moodle's app service; Compass keeps your own marks.") and a **Courses** disclosure (`GET moodle/courses`): one row per Moodle course with a chip (the Compass
code, "Not linked" or "Ignored") and a select to link it to one Compass course or ignore it (`PUT moodle/courses/<id>`). It opens by itself while a course still needs a choice. The combined EC 605 + L course
shows its two codes as the current choice. The button opens `moodlediff.js`; when the dialog closes the section reloads its status.
The dialog uses the Tell box styles (`tell-rows`, `tell-row`, `tell-warn`) plus `mdiff-*` (head, group, foot, notes) under the `/* === MOODLE DIFF */` banner; tokens only, so dark mode follows. Checked at 375 px
(light) and 800 px (dark): no horizontal overflow, Apply stays at the bottom of the dialog, and every control is a real button or checkbox with a label.
Copy is calm and short: "Nothing changes until you press Apply. You can undo it afterwards.", "Nothing new. Compass matches Moodle.", "3 Moodle courses aren't linked to a Compass course yet (...)".
Rows that need a second look start unchecked and say why (past due and nothing handed in, a hand edit, two sections, a course total that can look low).

## Tell box: which engine answers (V3 step 3)

The chip next to Send comes from `GET assistant/status` through `tellkit.statusChip`: "Qwen 8B" / "Qwen 4B" (green dot) when the model will answer, "Simple parser" (grey dot) otherwise. The status `hint`
is the chip's tooltip, and when the parser is answering it also shows as a small quiet line beside the chip ("Ollama isn't running, so the simple parser answers."). After a request the chip shows the engine that
answered, and the line under the preview card is `engineLine`: "Understood by Simple parser (31.2 s). Qwen 8B took too long, so the simple parser answered." (the second sentence is the response's `fallback`).
A row with `coming_soon` (one day of a weekly event) is a `soon` row in `tellkit`: shown with its summary and note, the checkbox disabled, never counted by Apply and never sent in `selections`. No CSS was added.

## One day of a weekly block (V3-IDEAS 9)

- `js/occurrencekit.js` is the pure part, node-tested in `tests/web/occurrencekit.test.mjs`: `occurrenceOf(item)` (a calendar or Today item to `{eventId, date, ...}`; `date` is
  the ORIGINAL day, from `item.date` or the key), `canChangeDay`, `countsAsAbsence`, `stateOf` (`normal|skipped|moved`), `path` (`events/<id>/occurrences/<date>`),
  `summaryLine`, `moveDefaults` / `moveProblem` / `moveBody` (the Change time form), `skippedLabel(isToday)` ("Skipped today" / "Skipped"), `movedTitle`, `doneMessage`,
  `ABSENCE_NOTE` and `TOPICS` (`events`, `attendance`, emitted after every change).
- `js/occurrences.js` is the DOM part Calendar and Today share: `skipOccurrence`, `restoreOccurrence`, `moveOccurrence` (a small form: day, starts, ends) and
  `openOccurrenceDialog(item, { editSeries })`. Each change toasts for 12 s with **Undo** (`POST assistant/undo/<log_id>`), and a note such as "Overlaps Team meeting
  (16:30-17:30)." is added to the toast instead of blocking.
- **Calendar**: clicking a block of a weekly event opens the dialog: "This day only" (Change time, Skip this day, or Restore this day on a skipped one, "Back to the usual
  time" on a moved one; a required lecture or lab shows "This counts as an absence in Moodle; Compass only changes your plan.") above "Every week" (Edit every week opens the
  normal event dialog). One-off events still open the normal dialog. A skipped day is a faint dotted ghost with a struck-through title and a small **Restore** button (agenda:
  a row with a "Skipped" chip and a Restore button); a moved day has a small "moved" marker and a tooltip with the usual time. The legend lists "Skipped day".
- **Today**: a skipped class stays in Schedule struck through with the chip "Skipped today" (just "Skipped" on another day) and a **Restore** button, with no attendance
  buttons. It is off the timeline, out of the "with attendance" count and out of the minimum-day class list. A moved class shows a "Moved" chip.
- Tokens only (`/* === OCCURRENCE */` in `app.css`), light and dark, no horizontal scroll at 375 px. The new helpers in the views are function declarations (hoisting test).
- **Not wired yet:** `tellkit.topicsFor` has no case for the three new ops, so after Apply in the Tell box the open page does not
  reload by itself. Add `case 'skip_occurrence': case 'move_occurrence': case 'restore_occurrence': topics.add('events'); topics.add('attendance'); break;` (the same as `TOPICS`),
  and an `editFields` entry (a day, a time and an end time) if the Edit button should work on these rows.


## Today: Moodle card (V3 step 6)

- `js/moodlecardkit.js` is the pure part, node-tested in `tests/web/moodlecardkit.test.mjs`: `isVisible(card)`, `addedHeadline` ("Added from Moodle: 2"), `shownItems` / `itemView` (title, "due Sun 25 Oct, 23:59"),
  `canUndo`, `reviewLine` ("3 updates to review"), `lastCheckLine` ("Last checked Sat 17 Oct, 15:00" or "Not checked yet"), `viaNote` (calendar-link runs), `problem(card)` (offline: quiet, "Couldn't reach Moodle";
  expired: "Your Moodle key expired" with the action "Reconnect in Settings" to `#/settings?section=moodle`; other trouble shows the server's message), `SETTINGS_HREF`.
- `js/views/today.js` loads `GET moodle/daily` after the Today payload (`loadMoodle`, a function declaration; a failure just leaves the card out) and draws `moodleCard()` first in the left column on today's page (not in the minimum day, not on other days).
  Contents: an optional notice (offline or expired), "Added from Moodle: n" with the items and one **Undo** (`POST assistant/undo/<log_id>`, then `assessments` and `tasks` are emitted and a toast says what was undone or kept),
  "N updates to review" with **Review** (opens the existing diff dialog on that run: `openMoodleCheck({runId})`), and the last-check line in the footer. The x button hides it for that check (`POST moodle/daily/dismiss`).
  Not connected, or nothing to say: no card. Reused styles: `card-quiet`, `callout`, `list-item`; the only new CSS is the block "/* Today: Moodle card */" at the end of `app.css`.
- The diff dialog (`moodlediff.js`) now shows a callout when the check added things by itself: "Added 2 new deadlines from Moodle: A, B." with an **Undo** (it becomes "..., then undone."), emits `assessments` and `tasks`
  when it opens such a run, and says "Nothing else to review." instead of "Nothing new" when the only news was the auto-add (`moodlediffkit.autoLine`, `emptyLine(run)`).
- Checked in the browser at 390 px in dark and at desktop width in light, against a temporary database and a fake Moodle: no horizontal scroll, the card sits between the Start here card and the weekly review callout.

## Calendar redesign (17 Oct 2026)

Views: **Day | Week | Agenda** (`calendar.view` in localStorage, wrapped in try/catch by `local`; Day is the default under 760 px when nothing is saved; under 500 px of page width Week is hidden and Day is shown instead). `#/calendar?day=YYYY-MM-DD` opens that day and `?week=` that week. Clicking a day header in Week opens it as a Day.
The pure logic is in `js/calendarkit.js` (node-tested in `tests/web/calendarkit.test.mjs`); `views/calendar.js` only builds elements. Its helpers are function declarations (hoisting test) and "today" comes from `currentDay()`.

- **Grid**: 72 px per hour (Day 96), 08:00 to 23:00, growing for earlier or later items. Only things with a time slot are drawn: classes, work, meetings, suggested blocks. All-day events keep the "All day" row.
- **Text fitting** (`blockMode`): a block gets `one` line ("SW 610 · 09:00", the time only if it fits), `two` (title and time) or `full` (title up to 3 lines, time, place). The title wraps or ends with an ellipsis; the whole text is the tooltip and the `aria-label` (`accessibleName`). In a narrow column only the start time shows.
- **Overlaps** (`layoutColumns`, built on `overlap.js`, which now also returns `cluster`): overlapping blocks share the width in columns, never narrower than 60 px in Week (120 in Day). Beyond that the least important blocks (confirmed first, then tentative, suggested, skipped) fold into a "+N" chip on the right edge of that stretch; it opens a small list.
- **Colour** (`paletteFor`, `tintFor`): a course keeps its own colour as a tinted fill with a solid 4 px left edge; other items use their area token (research, club, personal, career, competition, other; a "work" event with no area counts as a job). Tentative is dashed with a lighter fill, a skipped day is a faint dotted ghost with Restore, a moved day has a dot and a "moved" badge. The fill tint is the strongest one at which both the title and the time text stay at 4.5:1 in light and dark; the theme values it uses live in `calendarkit.js`, and a test fails if they drift from `app.css`. CSS: `--c` (colour) and `--tint` (percent) on the element.
- **Due / To do strip** (`groupStrip`): tasks and deadlines (assessments, Prepare and study tasks, planned and due) sit under each day header as chips in the course colour, deadlines first with a flag, done ones faint and struck through. More than 3 (Day: 8, narrow Day: 4) turn the last row into "+N more", which opens the list. A chip opens the same dialog as before.
- **Prayers**: a 2 px mark on the left edge of the day (no label, `pointer-events: none`, `aria-hidden`) and a tick in the time gutter. The tick is a focusable button: the name and time show on hover or keyboard focus. Resting the pointer on an empty part of the day next to a mark shows the same label.
- **Today** has an accent top edge and a filled date in the header, plus a tinted column. The now line uses `nowMinute()` from the logical day, so time after midnight stays on the day that has not ended yet.
- The legend lists only what is on screen: courses, areas, tentative, skipped, moved, deadline, task, suggested block, prayer time.
- Checked at 1280, 1024 and 375 px in light and dark: no clipped or overflowing text, no horizontal scroll.

## Settings > Alerts (V3 D16, D17)

A new section after Reminders (`alerts()` in `views/settings.js`, pure helpers in `js/alertskit.js`, node-tested in `tests/web/alertskit.test.mjs`). It loads `GET alerts` and draws:
- a status line (`statusLine`, `statusTone`): "Windows notifications are on. Compass starts with Windows.", "... Disabled in Task Manager, so Compass does not start with Windows." (warn tone);
- **Windows notifications** and **Start with Windows** rows, each a chip (`windowsView`, `startupView`: On, Off, Needs attention, Disabled in Task Manager, Not available) and a Turn on / Turn off button (`POST alerts/windows`, `alerts/startup`; an error shows under the rows, not as a toast);
- **Send a test notification** (`POST alerts/test`; says Sent or why Windows did not show it), the last six notifications (`recentLine`), the exam runway text and the one-time **Plan study sessions for upcoming exams** button (only while `runway.count > 0`; emits `tasks`; `runwayResult` says how many were planned and which exams did not get all of theirs), and a "Where to switch this off" details block (Task Manager > Startup apps, Windows Settings > System > Notifications, the Turn off buttons).
- `web/js/reminders.js` asks `GET alerts` on each poll and drops exam, quiz and assignment reminders while `windows.active` is true (`serverCovers`), so the server's Windows notification and the browser's never double; classes, tasks and events stay in the browser.
- The only new CSS is the block "/* Settings: alerts */" at the end of `app.css`. Checked in the browser against a scratch database and a fake shell at 800 px in dark and 375 px in light: no horizontal scroll.

## Setup, modules and profile

- `views/setup.js` is the first-run wizard (route `setup`, not in the sidebar). `app.js` sends a new user there while
  `settings.setup_done === false`; Settings > General reopens it. Each step moves focus to its heading and can be skipped. The first run's welcome step also links to Settings > Data, for restoring a backup from another computer.
  The first question is the role; `rolekit.stepsFor(role)` picks the steps. `setupsteps.js` holds the steps only some
  roles see (term, taught courses, projects, routines, office hours); `setupcourses.js` (pure) builds what they send.
- `modulekit.js` (pure) decides what shows: `routeVisible` (optional modules and the `hidden_pages` setting; Today,
  Calendar, Tasks and Settings always show), `visibleCategories`, `commitmentLaneVisible`, `prayerShown` (the module
  is on, or the daily blocks already were) and `prayerPatch` (switching the module also switches `prayer_blocks`). Use
  `visibleCategories` wherever a list of areas is offered. A page that is hidden or switched off says so and offers to
  show it. Data is never touched. The `club` route and category are labelled "Club".
- `profilekit.js` (pure): `readProfile(settings, localProfile)` for email drafts; the server settings win, the old
  localStorage `compass.profile` is a fallback.
- `api.post(path, blob)` sends a `Blob` as raw bytes (used by Settings > Data > Restore).

## Roles

The `role` setting (`student`, `instructor`, `other`) chooses wording, visible pages and setup questions. It never
forbids anything: the container's `kind` chooses behaviour.

- `rolekit.js` (pure): `roleOf`, `words(settings)` -> `{page, container, containers, addContainer, mainWork, classes}`,
  `groupName`, `kindsFor`, `isStudyKind`, `isWorkKind`, `presetFor`, `rolePatch`, `stepsFor`, `taskKinds`,
  `defaultTaskKind`, `eventKinds`, `roleReason`, `onboardingFor`, `welcomeText` (setup's first screen, neutral until
  a role is picked), `settingsSections`, `leadShown`, and the module followers `reviewQuestions`, `commitmentWords`,
  `todayThree`, `filterChips`. These follow the modules for every role: a section that is off leaves no trace, a
  student's wording is otherwise unchanged.
- Do not write "course", "University" or "Classes" as fixed text where another role can see it: use `words()`, read at
  render time (settings load after the modules are imported). Route names, category keys and API paths never change;
  `academic` means "main work". Student wording stays as it was.
- `roleCard()` (`rolecard.js`, Settings > General) changes the role, asks before applying its page preset, and has a
  switch for each page that can be hidden.
- `termBanner()` (`termbanner.js`, top of Today) stays hidden unless `GET /api/terms` says `prompt`.
- Styles are in `css/roles.css`.

## Taught courses and projects

- `views/courses.js` draws the page by container kind: a course you teach has class times and office hours (with those
  tied to no course, as first-run setup adds them), exam dates
  (no grade, weight or status) with "Plan writing and grading", and its open tasks; a project or area has open tasks,
  the next deadline and weekly sessions. Neither has attendance or risk. An instructor's Teaching page also lists the
  office hours tied to no course, with edit and delete, even with no course left (`sharedOfficeHours`).
- Today adds an "Office hours and grading" card when the day has office hours, or writing or grading is late or due
  within a week.
- `teachkit.js` (pure): `suggestDates`, `paperTasks`, `planValues`, `planHint`, `planBody`, `renames`, `isShared`, `openTasks`,
  `nextDeadline`, `todayTeaching`, `sharedOfficeHours`. The writing and grading tasks are found by course, kind and title, so changing a
  date's title in the app renames its open ones.

## Touch screens (16 Dec 2026)

The last block of `css/app.css` raises buttons, segmented controls and menu rows to finger size under `@media (pointer: coarse)` and sets `touch-action: manipulation` on links and buttons. Widths are left alone on purpose: the Today header (arrows, the minimum-day switch, New task) only just fits on one line at 375 px.

## Work hours (`js/views/work.js`, `js/workkit.js`)

Route `#/work`, optional (`modules.work`). The view draws what `GET /api/work` and the chosen workplace's sessions say:
timer, add form, week, monthly timesheet, CSV and import. The running timer is kept by the server; the page counts on
from `worked_sec` (`workkit.timerNow`), so a wrong device clock does not matter. Only the chosen workplace and the
timer's half-typed note are kept in `localStorage` (`work.place`, and `work.note` as `{at, text}`, tied to its timer). All sums (week, month, limit, copy rows,
summary text) are pure functions in `workkit.js`, tested in `tests/web/workkit.test.mjs`. Weeks follow the
`week_start` setting.

