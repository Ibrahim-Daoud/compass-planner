# Compass API notes (as implemented)

SPEC section 7 is the contract. This file records the exact shapes the backend returns and
the places where it interprets or extends the spec. All times are local wall time
(`YYYY-MM-DD`, `YYYY-MM-DDTHH:MM`, no offset). Day of week: 0 = Sunday ... 6 = Saturday.

## Conventions

- Every non-GET request needs header `X-Compass: 1`. If an `Origin` header is present it must be
  `http://127.0.0.1:<port>` or `http://localhost:<port>`. Failure: `403 {"error": ...}`.
  Every request (including static files) must also carry a `Host` of `127.0.0.1:<port>` or
  `localhost:<port>` (DNS-rebinding guard); browsers do this automatically.
- `/api` requests (reads too) with `Sec-Fetch-Site: cross-site` or `same-site` are a 403, so another page cannot even
  start a download of the database or the calendar. Page files are not affected.
- A request body that is not read in full closes the connection, so it can never be parsed as a second request:
  any `Transfer-Encoding`, a bad or repeated `Content-Length`, headers that do not parse, or a body on a route that
  ignores it (static files, `GET`, `OPTIONS`). Writes answer 400 (bad length, body cut short), 411 or 413 first.
- Bodies are JSON objects (`Content-Type` is not checked). Errors are `{"error": "message"}`:
  400 bad input (message names the field, e.g. `category: must be one of academic, research, ...`),
  403 security, 404 missing id or unknown route, 405 wrong method, 409 conflict, 500 unexpected.
- Booleans are `0/1` in responses. Requests may send `true/false` or `0/1`.
- Creating via `POST /api/<collection>` answers **201** with the saved object. `PATCH` answers 200
  with the saved object. `DELETE` answers `{"deleted": true, "id": n}`.
- Unknown fields in a request body are a 400 (`Unknown field: x`). `id`, `created_at`, `updated_at`
  are accepted and ignored; so are `completed_at` (server-owned) and, on tasks, `score`, `reasons`,
  `course_code`, `next_task` (so a scored task, or the answer to a PATCH-done, can be sent back unchanged).
  `import_title` / `import_due` on assessments are server-owned (returned, ignored in requests).
- Dates and datetimes must have a year from 1970 to 2100 (query params, payloads, settings, filters,
  ICS input). Anything else is `400` (never 500); in an `.ics` import such an event is skipped instead.
- Datetime fields accept a bare date: `due: "2026-10-20"` becomes `2026-10-20T23:59`; event `start`
  becomes `T00:00`, event `end` becomes `T23:59`. Seconds are dropped.
- JSON columns are decoded in responses: `events.days_of_week` (list of 0-6, sorted),
  `reviews.answers` (object).
- List filters: any column as `?col=value`; comma = any of (`status=todo,doing`); `null` = IS NULL
  (`course_id=null`); range operators `col__gte|lte|gt|lt` (`due__lte=2026-10-20T23:59`);
  `order=col` or `order=-col`; `limit=n`. Unknown columns or bad values are a 400.
  `GET /api/tasks?scored=1` (also `/api/tasks/<id>?scored=1`) adds `score`, `reasons`, `course_code`.
- Defaults added by the server: lecture/lab events default to `required=1`, and class/exam events to
  `category="academic"`; `confirmed` defaults to 1. A weekly task without `recur_dow` gets it from
  `due` (else `planned_date`). `completed_at` is set/cleared when `status` becomes/leaves `done`.
  `PATCH /api/tasks/<id>` with `status: "done"` (a task that is not done yet) goes through the same atomic path
  as `POST /tasks/<id>/complete`: other fields in the body are applied first, then the task is marked done and
  the next weekly instance is spawned. That PATCH answers with the task row + `next_task` (row or `null`).
- Deleting a course deletes its events, assessments, resources; tasks/focus sessions keep existing
  with `course_id = null` (open engine-made tasks of its assessments are deleted with them).
- **Attendance guard.** `DELETE /api/events/<id>` and `DELETE /api/courses/<id>` answer
  `409 {"error": "This event|course has attendance records (n); archive it instead, or pass ?force=1"}` when
  attendance rows exist (for a course: on any of its events). `?force=1` (or `true`) deletes anyway, attendance
  included. Archive a course with `PATCH {"archived": true}`.

## GET /api/bootstrap

```
{ settings: {...all settings...},
  courses: [course...],            // all, including archived, sorted by code
  people: [person...],
  today: <the /api/today payload for the current date>,
  now: "2026-10-18T09:00",
  onboarding: { items: [{key, label, link, done, auto}], done_count, total, complete, dismissed },
  backups_dir: "...\\Compass\\backups",
  data_damaged: false,              // the last backup failed SQLite's check
  good_backup: true }               // the folder holds a copy not named damaged-… or empty-…
```

`onboarding.items[].done` = saved flag OR derived from data (`auto: true`): weekly lecture/lab events exist,
assessments exist (for the `other` role, also any task with a due date), any course has absence info, any course standing/grade, 2+ people. To tick an item
manually or dismiss the card: `PATCH /api/settings {"onboarding": {"items": [{"key": "sleep_focus", "done": true}], "dismissed": false}}`
  (stored object is `{items: [{key, done}], dismissed}`: anything else sent is dropped, a different shape is a 400,
  labels and links are never stored. PATCH replaces the whole value, so send all items you want kept).
`complete` is true when everything is done or `dismissed` is true. Links: `#/courses`, `#/settings?section=data` (deadlines while there is no course, `#/triage` after), `#/triage`, `#/settings`, `#/club`.

Settings returned: `wake_time sleep_time buffer_min max_planned_ratio block_min block_max meals prayer_blocks
prayer_times prayer_city prayer_lat prayer_lon prayer_method prayer_asr class_days term_end weekly_targets reminder_leads review_day allowed_roots onboarding theme career assistant`.
`prayer_times` (extra, default `[]`, same `{name,start,end}` shape as `meals`) is subtracted from free time when
`prayer_blocks` is true. With `prayer_blocks` on and `prayer_auto` (default true), the five daily prayers are also
calculated for each date (`app/prayer.py`) for the place in `prayer_city` / `prayer_lat` / `prayer_lon` (default: none,
so nothing is calculated until one is chosen) with `prayer_method` (`umm_al_qura` Fajr 18.5 and Isha Maghrib +90, +120 in
Ramadan; `mwl` 18/17; `isna` 15/15; `egypt` 19.5/17.5; `karachi` 18/18; `tehran`; `jafari`; default `mwl`) and `prayer_asr`
(`standard` or `hanafi`). `prayer_lat` / `prayer_lon` are numbers (-90..90, -180..180) or null. The UTC offset is the computer's
for that date, daylight saving included (`app/localtime.py`). Blocks are made from the adhan for `prayer_block_min` (default 30, 10-90) minutes, with no extra buffer. Friday
Dhuhr is "Jumu'ah", at least 60 minutes. `/api/today` returns them as `prayers: [{name, start, end, auto}]`, and
`GET /api/prayers?from=&to=` (at most 62 days) lists `[{date, name, start, end, auto}]` for the Calendar; both are
empty when prayer blocks are off. `GET /api/prayer/options` -> `{cities: [{name, country, lat, lon, method}], methods: [{id, label}],
asr: [{id, label}], default_method, default_asr, zone: {offset, name, label}}` (`zone` is the computer's time zone).
`GET /api/prayer/preview?lat=&lon=&method=&asr=&date=` (everything optional; missing values come from the saved settings) ->
`{date, method, asr, lat, lon, zone, times: [{name, time, prayer}]}` for Fajr, Sunrise, Dhuhr, Asr, Maghrib, Isha; 400 for bad
values or a date with no sunrise/sunset (polar day). Nothing is saved.

**Time zone.** All stored times are naive local wall time in the computer's zone (`app/localtime.py` is the one place that
knows it, daylight saving included). ICS export writes UTC `Z` times and import converts them back; Moodle timestamps are
converted with the zone in force on that date. `COMPASS_TZ_OFFSET_MINUTES` pins a fixed offset for the process (dev and tests). `PATCH /api/settings` takes any subset; each value is validated and replaces the stored value.

## Logical day (v2)

"Today" on the server is the **logical day**: when `sleep_time` is after midnight (at or before `wake_time`), times
before it still belong to the previous day (00:10 with sleep 00:30 is yesterday). `engine.logical_date(moment, settings)`
is the one definition; the browser mirrors it in `dates.logicalToday` via `store.currentDay()`. It is the default
date for `/api/today`, `/api/bootstrap`, flashcards due, reschedule and recurrence. Focus sessions and completed tasks
are put in a day/week by their logical day (`/api/stats/week`, review prefill), and `GET /api/focus?from=&to=` covers
logical days (from `from`'s rollover to the rollover after `to`). Due dates of deadlines stay calendar dates.

## GET /api/today?date=YYYY-MM-DD (default: today)

```
{ date, now, is_today,
  fixed: [occurrence...],          // events starting that date incl. tentative and all-day
  free_slots: [{start, end}],      // full-day free time (ISO datetimes; sleep after midnight ends next day)
  free_min, capacity_min,          // capacity_min = floor(free_min * max_planned_ratio)
  load: { level: "light"|"normal"|"heavy", reasons: [str] },
  suggestions: { academic: [item<=3], commitment: [item<=3], optional: [item<=3] },
  picks: { academic: pick|null, commitment: pick|null, optional: pick|null },
  optional_paused: null | "Today is demanding. Optional work is paused.",
  mode: "normal"|"mvd", mvd_suggested: bool,
  mvd: { classes: [occurrence (required, confirmed)], academic_session: item+{minutes}|null,
         urgent_commitment: item|null, prepare_tomorrow: item+{label}|null },
  overdue: [item+{hours_overdue}],
  blocks: [{start, end, task_id, label, lane, category, minutes, part, parts}],
  wrap: { can_stop: bool, done_count, total, bonus: item|null },
  plan: day_plan row | null,
  upcoming: [{source:"assessment"|"task", ref_id, title, due, course_id, course_code, kind, hours_left,
              weight?, in_progress?, duration_min? | category?}],   // archived courses left out; the task Compass made for a listed
                                                             // assessment with the same due is left out too
  past_due_assessments: [{assessment_id, course_id, course_code, title, type, due, weight}],
  risk: [risk item...] }           // same as /api/risk
```

- `past_due_assessments`: assessments still `status: "upcoming"` that are over ("past due, not marked"): `due` is
  before now, or for an exam, midterm or final the exam has ended (see "Exam length" below). Oldest first, archived courses left out; `weight` may be `null`, `due` is `YYYY-MM-DDTHH:MM`. The UI should ask
  the user to mark each one submitted or missed (`PATCH /api/assessments/<assessment_id> {status}`). Each also raises
  its course to at least `high` in `/api/risk` ("<title> is past due: mark it submitted or missed"). Always present
  (empty list when nothing is past due), also inside `/api/bootstrap` -> `today`.
- Tasks linked (`assessment_id`) to an assessment in `past_due_assessments` are left out of `overdue`, `suggestions`
  and `mvd.prepare_tomorrow`, so each past-due quiz shows once. A task already pinned in the day plan still shows.
  The same lists also leave out tasks of an exam in progress, tasks of a postponed exam whose old date has passed, and
  every task of an archived course.
- **Exam length.** `assessments.duration_min` (integer 1..1440, `null` = not set) applies to `exam`, `midterm` and
  `final` only, whose `due` is the start time. The exam ends at `due + duration_min`, 120 minutes when not set; an exam
  stored with only a date (`23:59`) and no length ends at `due`. Between `due` and the end it is **in progress**: not in
  `past_due_assessments`, still in `upcoming` (`in_progress: 1`) and `next_due` (which carries `duration_min`), the course
  is `high` (weight >= 10) or `medium` with "<title> is in progress", and today's load is heavy. Postponed exams are never
  in progress. Every other type is over at `due`. Alerts and reminders still count to the start.
- **Archived courses.** Their work is also left out of `upcoming`, `/api/reminders` (and so the alerts), the heavy-day
  reasons, the weekly review's next deadlines, research and delegable lists, the chat agenda's tasks, the runway offer,
  and their **open** tasks in `/api/calendar`. Nothing is changed or deleted; `GET /api/tasks` and `/api/assessments` still
  return everything.
- Weekly-target nudge: from Wednesday (logical day) on, if `academic_blocks` or `club_blocks` is below its range in
  `/api/stats/week`, non-optional tasks of that category score x1.1 with the reason
  `"Weekly target: 1 of 5-8 academic blocks so far"`. It only reorders; the three-priority limit and the
  `max_planned_ratio` cap are unchanged. The same boost shows in `?scored=1` task lists.

- `item` = `{task: <task row>, score, reasons: [str], course_code}`.
- `pick` = item + `{pinned: bool, done: bool}`: the task pinned in the day plan for that slot, else the top
  suggestion (never an already-done one). `wrap.can_stop` is true when every academic/commitment pick is done;
  `wrap.bonus` is then at most one optional extra (never added automatically).
- `occurrence` = the event row with `start`/`end` replaced by the occurrence, plus `event_id`, `date`, `key`
  (`event:<id>:<date>`), `recurring`, `course_code`, `color`, `attendance` (`present|absent|late|excused|null`).
- Suggestions only include open tasks (todo/doing) whose `planned_date` is empty or <= the date.
  Lanes by category: academic -> `academic`; research, club -> `commitment`; career, competition, personal, opportunity -> `optional`.
  When the day is heavy and no optional task is pinned, optional tasks with `optional=1` are removed from
  `suggestions.optional` and `optional_paused` is set (non-optional personal/competition items stay).
- `blocks` use only future free time when the date is today, at most 3 blocks per task, each between
  `block_min` and `block_max`, total <= `capacity_min`. Done picks and (when paused or in MVD mode) optional picks get no block.
  Every block carries `lane` (`academic|commitment|optional`), `part` and `parts` (e.g. 1 of 2).
- Tentative (`confirmed=0`) events never take capacity. A **confirmed all-day** event of kind `event`, `personal`,
  `work` or `course` removes the whole day (it covers every date from its start to its end date): `free_slots` is `[]`,
  `free_min`/`capacity_min` are 0, no blocks, `load = {level: "heavy", reasons: ["All-day: <title>", ...]}`
  (the "Only n min" capacity reason is not added on top). Other all-day kinds (meeting, exam; lectures cannot
  be all-day) do not take capacity. The same rule feeds rescheduling.

## GET /api/calendar?from=&to= (inclusive; default: this Sunday-Saturday week; max 400 days)

Array sorted by `start`. Common keys on every item:
`{key, source, ref_id, title, start, end, all_day, category, course_id, kind, confirmed, required, attendance, course_code, color, status}`.

- `source: "event"`: one item per occurrence, `key = "event:<event_id>:<YYYY-MM-DD>"`, `ref_id` = event id, `kind` = event kind,
  `attendance` = status or null, plus `location`, `status: null`.
- `source: "assessment"`: `key = "assessment:<id>"`, `start = end = due`, `kind` = assessment type, `status` = assessment status,
  `category: "academic"`, plus `weight`.
- `source: "task"`: up to two items per task. `key = "task:<id>:due"` (`phase: "due"`, `start = end = due`) and
  `key = "task:<id>:planned"` (`phase: "planned"`, `all_day: 1`, `T00:00`-`T23:59`, only when `planned_date` differs from the due date).
  Dropped tasks are omitted; done tasks stay (check `status`).

## GET /api/risk

Array (non-archived courses, most urgent first):
`{course_id, code, title, kind, color, level: "critical"|"high"|"medium"|"low"|"unknown", reasons: [str],
absences, absence_limit, dn_warnings, standing, standing_note, current_grade,
next_due: {assessment_id, title, type, due, weight} | null,
missed: [{assessment_id, title, due, recoverable, recovery_action}]}`.
`absences` = `absences_baseline` + count of `absent` attendance rows on events with `required = 1` **and** on a
date that is still a real occurrence of the event (rows for dates a moved or shortened class no longer meets are
kept but not counted; moving the class back counts them again). `unknown` means "needs audit".

Absence levels (limit L, absences a): `critical` when `a >= L`; `high` when `L >= 2` and `a >= min(0.75 L, L - 1)`;
`medium` from `a >= 0.5 L`. At medium and high the reason reads like `"4 of 6 absences used (2 left)"`
(critical keeps `"Absences at the limit (6/6)"`). A limit of 0 is
"no absences allowed": one absence is `critical` (`"Absences over the limit (1/0)"`). Other levels: see SPEC 5, plus: an assessment with
`status = "upcoming"` and `due` in the past makes the course at least `high`.

## GET /api/stats/week?start= (any date; normalised to its Sunday)

```
{ week_start, week_end,
  focus: { total_min, sessions, by_category: {category: min}, by_course: [{course_id, code, minutes}] },
  targets: { academic_blocks|club_blocks|skill_sessions: {count, target: [lo, hi], state: "below"|"in_range"|"above"} },
  planning: { minutes, target },
  tasks: { done, missed, rescheduled },
  attendance: { present, absent, late, excused } }
```
A "block"/"session" is a focus session that was completed or lasted >= 20 min. `skill_sessions` counts the weekly skill habit:
non-academic sessions whose task title, task notes or session note contain `settings.career.habit.name` (case-insensitive; an empty name counts nothing). A **non-academic task marked done in the week** (`completed_at` inside
the week) whose title or notes contain the name counts as one more session, unless a counted
focus session linked to that same task (`task_id`) already stands for it. `planning.minutes` = focus minutes on tasks of kind `planning`.
`tasks.missed` = open tasks whose due fell in the week and has passed; `rescheduled` = open tasks with `reschedule_count > 0`
updated in the week.

## Assessments and their priority task

Creating an assessment (API or `.ics` import) with `status = "upcoming"`, a `due` and a `type` in
quiz, exam, midterm, final, assignment, lab_report, project, presentation also creates **one** linked task
(`source: "engine"`, `assessment_id` set, `category: "academic"`, the assessment's `course_id`, `due` = assessment due,
`status: "todo"`), so it competes for the Today priority slots. Type `other` gets none, and neither does an exam,
midterm, final, quiz or presentation that an `.ics` import brings in already over (see `POST /api/import/ics`).

| type | title | kind | estimate_min |
|---|---|---|---|
| exam, midterm, final | `Prepare: <assessment title>` | `exam_prep` | 50 |
| quiz | `Prepare: <title>` | `exam_prep` | 30 |
| presentation | `Prepare: <title>` | `exam_prep` | 60 |
| assignment, lab_report, project | `Finish: <title>` | `assignment` | 60 |

`consequence` = 5 if `weight >= 20` or type is exam/midterm/final, else 4.

The task follows the assessment (open tasks only: todo, doing, delegated):
due change -> task `due` changes; `course_id` change -> follows; title change -> follows unless the task was renamed;
status `submitted`/`graded`/`excused` -> task `done` (with `completed_at`); `missed` -> task `dropped`;
back to `upcoming` -> a closed engine task is reopened (never a second one); `type` changed into a graded type -> task
created if none is linked. Deleting the assessment deletes its open engine task (done ones stay as history, manual
tasks only lose the link); deleting a course does the same for all its assessments. A task that the user deleted is not
recreated by later edits. Find the task with `GET /api/tasks?assessment_id=<id>`.

## Terms (`app/api_terms.py`, logic in `app/terms.py`)

- `GET /api/terms` -> `{current, past: [{name, start, end, closed_at, count}], prompt}`.
- `GET /api/terms/preview?old_end=` -> `{current, suggested, containers, loose_events}`.
- `POST /api/terms/rollover` `{old_name, old_end, name, start, end, archive_ids, end_event_ids}` ->
  `{archived, capped_events, current, backup}`. The database is copied to `backups/before-term-*.db` (newest 5 kept)
  before the body is checked; restoring that copy is the undo. A copy made before a schema upgrade is
  `before-upgrade-*.db`, also 5 kept.

## Teaching (`app/api_teaching.py`, logic in `app/teaching.py`)

- `POST /api/teaching/assessments/<id>/plan` `{write_by, grade_by, write_min, grade_min}` (all optional; the estimates
  are minutes, 1 to 1440) -> `{tasks: [row]}`. The assessment's container must be a live `teaching` course (400
  otherwise). The tasks are `academic`, kind `exam_setting` or `grading`, titled "Write: ..." and "Grade: ...", with
  `course_id` and no `assessment_id`, so moving the assessment does not move them.
- A date left out means the suggested one for a new task (7 days before and 7 days after, never in the past; nothing to
  write once the date has passed, nothing at all while it is postponed) and no change to an open one. `null` or `""`
  skips that job. Planning again updates the open (`todo`, `doing`, `delegated`) task of the same course and title.

## Other endpoints

- `PUT /api/dayplans/<date>` partial upsert, returns the row `{date, academic_task_id, commitment_task_id, optional_task_id, mode, note, energy, reflection, created_at, updated_at}`.
  Also `GET /api/dayplans/<date>` (row or `null`) and `GET /api/dayplans?from=&to=`.
- `PUT /api/attendance {event_id, date, status, note?}` upserts; the date must be a real occurrence of the event (else 400), unless a mark for that date already exists
  (a class whose days changed keeps its marks, and they can be corrected).
  `DELETE /api/attendance?event_id=&date=` clears it. `GET /api/attendance?course_id=&event_id=&from=&to=` ->
  `[{id, event_id, date, status, note, course_id, title, kind}]`.
- `POST /api/tasks/<id>/complete` -> the task row + `next_task` (new row or `null`). The done transition is one atomic
  `UPDATE ... WHERE status NOT IN ('done')`; only the call that really changes the row may spawn, so a double click or
  a retry returns `next_task: null` (no duplicate). No next instance is spawned either when an open (todo/doing)
  weekly task with the same title, category and `recur_dow` already exists (e.g. done -> todo -> done again).
  Next instance: first `recur_dow` strictly after max(today, this instance's due/planned date); same time of day on `due`.
  `PATCH status=done` takes the same path (see Conventions).
- `POST /api/tasks/<id>/reschedule {to_date?}` and `POST /api/tasks/<id>/miss` (always automatic) -> the saved task row
  + `missed: bool` + `reschedule: {date, flag, reschedule_count, needs_rethink, message, options}`.
  `flag` is `null | "no_fit_before_due" (date = today) | "past_due" | "no_capacity"`. From the third reschedule
  `needs_rethink` is true and `options` = `[{action: "split"|"drop"|"ask_for_help", label}]`. 409 if the task is not todo/doing.
- `POST /api/focus` -> 201 focus row. `category` and `course_id` default from `task_id`. `started_at` defaults to now.
  `GET /api/focus?from=&to=&task_id=&course_id=&category=` (from/to are logical days); `DELETE /api/focus/<id>`.
- Flashcards: `GET /api/flashcards/due?deck=&limit=` (due <= today), `GET /api/flashcards/decks` -> `[{deck, total, due, new}]`,
  `POST /api/flashcards/<id>/review {grade 0..3}` -> updated card, `POST /api/flashcards/import {deck, text}` -> 201
  `{deck, created, skipped: [lines]}`. Grade map to SM-2 quality: again 1, hard 3, good 4, easy 5. Again = lapse: reps 0,
  interval 0, due today (so a session can show it again). Hard/good/easy: ease floor 1.3, intervals 1, 6, then x ease.
- Reviews: `GET /api/reviews` (newest first), `GET /api/reviews/<sunday>` (an empty `{id: null, week_start, answers: {}, stop_doing: ""}` if none),
  `PUT /api/reviews/<sunday>` `{answers: {q1..q8}, stop_doing}` (non-Sunday = 400),
  `GET /api/reviews/<sunday>/prefill` -> `{week_start, week_end, question_facts: {q1: "at_risk_courses", q2: "unresolved", q3: "next_week_deadlines", q4: "research_due", q5: "president_decisions", q6: "delegable", q7: "sleep_proxy", q8: "stats"}, at_risk_courses: {courses: [{course_id, code, level, reasons}], needs_audit: [code]}, unresolved: {dn: [...], missed: [...]}, next_week_deadlines: [top 3; the task Compass made for a listed assessment, same due, is left out], research_due: [...], president_decisions: [...], delegable: {tasks, decisions}, sleep_proxy: {late_sessions, minutes, sessions, sleep_time}, stats: <week stats>}`.
- `POST /api/opportunities/<id>/gate` -> `{opportunity_id, verdict: "accept_ok"|"wait"|"decline_recommended", reasons: [str]}` (not persisted).
- `GET /api/reminders?hours=48` -> flat list sorted by `fire_at`: `{key, source, type: "assessment-kind"|"task"|"attendance"|"event", ref_id, title, due, fire_at, lead_min, fired, course_id, course_code, text}`.
  One entry per (item, lead). Listed while the item is still ahead of now and `fire_at <= now + hours`; `fired` = `fire_at <= now`.
  A lead key that is present with an empty list (`"lecture": []`) means no reminders for that kind; only a missing key
  falls back to `default`.
  Use `key` to avoid notifying twice. Required classes -> `attendance`, other confirmed events -> `event`.
  `type` for assessments is the lead key: `exam`, `quiz`, `assignment` or `default`.
- `GET /api/export.ics?scope=all|academic` -> `text/calendar`, attachment. UIDs are `compass-<kind>-<key>[-date]@compass.local` (the date only on a weekly event, so a one-off event that is moved stays the same one);
  the random `key` is made at the first export (table `export_keys`) and never reused after a delete. Deadlines have no `DTEND`; an exam lasts `duration_min` (or the default), and one with only a date is all day. A postponed assessment and its
  "Prepare/Finish" task are left out, and so is that task while it has the same date as the assessment (study sessions stay). Importing a Compass export leaves an assessment that is already here as it is (counted in `own`). `POST /api/import/ics {text, course_id?}` ->
  `{created, updated, skipped, unmatched: [{uid, summary, due}], own, cancelled, repeating, changed_instances, unknown_zone, past, classes, classes_kept, past_repeats, cancelled_kept, old_single, capped, capped_classes, open_until}`. `skipped` is the total; `own` (a
  Compass export) and `cancelled` (`STATUS:CANCELLED`) count some of them. A cancellation adds nothing and removes
  nothing that an earlier import added. Weekly series are expanded (see "Weekly series in an import" below). A timetable that lists each class as its own event is read as classes too: timed events that do not read as work, with the same title (a meeting number after "Lecture", "Tutorial" and the like aside) on two dates or more, become one-off calendar events (`classes`), never assessments. Any other repeat (another `FREQ`, a weekly
  rule with `BYSETPOS` / `BYMONTH` / numbered days or a `DTSTART` that is not one of its `BYDAY` days, `RDATE`, or several `RECURRENCE-ID` instances with no series) becomes
  one assessment on its first date: `repeating` counts those and `changed_instances` the changed or cancelled dates that
  were left out. A time with a `TZID` is
  converted by the rules in the file's own `VTIMEZONE` (yearly rules, `RDATE`, daylight saving included); when the file
  has none, or one that is not understood, the written time is kept and `unknown_zone` counts it. `past` counts the new
  items that are already over. A past exam, quiz or presentation gets no `Prepare:` task (a past assignment, lab report
  or project still gets `Finish:`); if the calendar later moves it ahead, the task is created then. Both screens that import (Settings and the setup wizard) word the answer with
  `web/js/icskit.js`, so what was left out is always said. Each VEVENT that is not a class (weekly, or listed date by date; a title that reads as work to hand in or a test is not one) becomes an assessment keyed by UID (a series: one a date); re-importing is a no-op;
  a known UID updates only `title` / `due`, and only a field whose incoming value differs from the value seen at the
  **last import** (stored in the server-owned `import_title` / `import_due`), so a title or due date edited by hand
  survives a re-import unless the calendar itself changes that field. Skipped: no start (including a year outside
  1970-2100), Moodle "opens" markers, duplicate UIDs in the file, Compass's own export (`@compass.local` UIDs),
  already up to date. `course_id` assigns otherwise-unmatched events to that course.
  Matching: "SW 612 Labs Report 2" / "SW 612 Lab ..." / "SW 612 L" go to the lab course `SW 612 L`, never to the
  lecture course. Type guess checks `project` before `midterm`/`final` ("Midterm Project" is a project).
- **Weekly series in an import** (`app/icsrepeat.py`: `FREQ=WEEKLY` with `INTERVAL`, `BYDAY`, `COUNT`, `UNTIL`, `WKST`). Dates are
  counted in the file's own zone, then converted to local time.
  - A **class** (timed, lasting up to a day, type guess `other` or a lab session, summary not "... due"; `created` counts it and so does `classes`)
    becomes one weekly event of the matched course (`kind` lecture/lab/teaching as the container, else `work`), `repeat_until` from
    `COUNT`/`UNTIL`, empty without one. `EXDATE` and cancelled instances are `skip` exceptions; a `RECURRENCE-ID` instance, or a date
    that daylight saving in the file's zone puts at another local time, is a `move`. With `INTERVAL` over 1 it is one one-off event a date.
    The event keeps the series in `events.source_uid`; a later import leaves it exactly as it is (`classes_kept`), calendar changes
    included. An assessment an earlier version made from the same series stays (`old_single`). A summary with the word "lab" or
    "laboratory" and no "report" is a lab session: a class of kind `lab`. A lecture code followed by "Lab" matches its lab
    course where there is one ("SW 614 L"), and otherwise the course itself (`icsio.course_patterns`).
  - Any other series is one assessment a date. The first keeps the plain UID, later ones are `<UID>#<original date as YYYYMMDD>`.
    A past date that is not already here is not imported (`past_repeats`); a date the calendar dropped that is here stays
    (`cancelled_kept`). `RANGE=THISANDFUTURE` instances are not applied (`changed_instances`).
  - No end: dated items stop at the `term_end` setting, or 26 weeks ahead when none is set or it ended before the series began;
    `open_until` is that date. A weekly class without an end has no `repeat_until`.
  - Limits: 200 new dates a series and 500 a file from today on (classes listed date by date have their own 2,000 a file), 10,000 dates walked a series and 50,000 a file, 2,000 `EXDATE`
    values an event. `capped` counts the series cut short, `capped_classes` the single-dated classes left for the next import of the file.
- `GET /api/resources/scan?course_id=` -> array `[{name, path, rel, ext, size, mtime, modified, is_guide}]` (course `folder_path`, depth 3, max 200, newest first).
- `POST /api/open {path}` -> `{opened: <resolved path>}`. 400 for URLs, empty or **non-absolute** paths
  (`os.path.isabs`, checked before anything is resolved); 403 outside allowed roots (course folders + `allowed_roots`);
  404 if it does not exist. Folders open, except, on macOS only, those it treats as programs or plug-ins (`.app`, `.pkg`,
  `.workflow`, `.prefPane` and the like: `files.BUNDLE_EXTENSIONS`, 403). A file opens only if its extension is on the **allowlist**
  `.pdf .doc .docx .ppt .pptx .xls .xlsx .csv .txt .md .html .htm .png .jpg .jpeg .gif .webp .svg .zip`
  (anything else, including no extension, is 403 "not programs or scripts"). Root, case, UNC and junction checks are
  unchanged (the path is resolved before comparing).
- `POST /api/backup` -> `{path, damaged}` (`damaged`: the data fails SQLite's `quick_check`; the copy is named
  `damaged-…` and no good backup is pruned; a copy of a database with nothing in it is named `empty-…`, only
  the newest 3 are kept, and it never pushes a good one out). `GET /api/health` -> `{ok: true, app: "compass", version}`, answered without opening the database.

## Tell Compass, step 1: validate, apply, undo, log

Step 1 of `docs/V3-DESIGN.md` (section 7). Nothing here calls a model or reads a sentence yet: `/interpret` (step 2) will
create the proposals that these routes check, apply and undo. All routes need the usual `X-Compass` / Origin / Host
checks. Text values in an action are capped at 500 characters (`ok: false` from validate, `400` from apply).

- `POST /api/assistant/validate {op, fields}` checks one action and writes nothing. Always `200` for a well-formed
  request (a missing or non-text `op` is a `400`), with
  `{op, ok, normalized, summary, warnings, notes, error, checked}`:
  - `normalized`: the cleaned fields (dates `YYYY-MM-DD`, times `HH:MM`, defaults filled); `validate` accepts it back
    unchanged. A prayer-relative time stays as `time_ref` (for example `after_isha`) and is worked out again for the date.
  - `warnings`: amber notes (a date in the past or more than 120 days ahead, a deadline after `term_end`, an assessment
    at 00:00, a duplicate, a mark that overwrites a different mark, a minimum day that already is one). The row stays
    selectable. `checked` is the state the row should start in: a likely duplicate or a no-op starts `false`.
  - `notes`: plain information, for example `after Isha = 19:26 (Isha 18:56 on Fri 16 Oct)` or
    `Also adds a task: Prepare: Quiz 3 (30 min)`.
  - `error`: set (with `ok: false`, `checked: false`) when the row cannot be applied: a missing field, an unknown id,
    an archived course, a closed task, or no class on that date. (A weekly class as a plain reschedule target answers with a pointer to the one-day ops; see "One day of a weekly block".)
  - `fields` use the flat schema of V3-DESIGN 2.2: `course_id type title date time time_ref end_time all_day weight
    category estimate_min kind confirmed status mode target said`. `null` or empty means "not given"; an unknown key is
    an error. `target` is `{source: "task"|"event"|"assessment", id}`, or a bare id where only one source fits.
  - Ops: `add_assessment add_task add_event mark_attendance reschedule set_mode complete_task mark_assessment what_now`,
    and for Moodle sync `update_assessment link_moodle_item set_course` (see "Sync from Moodle")
    (the last is read only and never changes anything). Validation builds the same record the matching endpoint builds
    (`db.build_record`), so the messages are the API's own.
- `POST /api/assistant/apply {proposal_id, items: [{key, checked, fields?}]}` -> `{log_id, applied: [{key, ref}], undo_available}`.
  `proposal_id` is the `assistant_log` row of a pending proposal. Items left out or unchecked are not applied; `fields`
  is an edit laid over the stored fields (`null` clears one). Every checked item is validated again on the server and
  all of them are applied in one savepoint: if one fails the answer is `400 {"error": "Nothing was changed: <reason>"}`
  and nothing is saved. `409` if the proposal is not pending ("That proposal was already applied"), `404` if unknown.
  `ref` is `{table, id}` (`day_plans` uses the date as id; `assessments` also gives `task_id`, `complete_task` gives
  `next_task_id` when a weekly copy was added).
- `POST /api/assistant/undo/<log_id>` -> `{undone: [{key, summary}], kept: [{key, reason}]}`. Items are undone newest
  first. An item whose rows changed after the apply (compared by value, not by `updated_at`, which only has minute
  precision) is **kept** with a reason such as `SW 612 Quiz 3 was edited after this, so it was left as it is.`, and the
  rest are still undone. Calling it again retries only what was kept. `409` when already undone, still pending, or the
  request made no changes (only `what_now`).
  - add_*: the created row is deleted (an assessment takes its open engine task along); an event with attendance is kept.
  - mark_attendance: the previous status and note come back, or the row is deleted if there was none.
  - reschedule: `planned_date` and `reschedule_count` (task), `due` (assessment, its task follows), `start`/`end` (event).
  - set_mode: the previous mode, or the day plan is deleted if Compass made it and nothing else was added to it.
  - complete_task: back to its earlier status, and the spawned weekly copy is deleted if untouched (else the item is kept).
  - mark_assessment: the previous status (its task follows, as today).
- `GET /api/assistant/log?limit=20` (1-100) -> newest first
  `[{id, created_at, kind, text, engine, model, ms, status, source_ref, source, applied: [{key, op, ref, summary}], applied_at, undone_at, undo_available}]`.
  `status` is `pending | applied | dismissed | undone`. The stored proposal and undo records are not returned.
- `DELETE /api/assistant/log` -> `{deleted: n}`. Clears the history (D9); proposals still `pending` stay.

## Tell Compass, step 2: interpret, status, dismiss

Step 2 of `docs/V3-DESIGN.md` (section 7): the words go in, a stored proposal comes out. The only engine is the rule parser
(`app/assistant_rules.py`); step 3 adds the model in front of it at one place, `assistant._propose`. Nothing here calls the
network or writes to the planner. Same `X-Compass` / Origin / Host checks as the other assistant routes.

- `POST /api/assistant/interpret {text}` -> `{proposal_id, engine, label, model, ms, reply, question, choices, items, can_apply, answer?}`.
  `text` is 1 to 500 characters (spaces collapsed; empty or longer is a `400`). The sentence is stored as a `pending`
  proposal (`kind: "tell"`); `items` are the checked-again rows, `{key, op, said, summary, fields, warnings, notes, error, checked}`,
  ready for `/apply {proposal_id, items: [{key, checked, fields?}]}`. At most 5 items.
  - `notes` are plain remarks for the preview (`"next monday" = Mon 19 Oct`, `after Isha = 19:26 (...)`) and are only in this response.
  - `question` + `choices` (`[{label, text}]`): the phrase fits more than one thing, so `items` is empty. `text` is the whole sentence
    with the unclear part rewritten to name the thing by id (`move task #7 to 2026-10-18`, `missed event #2 2026-10-16`,
    `missed assessment #3`). Send it to `/interpret` again to get one answer. A question can have no choices ("When is the SW 612
    quiz?"); the client appends the answer to the same sentence.
  - `reply`: a calm sentence when nothing could be proposed, or a note about a part that was skipped.
  - `answer` (only when a clause was "what should I do now"): `{date, mode, load, picks: [{task_id, title, course_code, category, due, lane, reasons, minutes}], note}`,
    from the engine's picks for the logical day (never ranked from the words). `minutes` is `block_min`, for `#/focus?task=<id>&minutes=<n>`.
  - `can_apply` is false when no item changes anything. A proposal with nothing to apply (a question, a reply, a "what now"
    answer) is closed (`dismissed`) at once; `pending` tell proposals older than 24 hours are closed on the next interpret.
- `GET /api/assistant/status` -> `{ollama: "down", engine: "parser", label, model, pulled: false, loaded: false, enabled}`. In step 2 it
  never touches the network; step 3 reports Ollama's real state.
- `POST /api/assistant/dismiss/<log_id>` -> `{dismissed: bool}`. The Cancel button: a `pending` proposal becomes `dismissed`; one that was
  already applied or undone is left alone (`dismissed: false`). `404` if unknown. Not in the design's route list; added so Cancel does not
  leave `pending` rows (those are never purged).

What the parser reads (one clause at a time; "and"/"then" start a new clause only when both sides stand on their own):
`<course> <quiz|exam|midterm|final|assignment|lab report|project|presentation> [number] <date> [time] [worth N percent]` (add_assessment);
`missed|skipped|wasn't at|absent from|didn't make it to <course> [today|yesterday|on <day>]`, `late to <course>` (mark_attendance;
a named quiz/assignment/deadline marks the assessment missed instead; a lab with a class and open work asks which);
`move|push|reschedule|postpone <words> to <date> [time]` (reschedule); `minimum day|wiped|exhausted|survival mode|mvd`, `back to normal` (set_mode);
`what should I do now|what's next` (what_now); `done with|finished|completed <words>` and `submitted|handed in <words>` (a graded piece of
work becomes mark_assessment submitted, anything else complete_task); `study|review|remind me to|I need to|add task <words> [date] [for an hour]` (add_task,
category academic when a course is named); `meeting|workshop|appointment|... <date> <time>` (add_event, with `from 3 to 5` or `for an hour`).
Course names come from the courses table (code, title) plus a short hand list (`assistant_rules.HAND_ALIASES`); "SW six fourteen", "SW614",
"TS lab" (SW 614 L) and "chemistry" (EC 605) work. Targets of move/done/submitted are matched by words against open tasks, upcoming assessments and
events (a source word like "task" or "event" narrows it); two close matches become a question.

`PATCH /api/settings` accepts `assistant: {enabled, model, submit_on_pause}` (defaults `true`, `"qwen3:8b"`, `false`; keys
left out keep their defaults; an unknown key is a `400`). `GET /api/bootstrap` returns it with the other settings.

Rules the actions follow (`app/actions.py`, `app/when.py`):
- Dates and times are resolved by code (`app/when.py`), never trusted from a model: "next Monday" and "on Monday" are the
  first Monday after the logical today, weeks start on Sunday, "at 1" to "at 7" is the afternoon, and prayer-relative
  times (`before_ / at_ / after_` + `fajr dhuhr asr maghrib isha`) come from `app/prayer.py` through
  `engine.prayer_blocks`, even with prayer blocks off in Settings. "After" is the end of the prayer block (Jumu'ah at
  least 60 minutes), "before" is the adhan minus `buffer_min` for events and tasks and the adhan itself for a deadline.
  `set_mode` without a date uses the logical day.
- Moving a single occurrence of a weekly event is `move_occurrence` (see "One day of a weekly block"); one-off events, tasks and open assessments are moved by `reschedule`.
- The task helpers `complete_task`, `reschedule_task` and `open_task` live in `actions.py` and are called by
  `POST /api/tasks/<id>/complete|reschedule|miss` and `PATCH` (status done), so the endpoints and the actions behave
  identically. A task that is not todo/doing is still a `409` ("That task is already done").

## Database

`PRAGMA user_version` is **15**. Existing databases are upgraded in place on startup (a copy of the old file is put in the
backups folder first when an upgrade is about to run).

- Version 2 adds `assessments.import_title` and `assessments.import_due` (last imported title/due; rows that already have a
  `uid` get their current values) and creates the linked task for every existing upcoming, graded-type assessment that has
  no task yet.
- Version 3 adds `assistant_log`, the proposals and apply log of Tell Compass (V3-DESIGN 3.9):
  `id, created_at, kind ('tell'|'moodle'|'announcement'|'email'), text, engine, model, ms, status ('pending'|'applied'|'dismissed'|'undone'),
  source_ref (unique, NULL allowed), source (JSON), proposal (JSON), applied (JSON), undo (JSON), applied_at, undone_at`.
  It is not a generic CRUD collection. Rows older than 90 days (D9) are deleted on startup, except `pending` ones.
- Version 4 adds the Moodle tables sync needs (step 5): `moodle_courses`, `moodle_items`, `moodle_runs` (see "Sync from Moodle" below).
  Upgrading a v3 file keeps every row; a copy of the old file is put in the backups folder first.
- Version 5 adds `event_exceptions` (one day of a weekly block; see "One day of a weekly block" below). Upgrading a v4 file keeps every row.
- Versions 6 and 7 add `notifications` and, for the exam safety net, `notifications.result` and `runway` (see "Exam safety net").
- Version 8 adds `assessments.confirmed` (default 1) and `assessments.source_note`: an exam found in an email or announcement is stored with `confirmed 0` and the sentence it came from (see "Exam news").
- Versions 9 to 12 add `assessments.postponed` / `news_at`, the generic career and club settings, the stored week start and
  `assessments.duration_min`.
- Version 13 renames the club category to `club` in tasks, events, the weekly target and stored proposals.
- Version 14 adds `courses.term`; version 15 adds the `export_keys` table and `events.source_uid` (server-owned: the calendar series
  an import made an event from). See ARCHITECTURE section 3.

## Moodle (V3 step 4: connect, status, disconnect)

Code: `app/moodle.py` (client, allowlist, launch link), `app/wincred.py` (Credential Manager), routes in `app/api.py`.
Nothing here changes Moodle. The key is stored in Windows Credential Manager (generic credentials `Compass/Moodle` and
`Compass/MoodleCalendar`), never in `compass.db`, and no response, log line or error message contains it.

- `GET /api/moodle/status` -> `{available, message, connected, user, userid, connected_at, last_check, last_apply, pending, mapping_needed, fallback_ics}`.
  It never calls Moodle: `connected` means a key is stored. `available: false` (with a `message`) means the Credential
  Manager can't be used, and Moodle stays off (there is no plain-text fallback). `user`/`userid`/`connected_at` come from
  `meta.moodle_connection`, written when connecting. `last_check`, `last_apply`, `pending` (`{}`), `mapping_needed` (false) were
  placeholders in step 4 and are filled in by step 5 (see "Sync from Moodle"). `fallback_ics` says whether a calendar link is stored (the link itself is never returned).
- `POST /api/moodle/connect/start` -> `{launch_url, expires_in: 600}`. A new random passport is kept in memory for 10 minutes
  (a second call replaces it). `launch_url` is `<the Moodle site URL>/admin/tool/mobile/launch.php?service=moodle_mobile_app&passport=<16 hex>&urlscheme=moodlemobile`.
  Makes no request. `409` when the Credential Manager is unavailable.
- `POST /api/moodle/connect {link}` -> `{connected: true, user, userid, message: "Connected as Test Student (user 4242)."}`.
  `link` is the pasted `moodlemobile://token=<base64>` (spaces, quotes or a `Location:` prefix around it are fine; `+/` or `-_`
  alphabets and missing `=` padding are fine). The text decodes to `signature:::token[:::privatetoken]`; `signature` must equal
  `md5(<the Moodle site URL> + passport)`, the token is kept and the private token dropped. The key is tested with
  `core_webservice_get_site_info` **before** it is stored, so a bad key is never saved. A link works once.
  Errors: `400` (no attempt started or it timed out, not a link, can't be read, belongs to a different attempt, Moodle did not
  accept the key), `409` (Credential Manager unavailable or refused), `502` (Moodle didn't answer / answered oddly).
- `DELETE /api/moodle/connect` -> `{connected: false, forgotten: bool}`. Removes the key and the saved details; the calendar link stays.
- `PUT /api/moodle/fallback {url}` -> `{fallback_ics: true}` (not in the design's route list): the calendar export link from
  Moodle > Calendar > Export calendar > Get calendar URL (D3). Must be `<the Moodle site URL>/calendar/export_execute.php?...authtoken=...`.
  `DELETE /api/moodle/fallback` -> `{fallback_ics: false, forgotten: bool}`. Nothing fetches the link yet (step 6).

The REST client (`moodle.Client(token).call(function, params)`): POST to `/webservice/rest/server.php` with the token in the body only,
HTTPS, 20 s timeout, redirects refused, one call at a time with a 0.2 s gap, answers over 8 MB refused. `moodle.ALLOWED_FUNCTIONS` is
the 11 functions of V3-DESIGN 3.4 (including the two forum reads of 4.1); anything else raises `NotAllowed` before any socket is
opened. Errors are `MoodleError` with a safe `message`, `code` and HTTP `status`: `invalidtoken` -> "Your Moodle key expired. Get a new one (2 min)." (409),
no network -> "Moodle didn't answer. Nothing was changed." (502).

`tools/moodle_probe.py` (manual): `python tools\moodle_probe.py [--dry-run] [--out DIR] [--no-save]`. Calls each allowlisted function once and
prints shapes (not values) plus course codes, forum names and per-class attendance counts; never the key or message bodies. Saves the raw
answers (key scrubbed) as `<function>.json` and `index.json` in `%LOCALAPPDATA%\Compass\probe`, and refuses a folder inside a OneDrive folder.
Tests for all of this never touch the network or the real Credential Manager (`tests/moodle_support.py` holds the fakes); the only real
Credential Manager test uses a throwaway `Compass-test-<uuid>` target and deletes it.

## One-click Moodle connect (optional link handler)

`GET|POST|DELETE /api/moodle/handler` reads, writes or removes Compass's per-user handler for `moodlemobile://`
links (`app/linkhandler.py`): one key, `HKCU\Software\Classes\moodlemobile`, whose command runs
`pythonw tools\moodle_link.py -- "%1"` (after `--` a link cannot pass for an option). The helper posts the link to `POST /api/moodle/connect` (same checks as the
paste box: the 10-minute passport, the key test, Credential Manager) and shows one Windows message. It removes the
single `/` Windows appends to links it hands over (base64 may contain `/`, so only when that leaves 4n characters).
Status: `{available, on, current, other_app}`; `current` is false when the folder or Python moved (Settings offers
Repair). A key owned by another app is never changed or removed (409). Nothing is written until the user presses
Set up in Settings > Moodle; with it on, Settings polls `/api/moodle/status` after Open Moodle and flips to
Connected by itself.

## Sync from Moodle (V3 step 5: check, review, apply, undo)

Code: `app/moodlesync.py` (snapshot, mapping, diff, runs), the three new ops in `app/actions.py`, routes in `app/api.py`.
A check only **reads** Moodle through `moodle.Client`, so only the 11 allowlisted functions can be called, and it only
**proposes**: nothing in the planner changes until a row is applied (D5). Apply and Undo use the same path as Tell Compass
(`actions.apply_proposal` / `actions.undo_log`, rows in `assistant_log` with `kind: "moodle"`).

### Routes

- `POST /api/moodle/sync` -> `{run_id, started}`. Starts a check in a background thread, or returns the one that is already
  running (`started: false`). `409` "Moodle isn't connected" when no key is stored. A run that was left `running` by a closed
  Compass (older than 10 minutes) is closed as an error on the next start.
- `GET /api/moodle/runs/<id>` -> `{id, status: "running"|"ok"|"error", progress, started_at, finished_at, errors, proposal_id, proposal_status, diff}`.
  While running, `progress` is plain text ("Reading grades (3 of 8)") and `diff` is `null`; the browser polls once a second.
  `errors` is `[{function, what, message}]`: on an `ok` run these are functions that failed while the rest worked (their items are
  not treated as gone); on an `error` run (expired key, no network, an unexpected stop) the first one is the message to show.
  `diff` is `{checked_at, counts, groups, gone, notes, history, other_section, mapping_needed}`:
  - `groups`: `[{id: "new"|"link"|"changed"|"status"|"total", title, rows}]`, empty groups left out. A row is
    `{key, item, kind: "add"|"link"|"change"|"status"|"total", op, name, course_code, due, summary, warnings, notes, error, checked, fields}`;
    `checked` is the state the row starts in, and every row is checked again against Compass as it is now (the same
    `actions.proposal_items` as the Tell preview). Row keys look like `assign:31031:link`.
  - `counts`: `{new, link, changed, submitted, graded, total, all}`.
  - `gone`: linked items Moodle no longer lists (`[{key, title}]`). Shown, never deleted, and only for an assessment still `upcoming`,
    and only when that course's assignment and quiz lists were read in full.
  - `notes`: always has the attendance line (below); also says when a combined course's total is not copied.
  - `history`: how many items were left out as older than 21 days, or handed in and past their date.
  - `other_section`: how many "<name> - <Day> section" duplicates were dropped; `mapping_needed`: Moodle courses with no Compass course.
  Once the proposal is applied, dismissed or undone, `proposal_status` says so and `diff.groups` is empty.
- `POST /api/moodle/runs/<id>/apply {items: [row keys]}` -> `{log_id, applied: [{key, ref}], undo_available}`. One transaction; if
  one row no longer validates it is `400 "Nothing was changed: ..."`. `409` when the proposal was already applied or put aside,
  `409` when the check found nothing. **Undo** is the existing `POST /api/assistant/undo/<log_id>`; **Cancel** is the existing
  `POST /api/assistant/dismiss/<proposal_id>`. A new check puts the previous pending one aside.
- `GET /api/moodle/courses` -> `[{moodle_id, shortname, fullname, course_ids, codes, ignored, confirmed, state: "mapped"|"ignored"|"unmapped"}]`
  (the Moodle courses seen by a check so far). `PUT /api/moodle/courses/<id> {course_ids, ignored}` confirms or changes a mapping
  (`404` for a Moodle course not seen yet, `400` for an unknown or archived Compass course).
- `GET /api/moodle/status` now fills in `last_check` (when the last good check finished), `last_apply`, `pending` (the `counts` of the last
  check while its proposal is still pending, zeros left out) and `mapping_needed` (true while a Moodle course has no Compass course and is
  not ignored). It still never calls Moodle.

### What a check reads (allowlist only, about 35 calls, one at a time)

`core_webservice_get_site_info` (user id), `core_course_get_enrolled_courses_by_timeline_classification` (courses),
`mod_assign_get_assignments` and `mod_quiz_get_quizzes_by_courses` (for the mapped, not ignored courses only),
`core_calendar_get_action_events_by_timesort` (-14 to +60 days, paged; only activities that are neither an assignment nor a quiz),
`gradereport_user_get_grade_items` (one per course), `gradereport_overview_get_course_grades`, then
`mod_assign_get_submission_status` / `mod_quiz_get_user_attempts` for work due in the last 21 days or ahead, and for linked work not
graded yet (never for something Compass already has as graded; a regrade shows up in the gradebook). At most 60 of those.
Deadlines come from the assignment and quiz lists, **not** from the calendar alone: the real calendar answer was empty because everything
outstanding was already handed in.
Not called: any site-specific plugin function, the forum functions (step 9).

**Attendance is not synced.** The mobile service has no `mod_attendance` functions, and Compass calls no site-specific plugin, so an
`absences_baseline` from Moodle's totals (D6) is not possible through the key.
Compass keeps your own marks and says so in the dialog and in Settings > Moodle: "Attendance isn't available through Moodle's app service;
Compass keeps your own marks." No row ever touches attendance, `absences_baseline` or the day mode.

### Mapping Moodle to Compass

- Courses: matched by the code at the start of the Moodle short or full name (`SW 612 L - A1/...` -> SW 612 L, `BHV 650 - A1` -> BHV 650,
  `EC 605 + L (F2026)` -> **both** EC 605 and EC 605 L), saved in `moodle_courses` with `confirmed = 0` and tried again until a Compass course is
  found. A course nothing matches (the bootcamp, the surveys course) is `unmapped` and counts in `mapping_needed` until it is linked or
  ignored; nothing from it is read. In the combined EC 605 + L course an item whose name starts with "Lab" goes to the lab course, the rest to
  the lecture course. Moodle's one course total for it is not copied (it can't be split).
- Items: `assign:<id>`, `quiz:<id>`, `event:<id>` in `moodle_items`, linked to an assessment (one item per assessment). Type: a quiz is a
  `quiz` unless its name says midterm / final / exam; an assignment uses the `.ics` guess (`Lab 5` -> `lab_report`, otherwise `assignment`).
  Titles lose Moodle-only parts ("- Sunday section", a trailing "submission", "- Click here to see the file") and get the course code like
  every other assessment (`SW 614 Assignment 1`).
- Deadline: the due date, else the cut-off date, else not a deadline. A personal extension later than the due date replaces it.
- Section pairs ("Lab 6 - Thursday Section" / "Sunday Section") count as one item: the one with your submission, or that you can submit to
  (`canedit` / `cansubmit`), is kept. Moodle also hides the other section's module (a "No access rights" warning, counted in `hidden`).
  When it can't be told, both rows start unchecked with "Moodle lists this for two sections. Tick it only if it is yours."
- An assessment Compass already has is **linked**, not duplicated: same course, similar title (numbers must agree, the course code and
  words like "submission" are ignored) and due within a day (within three days when the titles are the same). The row is "Link Moodle
  'Assignment 1 submission' to SW 614 Assignment 1".

### The diff rules (3.6)

A field is proposed only when **Moodle's** value changed since it was last dealt with (`moodle_items.last_seen`), so a hand edit wins.
When the link is made, the values that already agree are recorded; a value that was not applied stays proposed.
- New deadline (`add_assessment` with status / score / max): checked, except an item past due that Moodle shows nothing handed in for (unchecked,
  "Past due, and Moodle shows nothing handed in.") or a duplicate. Work handed in and past its date, and anything due over 21 days ago, is not
  listed ("N older or finished items were left out."); graded work is.
- Moved due date or rename (`update_assessment`): checked when Compass still has what Moodle gave last time; unchecked, with "You changed this date
  yourself." / "You may have set this date yourself." (first look) / "You changed the title yourself." otherwise. On the first look a hand-made title stays.
- Submitted or graded (`update_assessment`): checked when Compass is `upcoming` (submitted) or `upcoming`/`submitted` (graded, with score and maximum).
  Moodle never takes a status back. A different grade already in Compass: "Compass has 70/100 now.", unchecked when it was set by hand. `missed` / `excused` in
  Compass: unchecked.
- Course total (`set_course`, `current_grade`): always unchecked with "Moodle's total counts work that isn't graded yet, so it can look low." (a course
  can show a very low total with full marks on every lab). Not proposed when equal, when Moodle's value did not change, or for a combined course.
- Weights are not proposed: the functions in use don't give them.

### New ops (`app/actions.py`, same validate / apply / undo path)

- `update_assessment {target, title?, date?, time?, status?, score?, max_score?, moodle?}`: changes only what differs (the summary says what; nothing to change
  starts unchecked "Compass already has this."). Undo restores the fields, refused (the row is kept, with a reason) if the assessment was edited since.
- `link_moodle_item {target, moodle}`: records the link and the Moodle values that agree. Undo removes it.
- `set_course {course_id, current_grade, moodle?}`. Undo restores the grade and the course's `last_seen`.
- `add_assessment` also takes `status`, `score`, `max_score` and `moodle` (handed-in work gets no task and no "in the past" note; a Moodle date never gets the
  "past" or "far ahead" notes). Undo deletes the row and its link.
- The `moodle` field is `{key, course, seen, label?, warn?, uncheck?}`: `key` like `assign:31014` (also `quiz:`, `event:`), `course` the Moodle course id,
  `seen` plain values (stored in `last_seen`), `warn` / `uncheck` notes the sync wants on the row. Nothing in it is sent to Moodle.
- Existing `POST /api/assistant/validate` accepts the new ops too; the rule parser never produces them.

### Database v4

`moodle_courses (moodle_id PK, shortname, fullname, course_ids JSON, ignored, confirmed, last_seen JSON, updated_at)`,
`moodle_items (key PK, moodle_course_id, assessment_id -> assessments ON DELETE SET NULL, last_seen JSON, updated_at)` with a unique index on
`assessment_id`, and `moodle_runs (id, started_at, finished_at, status, progress, diff JSON, errors JSON)` (the last 30 are kept; `diff` holds the
row list, counts and the proposal id, not the Compass data). None are generic CRUD collections.

### Tests and fixtures

`tests/fixtures/moodle/*.json` have the shapes of Moodle's answers with made-up courses, ids, names, grades, dates and person.
`tools/moodle_fixtures.py PROBE_DIR` builds such a set from your own probe: it fakes the person, course and activity names,
grades, file names and sizes, intro text and links, moves every date by the same number of weeks, renumbers the ids, and
refuses to write if a real value is left. Read the result before committing it. Never commit the raw probe files. The other submission states (submitted, draft, new) are derived from the graded one,
and `calendar_events.json` follows Moodle's documented shape. `tests/moodle_sync_support.py` has `FakeClient`, which answers like Moodle and enforces
the same allowlist.

## Tell Compass step 3: the local model

**`app/ollama.py`** (stdlib `urllib`, loopback only). `origin()` accepts only `http://127.0.0.1` or `http://localhost` (no https, no user info, no other
host; `localhost` is connected as `127.0.0.1`); anything else returns `reason: "refused"` before a socket opens. No proxy, no redirects. Nothing raises:
`status(model)` returns `{up, pulled, loaded, models, reason, detail}` (`/api/tags` then `/api/ps`, 0.5 s each) and `chat(model, messages, schema)` returns
`{ok, content, ms, load_ms, prompt_tokens, output_tokens}` or `{ok: False, reason, detail}` with reason `down | timeout | refused | not_pulled | bad_response | error`.
Chat sends `stream: false, think: false, format: <schema>, keep_alive: "10m"`, options `temperature 0, num_ctx 6144, num_predict 700, seed 7`. Timeouts: 30 s when the
model is not loaded yet, 15 s when it is. **`num_ctx` is 6144, not the 4096 in the design**: the prompt is about 4.1k tokens, and at 4096 Ollama silently cuts it and
re-reads everything on each request (3 s instead of 1.1 s). qwen3:8b with 6144 is 5.9 GB, all in VRAM.

**`app/assistant_prompt.py`.** `SYSTEM_RULES` + a compact CONTEXT (dates table from yesterday for 15 days with today marked, courses with ids and nicknames,
recent classes with event ids, open assessments, top 40 open tasks, one-off events and repeating blocks with their days, prayer times for today and tomorrow) go in the
system message; 17 worked examples are built from the user's own ids and dates (an example that cannot be built is left out); the clock and the user's words come last, so
Ollama can reuse its cached prompt. Prompt size with the eval fixture: 4.1k tokens (rules about 1k, context about 1.2k, examples about 0.7k). `SCHEMA` is the flat
action of V3-DESIGN 2.2 plus `change_occurrence`. **Property order in the schema matters**: constrained output writes fields in that order, so `target` comes first
and `said` last (with `status` before `target`, the model could never write a status). `parse_output` raises `BadOutput` for non-JSON, an unknown op or a bad target;
fields an op does not read, empty values and a `kind` that is not a real kind are dropped.

**`app/assistant.py`.** `_propose` order: switched off in Settings -> parser. A sentence with `task #7` style ids -> parser first (exact; this is what question buttons
send back). Otherwise `model_propose`: status, spoken text (`ctx.prep`: lower case, no fillers, "SW six twelve" -> "sw 612"), one retry with a different seed if the JSON is bad
and at least 4 s of the budget is left, then the code's checks (below). The parser answers instead when Ollama is down or not pulled, on a timeout or an error, on unreadable
output twice, when every model action fails `actions.validate` and the parser does better, when the model proposed nothing and the parser did, and when the parser found more valid
actions than the model ("missed part of what you said"). Every fallback sets `fallback` (a calm sentence) on the response; `engine` / `label` / `model` say who answered (`Qwen 8B`,
`Qwen 4B`, `Simple parser`).

Checks that overrule the model (a note on the row says what changed and what the model said): the one date phrase in that action's words (`assistant_rules.Slots`, past-looking for
"missed"), a prayer-relative or clock time, the course named, the assessment type word, the category words (club, research words, gym/bank/job; "lab work" with no course is
research), the class of the named course on that day for attendance, `kind: work` for job and lab-work blocks, the end of a block from "two hours". A phrase that fits several things
("push the quiz to monday") or none ("move it to sunday") becomes a question; the parser supplies the buttons. `interpret` calls the model **before** touching the database, so no write
transaction is open while it thinks.

**`change_occurrence`** (`{event_title, date, action: skip|move, new_start?, new_end?}`): the model can ask for one day of a repeating block. It is never stored or applied. The response
gets an extra row `{op: "change_occurrence", coming_soon: true, checked: false, error: null, summary: "Skip Lab hours on Fri 16 Oct", notes: [... "coming soon"]}`, and `can_apply` ignores it.
A class (lecture or lab) gets the reply "That class repeats every week, and I can't change a single day yet." instead. When the real ops land, replace `coming_rows` in `assistant.py`.

**`GET /api/assistant/status`** now returns Ollama's real state: `{ollama: "up"|"down", engine: "model"|"parser", label, model, pulled, loaded, enabled, hint}`. `hint` is a short sentence
when the parser is answering (Ollama off, model not installed, switched off in Settings) or when the model is not loaded yet. **`POST /api/assistant/interpret`** gains `fallback`.

**`tools/assistant_eval.py`** (manual, 127.0.0.1 only): 64 dictated phrases on a fixed scratch planner (Fri 16 Oct 2026 10:00), scored on the validated action. `python tools\assistant_eval.py`
runs both D1 models and the parser; `--list` prints the phrases; `--verbose`, `--json FILE`, `--limit N`, `--model NAME`. Pass mark: 90% fully correct and p95 under 4 s. It also prints "chain"
(what the app would show) and "model only" (before the code's checks).

**Tests.** `tests/__init__.py` replaces `ollama._open`, so no test can reach a real Ollama (it looks switched off). `test_ollama.py` (urllib mocked), `test_assistant_prompt.py`,
`test_assistant_model.py` (Ollama mocked: good answer, bad JSON, timeout, down, not pulled, switched off, ids, a parser that does better, questions, `change_occurrence`, status).

## One day of a weekly block (V3-IDEAS 9)

Skip or move ONE occurrence of a weekly event (a class, "Lab hours", "Weekend job", the History lecture) without touching
the series. This replaces the D8 refusal. Code: `app/recurrence.py` (`expand_events`, `find_occurrence`), `app/actions.py`
(three ops, `resolve_occurrence`, `run_occurrence_op`), `app/assistant_rules.py` (the phrases), routes in `app/api.py`.

- **Database v5** adds `event_exceptions (id, event_id -> events ON DELETE CASCADE, date, action 'skip'|'move', new_start, new_end, note, created_at, updated_at, UNIQUE(event_id, date))`.
  `date` is the occurrence's ORIGINAL date (`YYYY-MM-DD`). `new_start` / `new_end` are datetimes for a move and may be on another
  day. Upgrading a v4 file keeps every row (a copy of the old file is put in the backups folder first). Not a generic CRUD
  collection. Deleting an event deletes its exceptions. A series edit never touches them; an exception whose date is no longer an
  occurrence (the days or the end date changed) is ignored, and works again if the series goes back.
- **`expand_events(events, from, to, term_end, exceptions=None, include_skipped=False)`**: exceptions come from `exceptions`
  (`{event_id: {date: row}}`) or from each event's own `exceptions` key (`db.with_exceptions(conn, events)`, which `db.load_data` does
  for every event). A skipped day disappears (with `include_skipped` it stays, `skipped: 1`, at its normal time). A moved day appears at
  `new_start..new_end` with `moved: 1`, `original_start`, `original_end`; its `date` and `key` stay the original day's
  (`event:<id>:<original date>`), so attendance, reminders and the `.ics` UID are stable. Every occurrence now has `moved` and `skipped` (0/1).
  `find_occurrence(event, day, term_end, include_skipped)` finds an occurrence by its original date, even when it moved to another day.
- **What follows**: free time and capacity (a skipped class frees its time, a moved one blocks the new time), `/api/today`
  `fixed` (an occurrence is listed on the day it STARTS; a skipped one stays in the list with `skipped: 1`, is left out of free-time
  maths and out of `mvd.classes`, and has no attendance), `/api/calendar` (events also carry `date`, `recurring`, `skipped`, `moved`,
  `original_start`, `original_end`, `exception_note`; a skipped day is still listed so the UI can show a ghost), `/api/reminders`
  (skipped: none; moved: at the new time, same key), the `.ics` export (skipped: absent; moved: new time, same UID) and risk /
  absences (`is_occurrence`: a skipped class cannot count as an absence, a moved one still does on its original date).
- **Attendance**: `PUT /api/attendance` on a skipped day is a `400` ("That day is skipped (...), so there is nothing to mark");
  `mark_attendance` says the same. A moved class takes attendance on its original date.
- **Ops** (same validate / apply / undo / log as the others; fields `target` or `event_id`, `date` = the original day):
  - `skip_occurrence {target|event_id, date}`. Note on a required lecture or lab: "This counts as an absence in Moodle; Compass only changes your plan."
    "Already skipped." starts unchecked; a day in the past is a warning.
  - `move_occurrence {target|event_id, date, new_date?, time | time_ref, end_time?}`. `new_date` defaults to `date`; with no `time` and a
    different `new_date` the usual time is kept; without `end_time` the length is kept (the series length, also after a second move).
    Warnings (the row stays checked): "Overlaps SW 612 Lecture (10:00-10:50).", "Overlaps Asr (15:20-15:50)." (prayer blocks), "Already at that time." (unchecked).
  - `restore_occurrence {target|event_id, date}`: deletes the exception. Error when the day is already as usual.
  - Errors: not a weekly event ("... does not repeat every week, so change the event itself instead."), a date that is not one of its occurrences
    ("... doesn't happen on Tue 20 Oct"), an archived course. A plain `reschedule` of a weekly event now answers with where to go
    ("... repeats every week. To change one day, say which day (skip or move that day); to change every week, edit the schedule on the Calendar page.").
    Moving a one-off (non-weekly) event is still the normal `reschedule` / event edit.
  - Undo restores the previous exception (or deletes the new one); a row changed after the apply is kept with a reason, like the other ops.
- **`actions.resolve_occurrence(conn, now, words, day, action, new_time=None, new_end=None, new_date=None, event_id=None)`** finds the weekly event
  from loose words and returns `{op, fields, event_id, label, candidates, reply}`. `action` is `"skip"`, `"move"` or `"restore"`; `day` the
  occurrence's original date; `new_time` is `HH:MM` or a `time_ref` such as `after_isha`. "lab" with no course named is the research lab
  (a weekly event without a course whose title has "lab", such as "Lab hours"), falling back to a course lab when it has none that day; with a course it is
  that course's lab. "job" / "shift" is the "Weekend job"; "work" is the job, else a work block; "lecture" / "class" with a course is that
  course's; "history lecture" matches by title; any other word that is in a weekly event's title narrows the match (even to nothing that day);
  filler words are ignored. One match: `op` and `fields` are set, ready for `actions.validate` / `create_proposal`. Several: `op` is `None` and
  `candidates` is `[{event_id, label, time}]` (ask, then call again with `event_id`). None: `reply` ("I don't see a weekly lab on Mon 19 Oct.",
  "I don't see a skipped or moved lab on Fri 16 Oct.", "That's already skipped on Sat 17 Oct.").
- **Phrases** the rule parser turns into these ops (the intent `occurrence`): "I'm not going to the lab today", "I can't make the lab on monday",
  "no job this saturday", "skip tomorrow's SW 612 lecture", "skip the history lecture on wednesday", "move today's lab to 5 pm" / "to 5" (keeps the
  length), "move today's lab to 5 to 7" (both ends), "move today's lab to tuesday at 5", "move today's lab to after isha", "put my lab back today",
  "I'm going to the lab after all". The day is the one named (today by default). Two matches ask "Which one do you want to skip on Mon 19 Oct?" with
  one button each (the answer is `skip event #12 2026-10-19`). A move with no time asks "What time should I move Lab hours on Fri 16 Oct to?".
  Several days at once ("all my labs this week", "every lecture") still gets `OCCURRENCE_SOON`: "Compass changes one day of a weekly block at a time for now...".
- **Routes** (usual `X-Compass` checks):
  - `POST /api/events/<id>/occurrences/<YYYY-MM-DD>` `{action: "skip"}` or `{action: "move", start: "2026-10-21T17:00", end?: "2026-10-21T18:30"}` (`end` on the
    same day as `start`; without it the length is kept). Answers `{log_id, applied, undo_available, summary, warnings, notes}`.
  - `DELETE /api/events/<id>/occurrences/<YYYY-MM-DD>` puts the day back (same answer).
  - Both go through the same op and the same `assistant_log` row as Tell Compass (`kind: "tell"`, `engine: "calendar"`), so Undo is `POST /api/assistant/undo/<log_id>`.
    `400` for an unknown field, a bad action / date / time, a day that is not an occurrence, a non-weekly event, nothing to restore; `404` for an unknown event.


## Daily Moodle check, auto-add and the Today card (V3 step 6, D14)

Code: `app/moodledaily.py` (the thread, when to run, the card), `app/moodleauto.py` (what is added without asking), `app/moodleics.py` (the calendar-link fallback),
`app/notify.py` (the notification record), routes in `app/api.py`. Database v6 adds `notifications`. Nothing here calls Moodle except the check itself, through the same
allowlisted `moodle.Client` (or `moodle.fetch_calendar`). Tests never reach the network or `~/.compass`.

### When the daily check runs

`server.py` starts one daemon thread (`moodledaily.DailyCheck`, off with `--no-daily-check`). After `START_DELAY_SECONDS` (20) it looks at the clock every `TICK_SECONDS` (600)
and runs `tick`, which does the check in that same thread, so a request never waits for it. `decide(now, started_at, last_ok, last_try, last_code, connected_at)` is pure:
- nothing connected (no key and no calendar link), or the credential store can't be read: nothing runs and nothing is recorded;
- a good check made by this process is next due 24 h later (`EVERY_HOURS`); an older one (made before this process started) is due after 20 h (`CHECK_AFTER_HOURS`), so a
  start-up check happens when the last one is over 20 h old, and a manual check counts as the day's check;
- after a failed check: `unreachable` and anything else wait `RETRY_OFFLINE_MINUTES` (30), an expired key waits `RETRY_EXPIRED_HOURS` (6), and a key connected after the failure is tried at once.

A failed check is a normal `moodle_runs` row with `status: "error"` and `errors: [{message, code}]` (`code` is `unreachable`, `invalidtoken`, ...), so the reason is on record. Two checks never
overlap: `moodlesync.start_run` returns the one that is running and the tick reports `already running`. With a key the check is the usual one; with no key but a stored calendar link it is
the `.ics` fallback (below). `meta.moodle_auto_add = "0"` turns auto-add off (everything is proposed, as in step 5); there is no screen for it.

### What is added by itself (D14) and what is only proposed

A check (daily or manual) adds a row automatically only when ALL of these hold: it is a new `add_assessment` (an assignment, a quiz or a calendar item of a mapped course); it is still ahead (not past due);
Moodle shows nothing handed in (no `status`); the sync did not flag it (two sections, past due); the item was never seen (not in `moodle_items`, so something you deleted by hand does not come back);
it was not undone before (`meta.moodle_declined`, written by `actions.undo_log`); it validates as a checked row against Compass as it is now (a likely duplicate does not); and there are at most
`MAX_AUTO` (12) of them (more looks like a first load of the term: nothing is added and all of it is proposed). Everything else stays a proposal exactly as in step 5: moved dates and renames, submitted
or graded, links to existing work, course totals, past-due adds, and anything of a course that is not mapped (those are never read). Nothing is ever deleted.

The chosen rows go through `actions.create_proposal` and `actions.apply_proposal` as ONE `assistant_log` row (`kind: "moodle"`, `engine: "moodle-auto"`, text "Added from Moodle"), so one `POST /api/assistant/undo/<log_id>`
takes the whole batch back. The rest becomes the usual pending proposal. An undone item is proposed from then on, unchecked, with "You undid this one before." If the batch cannot be applied, nothing is added and
every row stays a proposal (`auto.error` says why). On the fixtures (Sat 17 Oct 2026 15:00): 20 new items, 2 added (SW 614 Assignment 1, EC 605 L Lab 6), 18 held as past due, and 3 course totals proposed.

`sync_once(..., auto_add=False)` is unchanged by default; `run_job` passes `auto_add` (on unless the meta switch is "0"). The run's `diff` JSON gets `auto: {log_id, added: [{assessment_id, title, course_code, type, due}], held: {row key: reason}, error}`
(reasons: `past_due`, `unclear`, `handed_in`, `known`, `declined`, `cap`, `invalid`, `unchecked`), and its `counts` / `rows` are only what is still proposed.
`GET /api/moodle/runs/<id>` has a new top-level `auto`: `{log_id, count, items, undo_available, undone, error}` or `null`.

### Notifications (`app/notify.py`, table `notifications`)

`notify(title, body, kind, ref=None, *, conn, now)` inserts a row and commits nothing (it rolls back with the caller). Columns: `id, created_at, kind, title, body, ref, shown_at` (`shown_at` stays empty until a later
step shows it as a Windows notification). Written by an auto-add: `kind "moodle_added"`, title "Added 2 deadlines from Moodle", body "EC 605 L Lab 7 (Sun 25 Oct), ... and 2 more" (three named), `ref "log:<id>"`; and for each new
exam, midterm, final or quiz: `kind "exam_added"`, title "New midterm: BHV 650 Midterm 2", body "Thu 29 Oct 10:00. Added from Moodle.", `ref "assessment:<id>"`. Title is cut at 120 characters and body at 400.
Applying a proposal by hand does not notify.

### Routes

- `GET /api/moodle/daily` -> `{visible, state: "off"|"ok"|"offline"|"expired"|"error", via: "key"|"ics"|null, last_check, message, run_id, added, review}`. Never calls Moodle. `added` is what the newest good check added by itself
  (kept 48 h, so a quiet check the next morning doesn't hide it; gone once undone): `{log_id, count, items, undo_available, run_id}`. `review` is `{count, run_id, proposal_id}` while the last good check's proposal is still pending. `visible` is false when
  nothing is connected, when there is nothing to say, or after a dismiss. `state` is the outcome of the latest check (`offline` for `unreachable`, `expired` for an expired key or calendar link; a key connected after the failure clears it).
- `POST /api/moodle/daily/dismiss {run_id}` -> `{dismissed}`: hides the card for every check up to `run_id` (stored in `meta.moodle_card_dismissed`, never goes backwards); the next check with something to say shows it again.

### Calendar-link fallback (D3)

`moodle.fetch_calendar()` GETs the stored link: the link must be `<the Moodle site URL>/calendar/export_execute.php?...authtoken=...` (same check as saving it), 20 s timeout, no redirects, at most 4 MB, and the answer must be an
`.ics`. Errors carry safe messages and never the link (403/404/redirect/not a calendar give code `invalidtoken`, "The Moodle calendar link no longer works. Get a new one in Settings."). `moodleics.import_new` reads it with the existing
`icsio.plan_import`, deadlines only: new events of a known course that are ahead and validate as checked are added through `actions` (one `moodle-auto` log row, Undo, the same notifications) and get their `uid` so tomorrow doesn't add them
again. Changed dates are only counted (`changed`), unmatched events are counted (`unmatched`), nothing is deleted or moved, and there is no cap of its own (the duplicate check is the guard; weekly series keep the import's limits). Weekly classes are left out: this adds no timetable. The run's `diff.source` is `"ics"`.

### Tests

`tests/test_moodleauto.py` (classification, fixture checks, changes stay proposals, undo, cap, failure, run job), `tests/test_moodledaily.py` (`decide` with an injected clock, `tick` offline / expired / reconnected / overlap, the thread loop with a fake wait, the card, notify, routes, a request answered while a check is mid-way),
`tests/test_moodleics.py` (import, fetch with a fake HTTP response, the full fallback path). The older sync tests set `meta.moodle_auto_add = "0"` in `setUp`, because they are about the proposal.

## Exam safety net (V3 D16, D17): Windows notifications, Start with Windows, the exam runway

Code: `app/runway.py` (study sessions), `app/alerts.py` (the notification loop), `app/winnotify.py` (Windows: toasts, shortcuts, Task Manager state), `app/notify.py` (the rows), routes in `app/api.py`.
Database v7 (`db._migration_7`): `notifications.result` (`shown`, `skipped` or `failed: <why>`), an index on `notifications.ref`, and table `runway`. Setting `windows_notifications` (bool, default false).
Nothing writes to Windows until a button in Settings > Alerts is pressed. Tests inject the folders, the PowerShell runner and the StartupApproved reader, so they never make a real shortcut, registry write or toast.

### Exam runway (D17), `runway.py`

`db.insert_row` / `update_row` / `delete_row` on `assessments` call `runway.sync_assessment`, so every route (the form, Tell Compass, the Moodle check, an `.ics` import, undo) gets it.
- Sessions: final 5, midterm 4, exam 4, quiz 2. Window (days before the exam's own date): final 10, midterm 7, exam 7, quiz 3. Other types get none.
- A session is a task: `source engine`, `kind study`, `category academic`, the exam's course, `assessment_id`, `planned_date` = its day, `due` = that day 23:59, `estimate_min` = `block_max` (50), consequence 4 (finals, midterms, exams) or 3 (quizzes), title `Study for <assessment title> (n of total)`. The assessment's own `Prepare:` task is separate and never touched (`db.RUNWAY_TASK` / `NOT_RUNWAY_TASK` keep the two apart in `ensure_assessment_task` and `_follow_assessment`).
- Days: from the first day of the window or today (whichever is later) to the day BEFORE the exam, so never on or after the exam time. A day takes a session when it has fewer than 3 planned priorities and `day_capacity` (60% of free time) minus what is planned already leaves room for 50 minutes; today only counts the free time still ahead. At most one session per day per exam. With more fitting days than sessions the days are spread evenly (first and last included, a single session goes on the latest day). With fewer, fewer are planned: `runway.planned < wanted`, never an overloaded day.
- The nearest exam: when it finds no day at all because later exams were planned first, one session of a later exam (the latest one first) gives up its slot and moves to another free day of its own exam, or is dropped. Only a session nobody has touched (to do, on the day it was planned for, never rescheduled, not pinned) of an exam that keeps at least one other open session (16 Dec 2026).
- Following the exam: a changed `due` or `type` plans the open sessions again (done ones stay and count, numbering continues); any other edit leaves the plan alone (a session moved by hand stays), except that title and course changes are followed. `submitted`, `graded`, `excused`, `missed`, a past due date or a type that is not a runway type removes the open sessions (done ones stay); back to `upcoming` plans again. Deleting the assessment or its course deletes the open sessions; undoing an add removes them with the assessment.
- Existing assessments are planned only on request: `runway` has one row per assessment Compass plans for (`due` = the date the sessions were planned for, `wanted`, `planned`). An assessment with no row is left alone by edits. `GET /api/runway` -> `{count, items: [{id, title, type, due, sessions}]}` (upcoming runway types with no row); `POST /api/runway/plan` -> `{count, sessions, items: [{id, title, due, wanted, planned, days}]}` plans them in due order (each sees the capacity the one before took); a second call plans nothing.
- The Tell Compass preview of an add says "Also plans up to N study sessions before it". Tell Compass still cannot move or mark a study session by voice (engine tasks of an upcoming assessment stay out of its candidates, so "move the quiz" finds the quiz).

### Notification loop (D16), `alerts.py`

`server.py` starts `NotifyLoop` (a daemon thread, off with `--no-notify`) next to the daily Moodle check (off with `--no-daily-check`; that thread was parsed but never started before this step). It looks at the clock every 60 s (`tick`):
- nothing unless `windows_notifications` is true; nothing in the sleep window (`sleep_time` to `wake_time`): alerts due then are written and shown at wake time, with fresh text;
- for each upcoming assessment (`engine.reminders`, the `reminder_leads` settings: exam/midterm/final 3 d, 1 d, 2 h; quiz 1 d, 2 h; assignment, lab report, project, presentation 2 d, 12 h, 2 h; "everything else" gets none) the NEWEST lead that has come becomes a `notifications` row `kind exam_alert`, `ref assessment:<id>:<lead>@<due>` (the dedupe key; a moved exam alerts again). Older leads that also came are recorded as `skipped`. A lead that had passed before the assessment was added is skipped (the "new exam" row covers it); an assignment's catch-up is limited to 12 h, an exam's or quiz's is not. Submitted, graded, excused, missed and past work never alerts;
- every row with `shown_at` empty (these, and the `moodle_added` / `exam_added` rows) is shown, at most 4 per tick; rows older than 24 h are skipped. Showing = `winnotify.Shell.toast(title, body, "http://127.0.0.1:<port>/#/today")`, then `shown_at` and `result` are set and `meta.notify_last` = `{at, ok, why}`. A failure is recorded (`failed: <why>`) and not retried.
Text: "SW 612 Quiz 3 is tomorrow at 13:00", "... is in 2 hours, at 13:00", "... is on Thu 22 Oct at 10:00", "is due" for assignments; the body is "Next study session: Mon 19 Oct." when there is one.

### Windows (`winnotify.py`)

- Toast: Windows PowerShell + WinRT `ToastNotificationManager` as app id `Compass.StudyPlanner`, XML `<toast activationType="protocol" launch="http://127.0.0.1:<port>/#/today">` with `ToastGeneric` text lines. The script is fixed; the XML and the id travel in environment variables. It is run with `-EncodedCommand` (the execution policy does not apply) and no window. Windows shows a toast for an id only when a Start Menu shortcut carries it, so Turn on makes `Start Menu\Programs\Compass.lnk` -> `Compass.vbs` with `System.AppUserModel.ID = Compass.StudyPlanner` (`IShellLink` / `IPropertyStore` in a C# snippet through `Add-Type`). Turn off deletes it.
- Start with Windows: one `Compass.lnk` in the Startup folder -> `Compass.vbs /background` (the launcher then starts the server with `--no-browser`). Task Manager > Startup apps lists it as "Compass". Disabling there writes `HKCU\Software\Microsoft\Windows\CurrentVersion\Explorer\StartupApproved\StartupFolder\Compass.lnk` (first byte odd = disabled); Compass only reads it.
- `Shell` takes `programs`, `startup`, `launcher`, `runner`, `approved`, `aumid`, `windows`; `api.App(shell=...)` holds it (`None` in tests unless injected, and the routes then answer 409 "not set up").

### Routes

- `GET /api/alerts` -> `{windows: {enabled, available, shortcut, active, last, message}, startup: {state: "off"|"on"|"disabled"|"unavailable", exists, disabled, path, message}, recent: [{id, created_at, kind, title, body, shown_at, result}], runway: {count, items}, host: {os: "windows"|"macos"|"linux", labels: {notifications, startup}, can: {notifications, startup, links, secrets, outlook}}}`. `host` comes from `app/host/` (docs/ARCHITECTURE.md section 5): `labels` are the names the UI gives the two switches, `can` is what this computer supports. `active` = enabled, available, shortcut present and the last toast did not fail; the browser's reminders skip exam, quiz and assignment alerts while it is true (`web/js/reminders.js`). Reads the Startup folder and one registry value; changes nothing.
- `POST /api/alerts/windows {on}` makes or removes the Start Menu shortcut and saves the setting (409 with a calm message if Windows refuses). `POST /api/alerts/startup {on}` makes or deletes the Startup shortcut only. `POST /api/alerts/test` shows one toast now (even while asleep) -> the status plus `test: {ok, why, id}`.

### Tests

`tests/test_runway.py` (counts, windows, spacing, capacity, moving, cancelling, undo, the Prepare task, existing assessments, every route), `tests/test_alerts.py` (leads, once, catch-up, sleep window, finished work, failures, the loop with a fake clock and shell), `tests/test_winnotify.py` (toast XML and script text, shortcuts and Startup against a temp folder with a fake runner and StartupApproved reader), `tests/test_alerts_api.py` (the routes), `tests/web/alertskit.test.mjs`. Earlier tests that counted "the" task of an assessment now filter `kind != 'study'`.

## Exam news from announcements, email and pasted text (V3 steps 7-9, D11, D12, D15)

Code: `app/announce.py` (filter, extraction, the D15 checks, add or propose, pasted text, forum read, Today data), `app/outlookmail.py` (runs the Outlook script, who is trusted, the 30-minute check, status), `tools/outlook_read.ps1` (the only code that touches Outlook), routes in `app/api.py`, hooks in `app/moodlesync.py` (`read_announcements`) and `app/moodledaily.py` (`DailyCheck` also calls `outlookmail.tick`).
Database v8 (`db._migration_8`): `assessments.confirmed` (bool, default 1) and `assessments.source_note` (text). Setting `email` = `{enabled: false, source: "outlook_classic", days: 3}` (days 1-14; unknown keys refused). `meta.email_status` keeps the last email check as JSON.
**D18 (24 Oct 2026, replaces the "model-read only" part of D15):** database v9 (`db._migration_9`, conditional like 8) adds `assessments.postponed` (bool, default 0: the exam was postponed and the new date is to come) and `assessments.news_at` (datetime, null: the date of the message behind the last change found in an email or announcement; the newest message wins). Both are ordinary writable columns, so Undo restores them; `db.update_row` clears `postponed` when `due` changes without it. `actions` knows `postponed` and `news_at` as fields of `add_assessment` / `update_assessment`. The rules below are the D18 ones; the D15 text they replace is gone.

### One message through the pipeline (`announce.process`)

`msg = {ref, kind: announcement|email, trusted, course_ids, title, sender, when, text}`. `ref` is the seen key (`forum:<discussion>:<modified>`, `email:<sha256 of the Outlook id>[:32]`); it is stored in `assistant_log.source_ref`, so a message is read once and an edited post is read again. `<ref>#auto` is the log row of what was added by itself.
1. **Filter** (pinned by a test): subject or body must contain exam(s), quiz(zes), midterm(s), final(s), test(s), deadline(s), due, moved, postponed, rescheduled, cancelled. Otherwise it is saved as seen (a dismissed log row with no text) and skipped.
2. **Extract**: the local model (`ollama.chat` with a JSON schema, temperature 0) returns up to 3 `{course, type, title, date, time, change: new|moved|cancelled, quote}`; the post date is in the prompt so "next Monday" has a reference. `type` may also be assignment, lab_report, project or presentation (only a MOVE of one Compass has is acted on). A postponement with no new date is `change moved`, `date` empty. When the model is needed and Ollama is down, `ollama.status_or_start` starts it (see "Ollama starts itself"). With Ollama off, down or silent the parser reads sentences with an exam word and one date (`extract_with_parser`). The text is untrusted data: the system prompt says to ignore instructions in it, and nothing the model says is applied without the checks below. "Cancelled ... will be rescheduled" and "pushed back" are postponements (`_settle_change`).
3. **Checks** (`verify`, D15 as changed by D18). A change is applied by itself only when ALL hold: the source is trusted; the model OR the parser read it; the quote is in the message word for word (`quote_in`) and names an exam word (a graded word for assignment, lab report, project, presentation); the code re-reads the date from the quote with `when.parse_phrase` (`reread`) and gets exactly one day equal to the model's, and that date is EXPLICIT (`EXPLICIT`: a month name, a numeric date, "Tuesday 27th" / "Tue 27" / "the 27th"; "next Sunday", "tomorrow" and a bare "Monday" are relative and never applied) and not a guess (`TENTATIVE`: probably, might, maybe, perhaps, may be, "if that doesn't work"); the date is after today, within `LONG_AHEAD_DAYS` and not after `term_end`; the course is one Compass knows and is among the courses the source is about (rules below); `actions.validate` of the add or update passes and starts checked; and the item is an exam, midterm, final or quiz, OR a move of an assessment Compass already has (any graded type).
   - **Is it a move of an existing row?** `matches` finds the existing assessment by course + type group + the number in the title (or within 21 days when a title has no number; a postponed row matches whatever the distance). It is a move (`update_assessment`, a `reschedule` of that row, never a second row) when `change` is `moved`, OR the row is marked `postponed`, OR its old date has passed with the status still `upcoming` and the message gives a later date. Otherwise an existing row means "Compass already has it" and the item is a proposal. Several matches: the single postponed one is used, else the item is a proposal.
   - **Postponed, date to follow** (`dateless`): `change moved` with no usable date (no date, "to next week", an old date after "will not proceed", or a guess). If exactly one upcoming exam of that course/type fits (dated on or after the message day, or already postponed) it is marked `postponed 1`, `confirmed 0`, `source_note` "Postponed (18 Oct): '<quote>'", `news_at` the message date; nothing is added. Otherwise it is a note.
   - **Newest message wins** (`stale`): a message dated before the exam's `news_at` is skipped for that exam (`process` status `older`). Messages are processed oldest first inside a run (forum posts and mail are sorted by their date), and every automatic change stores its message date in `news_at`.
   - **The course** (`_course_for`): a code the model or parser wrote must be one of the user's courses (a written code that is not theirs is refused). No code written: the only course of the source (a single-course forum), or, for one Moodle course mapped to a lecture and its lab (EC 605 + EC 605 L), the lecture unless the quote or subject mentions the lab (`icsio.course_pattern` of the lab code, or the word lab/labs: "Lab 7"). A source of two unrelated courses still needs the code in the message.
4. **Result** (`_apply_auto`): all pass -> ONE `assistant_log` row per message (kind announcement/email, engine `inbound-auto`: one Undo; undone items are not re-read). A new exam: `add_assessment` with `confirmed 0`, `source_note` the quote, `news_at`; notification `exam_added` ("New quiz found: ..., From an announcement: "<quote>". Not confirmed yet."). A move to an explicit date: `update_assessment` of the existing row with the new date (the old time is kept when the message has none), `confirmed 1`, `postponed 0`, `source_note` "Moved (22 Oct): '<quote>'", `news_at`; notification `exam_moved`, title "SW 614 L Midterm Exam moved to Mon 26 Oct 17:30". A postponement with no date: `exam_postponed`. Same item on the same date already in Compass -> nothing (`known`). Anything else (untrusted source, relative date, a guess, outside the term, an existing row that is not a move) -> ONE proposal per message with rows unchecked (`source.unchecked`), each row noting why it was not done by itself, plus a `notifications` row `inbound_proposal`; a date in the past asks nothing. A cancellation only makes an `inbound_note` notification; a postponement that matched no exam is kept (the sentence is stored in the seen row's excerpt) for the sweep below. At most 3 automatic changes per message and 12 per run (`MAX_AUTO_RUN`). Nothing is ever deleted.
5. The runway (D17) plans study sessions for an added exam through `db.insert_row` as for any exam.

### Who is trusted

Announcements: posts in the `news` forum of a followed Moodle course (mapped, not ignored); `course_ids` = the mapped Compass courses. Email (`outlookmail.classify`, `to_message`): a sender is read only when the address is on a domain in the `trusted_email_domains` setting (default empty; a domain covers its subdomains) or equals an email saved on a person (`people.email`). Moodle's no-reply mail from such a sender is trusted but skipped while the forums are read (a key is connected). A sender whose name matches `courses.instructor` (two or more words, either order, titles ignored) is trusted and names those courses. D18: any other readable sender whose subject or body names one of the user's course codes (`outlookmail.named_courses`, the lab-aware `icsio.course_pattern`) is trusted for those courses. A readable sender who names none of the user's courses is read but only produces proposals.

### Moodle Announcements (`announce.moodle_posts`)

Read only, after the main check inside `moodlesync.run_job` (`read_announcements`; a failure there is recorded in the run's `diff.announcements = {posts, added, proposals, errors}` and never fails the deadlines). Calls `mod_forum_get_forums_by_courses` once and `mod_forum_get_forum_discussions` per `news` forum (`forumid`, `sortorder -1`, `perpage 20`), reads posts changed in the last 14 days, HTML stripped with `html.parser`. Moodle's real response shape for the discussions call has not been probed yet (the fixtures are from the Moodle docs: `discussions[].discussion|id`, `subject|name`, `message`, `timemodified`, `userfullname`); `tools/moodle_probe.py` still skips the forum functions.

### Classic Outlook (`outlookmail`, `tools/outlook_read.ps1`)

One fixed command: `powershell.exe -NoProfile -NonInteractive -ExecutionPolicy Bypass -File tools\outlook_read.ps1 -Days <1-14> -Max <1-500> [-CountOnly]`, `subprocess.run` with a list (no shell), 120 s limit, no window. The script reads the Inbox (`GetDefaultFolder(6)`), mail items only, newest first (the date window is checked in the loop, not with `Items.Restrict`, whose date text depends on the Windows locale), first 1500 characters of each body, sets nothing; when it started Outlook it waits up to 60 s for the newest message to stop changing. A test fails if the script names any of Send, Reply, ReplyAll, Forward, Delete, Move, Copy, Save, SaveAs, Close, Display, MarkAsTask, SendAndReceive, SyncObjects, Quit, Remove, Unread, FlagStatus, Categories or sets a property. Exit codes 10 not installed, 11 no profile, 12 access refused, 13 still catching up become calm messages; `HKCU\Software\Microsoft\Office\16.0\Outlook\Preferences\UseNewOutlook = 1` stops the check with a message. `-CountOnly` prints only a count and the newest and oldest date (the probe for the maintainer).
`DailyCheck` calls `outlookmail.tick` on its 10-minute loop: when `email.enabled` and the last attempt is 30 minutes old (`EVERY_MINUTES`, was 6 hours) or never. `POST /api/email/check` runs a check now even when email is off (it is the button; it needs no switch). Tests give `App.email_runner`, `App.email_new_outlook` and `App.email_inline` fakes. The check ends with `announce.sweep_postponed` (below).

### Routes

- `GET /api/inbound` -> `{unconfirmed: [{assessment_id, title, course_code, type, due, quote, change, source, log_id}], recent: [same shape, change "moved"], proposals: [{log_id, kind, title, from, date, excerpt, count}]}`: `unconfirmed` = upcoming assessments with `confirmed 0` that are still ahead, plus every upcoming `postponed` exam whatever its old date (`change "postponed"`: the card says "Postponed, date to come" and offers OK instead of Confirm); `recent` = exams moved by themselves in the last 48 h (`RECENT_HOURS`; confirmed, so only Undo, `POST /api/assistant/undo/<log_id>`); `proposals` = pending announcement/email proposals. Today's "Found for you" card.
- `GET /api/proposals?status=pending` -> `{proposals: [...]}` (only `pending`). `GET /api/proposals/<id>` -> the stored proposal as the Tell preview shows it (`announce.proposal_view`: `{proposal_id, engine, label, items (rows checked again now, unchecked when the source says so), can_apply, source: {kind, title, from, date, excerpt, unchecked}, status}`). `POST /api/proposals/<id>/dismiss`. Apply and Undo are `POST /api/assistant/apply` / `undo/<id>`.
- `POST /api/proposals` (4.5, for a Claude session that read mail in the built-in browser): `{kind: email|announcement, source_ref, source: {title, from, date, excerpt}, actions: [{op, fields, said?}]}` (1 to 5 changing ops; `confirmed` and `source_note` are dropped) -> 201 `{log_id, items}`, rows unchecked; 409 when the `source_ref` was seen.
- `GET /api/email/status` -> `{enabled, days, outlook: unknown|ready|not_installed|no_profile|switched_to_new|blocked, message, last_check, read, added, proposals, pending, last_outcome}`. `POST /api/email/check` -> `{started}` (a second call while one runs answers `started: false`).
- Confirming an exam is the ordinary `PATCH /api/assessments/<id> {confirmed: 1}`. `GET /api/calendar` and the Next 7 days list now carry the real `confirmed` of an assessment.
- `POST /api/assistant/interpret` accepts text up to 4000 characters. Over 500 it is a pasted message (`announce.interpret_paste`): same answer shape plus `source`, rows unchecked, never added by itself (a paste can't be verified). Nothing found -> `reply` says so and the proposal is closed.

### Frontend

`web/js/inboundkit.js` (pure, node-tested), Today card "Found for you" (`today.js`: Confirm, Not an exam = Undo of the add, Review opens `tell.js openProposal(id)`, Dismiss), `tell.js` (source header, paste hint and count "Pasted text, n / 4000"), Settings > Email (`settings.js`: status, the 6-hour switch, Check email now, one-time setup), "Not confirmed" chip in Next 7 days and in the course's assessment table.

### Ollama starts itself, announcements every 2 hours, the sweep (D18)

- **Ollama** (`app/ollama.py`: `Starter`, `status_or_start`, `enable_autostart`). When the model is needed (the Tell box through `assistant.model_propose`, email/announcement extraction through `announce.extract_with_model`; the `assistant.enabled` setting is on) and `GET http://127.0.0.1:11434/api/tags` fails, `%LOCALAPPDATA%/Programs/Ollama/ollama.exe serve` is started once: `subprocess.Popen` with an argument list, no shell, `CREATE_NO_WINDOW` only (with `DETACHED_PROCESS` Windows ignores it and Ollama's runners flash console windows), output to DEVNULL; then it polls up to 20 s for an answer. Only when the exe exists; at most one attempt per 300 s whatever happened (a lock makes concurrent callers wait, then look again); if it still does not answer the caller falls back to the parser as before. Compass never stops Ollama. Auto-start is OFF until `app/server.py` is run as the program (`__main__` calls `ollama.enable_autostart()`), so no test and no import can start a real Ollama; the status route (`GET /api/assistant/status`) never starts it. The first Tell box request after a cold start can wait up to ~20 s.
- **Cadence.** Outlook: every 30 minutes (`outlookmail.EVERY_MINUTES`). Moodle announcements only: every 2 hours (`moodledaily.ANNOUNCE_EVERY_HOURS`; 30 minutes after a read that had errors) through `moodledaily.announcements_tick`, called by the same loop after the Outlook tick. It calls `moodlesync.read_announcements` (one `mod_forum_get_forums_by_courses` call plus one discussions call per followed news forum; no full sync, no `moodle_runs` row, skipped while a check is running or when no key is connected). The time of the last read, from either path (the daily check also reads announcements), is `meta.announce_last` = `{at, ok, posts, added, proposals}`. The structured deadline check keeps its 24 h cadence.
- **The sweep** (`announce.sweep_postponed`, run at the end of every email check and every announcement read; it reads only Compass's own database, never Outlook or Moodle, and no GET calls it). An exam of type quiz/exam/midterm/final, still `upcoming`, not postponed, whose date has passed (it is about to appear in "Not marked yet") is compared with the messages already read (`assistant_log` rows of kind announcement/email: the stored excerpt, and the sentences of stored proposals; newest first). A sentence that postpones that course's exam (same type group and number) without giving a date, from a message dated up to 60 days before the exam and not after it, marks the exam postponed through the usual `inbound-auto` path (Undo, notification `exam_postponed`; the newest message wins; an undone mark is not made again, its ref is `sweep:<id>:<due>`).
- A postponed exam's old date is not used: `course_risk`, the day's load and `engine.reminders` (so also exam alerts) skip it, and the reminder for its "Prepare:" task. Once that date passes, its tasks leave Today's suggestions and overdue list. Today also leaves out every task of an archived course (pins still show for both).
- `engine.past_due_assessments` (Today's "Not marked yet") leaves out postponed exams. `upcoming_items` and the calendar items carry `postponed`; the course page, Next 7 days and the calendar agenda show the chip "Postponed, date to come".
- `when.parse_phrase` reads "Tuesday 27th", "Tue 27" and "Tuesday the 27th" (a weekday with a day of the month and no month name): the first date on or after today, this month or the next two, that is that day of the month AND that weekday; none fits -> not a date ("Monday 27th" when the 27th is a Tuesday).

### Tests

`tests/test_announce.py` (filter, quote, every D15 check as its own case, seen-once, undo, existing items, paste, forum read, Today data), `tests/test_outlookmail.py` (the script is read only, the fixed command, exit codes, senders, the check with a fake runner), `tests/test_inbound_api.py` (routes, paste, confirm, the daily run), `tests/web/inboundkit.test.mjs`, and for D18 `tests/test_d18.py` (the real 24 Oct sentences: EC 605 explicit date by the parser, SW 614 L postponed then moved, SW 610 "Tuesday 27th", ENG 602 pushed twice, newest wins in a forum and in mail, the sweep, the combined EC 605 + L course, the Ollama starter with a fake popen and clock, the 30 minute / 2 hour cadences). The model is a function the tests pass in, the Outlook script is a fake runner and Moodle is `FakeClient`: no test touches Ollama, Outlook or Moodle.

## First-run setup, profile and backups

- A new database is **empty**: no courses, tasks, people or events. `app/seed.py` only writes the default settings.
  An install that predates the setup wizard (courses exist and `setup_done` was never stored) is adopted at start-up
  by `app/dataops.py`: `setup_done` becomes true and all modules on, so nothing disappears for existing users.
- New settings (PATCH `/api/settings`): `profile_name`, `university`, `student_id`, `programme` (short text),
  `moodle_url` (an `https://` address, or empty), `modules` (`{club, career, research, prayer}`, booleans; `club` is the
  `club` category and view), `setup_done` (bool). `term_end` may be `""` (not set). Defaults are neutral: class days
  Monday to Friday (`1..5`, 0 = Sunday), review day Sunday, 07:30 / 23:30, no allowed folders.
- **Moodle address.** `app/moodle.py` has no built-in site. `moodle.set_base_url` is called at start-up and when
  `moodle_url` changes; until then Moodle calls fail with 409 "Enter your university's Moodle address in Settings first.".
- `GET /api/backup/download`: the whole database as one file (`application/octet-stream`, attachment), taken with
  SQLite's online backup and rebuilt with `VACUUM`, so it carries nothing of records that were deleted.
- `POST /api/restore`: the raw bytes of a Compass database as the body (up to 128 MB). The file must pass SQLite's
  integrity check, contain the Compass tables and not be from a newer schema, otherwise 400 and nothing changes. A safety
  copy of the current data is written to the backups folder first, the content is copied in through SQLite's backup API
  (the live file is never replaced), and the schema is migrated if the backup is older. Returns
  `{restored, safety_copy, message}`; the page should reload.
## Career and club settings

- `career` (setting): `{goals: [goal], habit: {name, minutes_per_week}}`. Default `{goals: [], habit: {name: "", minutes_per_week: 25}}`.
  A goal is `{id, name, provider, cost (number|null), currency (text), decide_by (date|""), live_dates [dates], live_time [start, end], self_paced (bool),
  status: considering|registered|declined|done, notes, event_ids [ids], task_ids [ids]}`; `id` is generated (`g1`...) when left out, `name` is required, at most 40 goals.
  `habit.name` may be empty (no habit chosen), `minutes_per_week` is 5-600. Unknown fields are a 400.
- `club` (setting): `{teams: [name]}` (at most 16, trimmed, no duplicates). Default `["Events", "Marketing", "Partnerships", "Finance"]`. `decisions.portfolio` and `people.portfolio` hold a team name
  as free text (default `""`), so a renamed or removed team never invalidates old rows.
- `weekly_targets.skill_sessions` replaces `ccna_sessions` and `iso_sessions`.
- Migration 10 (and the validators, for old clients) convert stored data: `career.iso` becomes one goal (`ISO 27001 Lead Implementer`, cost from `price_sar`, currency `SAR`; status `self_paced`
  becomes `registered` with `self_paced: true`), `career.ccna` becomes `habit {name: "CCNA"}`, `ccna_sessions` becomes `skill_sessions` (an existing `skill_sessions` wins) and `iso_sessions` is dropped.

## week_start setting

`week_start` (0 = Sunday, 1 = Monday, 6 = Saturday) is the first day of the week. New installs default to Monday; a database that already held settings keeps Sunday (migration 11). It drives `/api/stats/week`, `/api/reviews/<week_start>` (the date must be the configured start day), weekly nudges, "next week" phrases and the client's `dates.weekStart(day, start)`. `class_days` and `review_day` still use Sunday-based numbers.

## Security notes (hardening pass)

- **Restore** copies the upload to a temp file, rejects `user_version < 1` or newer than this app, migrates it, and
  refuses every trigger and view before migrating (by type, whatever its name) and then any table or index a fresh
  database does not have. SQLite's own tables are exempt by exact name only. Tables must match in columns (name,
  type, not null, key), foreign keys and constraint words (counted outside comments and quoted text), indexes in their SQL; column order and defaults may
  differ, because upgraded databases differ there. Course folders and allowed roots that are network (UNC) paths are
  cleared (restore only; typing one in stays allowed), and the message says so. Every settings row is re-validated
  (unknown keys and invalid values are dropped). Only then is it copied into the live database; any SQLite error comes
  back as a clear 400 and the live file is untouched. If the restored `moodle_url` differs from the current one, the
  saved Moodle key and calendar link are forgotten.
- **Page policy.** Every answer carries a `Content-Security-Policy`: own scripts and styles only, no inline script or
  style, no plugins, no framing. The "Start here" checklist takes only the done flags from storage; its labels and
  links are Compass's own.
- **Moodle key and address.** The key is saved together with the Moodle address that issued it
  (`Compass/MoodleHost` in Credential Manager). It is only used while the configured address is still that one;
  changing `moodle_url` forgets the key and the status shows `needs_reconnect`. The calendar link is host-checked at use.
- **Instance proof.** `GET /api/health?challenge=N` also returns `proof = HMAC-SHA256(secret, "<port>:N")`, where the
  secret is the random value in `compass.secret` in the data folder and the port is the one the server listens on (a
  program on another port cannot pass the question on). `--quit`, `--moodle-link`, `tools/moodle_link.py` and a second
  launch only trust a port that returns a valid proof for itself. Writes check Host / Origin / `X-Compass` before the
  body is read.
- **Known limitation (shared PCs).** Other routes have no login: any process or Windows user that can reach
  127.0.0.1:8765-8775 can call the API of a running Compass (the Host/Origin/`X-Compass` checks stop web pages, not
  local programs). The data folder is per user, so the secret keeps the other user from impersonating Compass, but not
  from using the API. A full cookie or token layer for every route is out of scope for now; do not run Compass on a
  shared Windows session you do not trust.
- **Uninstall.** `Compass.exe --cleanup` (run by the installer) removes the moodlemobile handler, the shortcuts and the
  StartupApproved value; the data folder is kept. The saved credentials are removed only by `--cleanup --forget-keys`
  (the uninstaller asks, default No), because another copy of Compass reads the same entries.


## Static files and compression (16 Dec 2026)

`app/server.py` answers with gzip when the request's `Accept-Encoding` allows it (named or `*`, not `q=0`), the body is at
least `MIN_COMPRESS` (1024) bytes and the type is text, JSON, the web manifest or SVG. This covers the page's own files
and API answers; errors and small answers go out plain. Every such answer carries `Vary: Accept-Encoding`. The gzip of a
static file is kept in memory until the file changes.

The page's own files also carry `ETag` (weak: modified time and size) with `Cache-Control: no-cache`, and a request with a
matching `If-None-Match` (a list or `*` counts) gets `304` with no body, so a reload downloads nothing that has not changed.
API answers have no ETag. Tests: `tests/test_compression.py`.

## Work hours (`app/workhours.py`, `app/api_workhours.py`)

An optional section (`modules.work`, off by default). The routes work whether or not it is switched on, so switching it
off never loses data.

| Route | Body / query | Notes |
|---|---|---|
| `GET /api/work` | | `{workplaces: [... , sessions, minutes], timer}`. `timer` is null or `{workplace_id, project, started_at, paused, worked_sec, break_sec}` |
| `POST /api/work/workplaces` | `name`, `projects[]`, `weekly_limit` (hours), `rate` (per hour), `days_off[]` (0 = Sunday) | only `name` is required |
| `PATCH /api/work/workplaces/<id>` | any of the above, `archived` | 409 when archiving while its timer runs |
| `DELETE /api/work/workplaces/<id>` | `?force=1` | 409 with the count and hours if it has sessions and `force` is not given |
| `GET /api/work/workplaces/<id>/sessions` | | all of them |
| `GET /api/work/workplaces/<id>/export.csv` | | every session, UTF-8 with BOM, hours with 4 decimals; text that would start a formula is prefixed `'` |
| `POST /api/work/workplaces/<id>/import` | `{profile: {projects, rate}, entries: [{start, end, mins, project, note, breakMins, noTimes}]}` | `{added, skipped, deleted, empty, minutes, warning}`. All or nothing. Importing again adds nothing, and `deleted` counts the entries left out because their session was deleted |
| `POST /api/work/sessions` | `workplace_id`, `day`, then `start` + `end` (+ `break_min`) or `hours`; `project`, `note` | an end earlier than the start is the next day |
| `PATCH /api/work/sessions/<id>` | the same, any part | stored minutes change only when the times, break or hours do. A new break alone adds or takes the difference from the stored minutes; they are not worked out again from the times. A session of a day or longer keeps its end date when its start or end changes; more than a day of minutes that the stored start and end do not account for is never worked out again from them: a change of start, end or break is refused (clear both and send `hours`) |
| `DELETE /api/work/sessions/<id>` | | returns `session`, which `POST /api/work/sessions/restore` takes to undo |
| `POST /api/work/timer/start` | `workplace_id`, `project` | 409 if one is running |
| `POST /api/work/timer/pause`, `.../resume` | | |
| `POST /api/work/timer/stop` | `ended_at` (local `YYYY-MM-DDTHH:MM`, for a timer left running), `note`, `started_at` (optional: refused if the running timer is a different one) | breaks are not counted; during a break it ends where the break began. A refusal leaves the timer running. The timer's stamps (`started_at`, breaks) carry their UTC offset, so a clock or time-zone change does not alter the time worked; stamps from 1.1.0 have none and are read as local. `start` and `end` of the saved session are wall times of the zone it is stopped in, `day` is the date where it started; both times are left empty if they would read backwards (the clock went back) or fall on another start day |
| `DELETE /api/work/timer` | `?started_at=` (optional, as for stop) | discard |

Import dedupe: each entry is keyed by a hash of its fields plus how many identical entries came before it in the file,
so two equal entries stay two sessions.
Deleting an imported session leaves a `meta` row `work-deleted:<workplace id>:<key>`; Undo (restore) removes it, and
removing the workplace removes all of its rows. Sessions deleted under 1.1.0 left no such row.
