# Compass architecture: roles, terms, platforms

Status: the roles, terms and platform parts are built; the macOS build has not been run on a Mac. This evolves the existing app: Python standard library, SQLite, vanilla JS, no new runtime dependency, no framework.

# Design

## 1. Principles

- Local first: data stays on the computer, no telemetry, no account. Network calls only for features the user turned on, plus the update check, which can be turned off.
- Nothing belongs to one person, university or term. Courses are data with an end, never defaults.
- **Role** chooses wording, visible pages and setup questions. **Container kind** chooses behaviour. One person can study, teach and run projects at once, so the role never forbids anything.
- The app is releasable after every package.

## 2. Roles

New setting `role`: `student` (default, and what every existing database gets), `instructor`, `other`.

| | student | instructor | other |
|---|---|---|---|
| `courses` page label | Courses | Teaching | Projects |
| Category `academic` label | University | Teaching | Work |
| Pages hidden by preset | none | triage, study | triage, study |
| Container kinds offered first | lecture, lab | teaching, project, area | project, area (no others) |
| Modules suggested | none | research | none |
| Setup steps | welcome, week, courses, timetable, exams, modules, connections | welcome, week, term, teaching, timetable and office hours, modules, connections | welcome, week, projects, routines, modules, connections |

- Route names, category keys and API paths do not change; only labels do. Reason: this needs no data migration.
- `academic` means "main work" internally. Reason: it owns the first lane and highest weight on Today; giving other roles a different category would push their real work into the optional lane.
- New setting `hidden_pages`: list of route names, default `[]`. Role presets write it; the user can change it.
  **Do not add new keys to `modules`** for this: `get_settings` does not merge defaults into a stored `modules` object and `modulesOf` reads a missing key as false, so existing users would lose pages.
- Hideable pages: `triage`, `courses`, `study`, `focus`, `review`. Today, Calendar, Tasks and Settings always show.

## 3. Data model

**`courses` is the container table; its `kind` enum grows.** Enums are checked in code only (no SQL CHECK), so no table rebuild, and every existing `course_id` link keeps working.

| `courses.kind` | Meaning | Behaviour |
|---|---|---|
| `lecture`, `lab` | I take it | everything as today: absences, risk, grades, exams, study runway |
| `teaching` | I teach it | timetable, office hours, exam dates; no absences, risk, runway or "Prepare" tasks |
| `project` | research, client or personal project | tasks and weekly sessions only |
| `area` | ongoing duty (committee, service, household) | same as project, no end expected |

- `code` stays required. For `project` and `area` the form calls it "Short name".
- Constants in `app/engine.py`: `STUDY_KINDS = ("lecture", "lab")`, `TEACHING_KINDS = ("teaching",)`, `WORK_KINDS = ("project", "area")`; helper `is_study(course) -> bool`. Never write `kind != "lab"` to mean lecture.
- **Event kinds** gain `teaching` and `office_hours`. Reason: attendance logic keys on event kinds `lecture`/`lab`, so taught classes never ask "were you absent?" without further changes. `teaching` uses the `lecture` reminder lead.
- **Task kinds** gain `exam_setting` and `grading`.
- `assessments.course_id` stays NOT NULL. Project deadlines are tasks with a `course_id`.
- For a teaching container an assessment is "the date my students sit or submit it": shown in the calendar, countdown and reminders; excluded from risk, runway, overdue and "Not marked yet".
- "Write it" and "Grade it" are **ordinary tasks** with `course_id` and **no `assessment_id`**. Reason: `_follow_assessment` copies the assessment's due date onto linked tasks, and linked tasks leave the overdue list once the exam has passed. Limit: moving the exam does not move them; the UI says so.

**Migration 14**:

- Add `courses.term TEXT NOT NULL DEFAULT ''` (`''` = not tied to a term). Must be conditional on `PRAGMA table_info`, like migrations 8, 9 and 12, because migration 1 builds fresh databases from the live `TABLES`.
- No other table change and no row rewrite. New settings use defaults: `role` "student", `hidden_pages` [], `term_name` "", `term_start` "", `past_terms` []. Each needs a validator, or restore drops it.
- **No new table.** `dataops.REQUIRED_TABLES` comes from `db.TABLES` and is checked before migrating, so a new declared table would make every older backup unrestorable. Anyone adding one later must first freeze that list to the version 1 tables.

**Migration 15** (after 1.0.0):

- `export_keys (kind, row_id, key)`. A calendar export names each record `compass-<kind>-<random key>@compass.local`; row numbers would be given out again after a delete and are the same on every computer. Keys are made at export time and travel with a backup. A new record drops any key left under its number (`db._new_record`, on both insert paths). No trigger: a restored file is refused if it holds code Compass does not create.
- Created by the migration, not declared in `TABLES`, so older backups still pass the check that runs before they are upgraded.
- `events.source_uid TEXT` (NULL): the UID, or `UID#date`, of the weekly class series an `.ics` import made the event from, so the file can be imported again without a second copy. A column, declared in `TABLES` as read-only and added conditionally like migration 14; no index.
- Compass 1.0.0 named records by row number. Those files are still recognised on import (every `@compass.local` UID is). A calendar that already holds such an export shows the same items a second time after importing a newer one.

**Migration 16** (work hours, an optional section, `modules.work`):

- `workplaces` (name, weekly limit in hours, pay rate, days off, project names, archived), `work_sessions` and
  `work_timer` (at most one row). Declared in `TABLES` with `collection=False`: the rules live in `app/workhours.py` and
  generic CRUD would skip them. `dataops.REQUIRED_TABLES` is now the written-out version 1 list, so older backups still
  restore.
- A session's `minutes` is the stored truth and `day` is the calendar day it started (not the logical day Today uses).
  `project` is the name, not a link. `start` and `end` are NULL when only the hours were given.
- A workplace with sessions is only deleted when asked a second time (`?force=1`); archiving keeps the hours.

## 4. Terms

- `settings.term_end` stays the live end date (about 15 call sites read it). `term_name` and `term_start` describe the current term. `past_terms` is history: `[{name, start, end, closed_at}]`, newest first, at most 60.
- Terms are optional. Role `other` is never asked, and empty `term_end` means nothing is capped (as today).
- **Rollover** archives; it never deletes. Order, in one transaction after a backup that is not pruned:
  1. Every weekly event of a container being archived: `repeat_until = min(existing, old_end)`, but never before its own start date. **This must come first**: events with no `repeat_until` follow `term_end`, so a new `term_end` would bring last term's classes back to life, and although planner, calendar, capacity and reminders now skip archived courses, restoring one must not restart its old classes.
  2. Set `term` to the old term's name and `archived = 1` on those containers.
  3. Set `ignored = 1` on Moodle mappings whose courses are all archived, else `mapping_needed` keeps asking about them.
  4. Append to `past_terms`, then set `term_name`, `term_start`, `term_end`.
- Archived by default: `lecture`, `lab`, `teaching`. Kept by default: `project`, `area`. The user can flip each one.
- Weekly events without a container (gym, meetings) carry on, unless ticked to end with the old term.
- Course codes may repeat between terms: matching already looks only at courses that are not archived.
- Flashcard decks have no term and are left alone.
- Undo is restoring the backup made at the start; one course can also be unarchived by hand.
- Prompt: a Today card from 7 days after `term_end`, dismissible for 14 days. Never automatic.

## 5. Platform layer

Package **`app/host/`**. Not `app/platform/`: `python app/server.py` puts `app/` first on `sys.path`, which would shadow the standard `platform` module. It is a facade: `winnotify`, `wincred`, `linkhandler` and `instance` stay where they are, because tests patch them there. Selection is a static `if sys.platform == ...: from app.host import windows as _impl`, so PyInstaller finds it.

```python
# app/host/__init__.py
OS: str                                     # "windows" | "macos" | "linux"
def make_shell() -> Shell                   # the winnotify.Shell interface: available, unavailable_reason(),
                                            # create/remove_start_menu(), start_menu_exists(), create/remove_startup(),
                                            # startup_state() -> {state, exists, disabled, path, message},
                                            # toast(title, body, url) -> (ok, why)
ShellError, SecretError, HandlerError       # aliases of the current classes on Windows
secrets                                     # .available() .read(target) .write(target, secret, user_name) .delete(target)
links                                       # .available() .status() .register() .unregister()
def acquire_instance() -> object            # .owned: bool, .release()
def open_browser(url: str) -> bool
def open_file(path: str) -> None            # raises OSError
def tell_user(title: str, text: str) -> None    # a message when there is no page to show; never raises
def labels() -> dict                        # {"notifications": "Windows notifications", "startup": "Start with Windows"}
def capabilities() -> dict                  # {"notifications","startup","links","secrets","outlook"} -> bool
```

| Concern | Today | Windows | macOS | Linux |
|---|---|---|---|---|
| Data folder | `paths.py` | `%LOCALAPPDATA%\Compass` | `~/Library/Application Support/Compass` | `~/.compass` |
| Notifications | `winnotify.Shell.toast` | unchanged | `osascript` | not available |
| Start at login | `Shell.create_startup` | Startup shortcut | LaunchAgent plist | not available |
| Link handler | `linkhandler` | registry | declared in the app's Info.plist | paste the link |
| Secrets | `wincred` via `moodle.py` | Credential Manager | file, mode 0600 | file, mode 0600 (from M) |
| Single instance | `instance.acquire` | named mutex | `fcntl.flock` | `fcntl.flock` (from M) |
| Open a file | `files.open_path` | `os.startfile` | `open` | `xdg-open` |
| Open browser | `webbrowser` in `server.py` | unchanged | `webbrowser` | `webbrowser` |
| Uninstall | `cleanup.py` | unchanged | `--cleanup` removes the plist (`--forget-keys`: secrets too) | same |
| Outlook reading, Ollama path | `outlookmail`, `ollama` | unchanged | reported as not available | same |

- The existing `~/.compass` rule (keep using it if data is there) and `COMPASS_HOME` apply on every OS.
- The setting key `windows_notifications` and routes `/api/alerts/windows|startup` keep their names; only labels vary.
- No tray icon: it needs a third-party library or much native code. "Quit Compass" in the sidebar stays the way out.

### macOS specifics

- **Two executables in one `Compass.app`.** `Compass` is a short-lived launcher built with `argv_emulation=True`; `CompassServer` is the server. Reason: argv emulation only delivers the event that *opens* an app. A long-running server has no Apple event loop, so later double-clicks and `moodlemobile://` links would be lost.
- Launcher: a link argument goes to `compass_main.moodle_link(link)`; otherwise find a running Compass, or start `CompassServer --background` detached (`start_new_session=True`), wait for it, open the browser, exit.
- Info.plist: `CFBundleExecutable=Compass`, `CFBundleIdentifier=io.github.ibrahim-daoud.compass`, `CFBundleURLTypes` for `moodlemobile`, `LSUIElement=true` (no Dock icon that seems frozen).
- LaunchAgent: `~/Library/LaunchAgents/io.github.ibrahim-daoud.compass.plist`, `RunAtLoad` only, runs `CompassServer --background`. Write or delete the file; do not call `launchctl` (it takes effect at next login). Refuse, with "Move Compass to Applications first", when the app path contains `/AppTranslocation/` or starts with `/Volumes/`.
- Notifications: `osascript` with title and body passed as arguments (`on run argv`), never put into the script text. A click does not open Compass, and macOS may show them under Script Editor.
- Secrets in a 0600 file in the data folder, never in the database or a backup. Reason: the `security` tool can expose secrets in process arguments, and Keychain prompts again after each unsigned update.
- Builds: `macos-15` (Apple silicon) and `macos-15-intel`, one `.dmg` each. PyInstaller cannot cross-build.
- **Unsigned consequences:** the first launch is blocked. The user must go to System Settings > Privacy & Security > Open Anyway. Removing that needs a paid Apple Developer account, signing and notarisation.

| A GitHub runner can prove | Needs a person with a Mac |
|---|---|
| tests pass, app builds, opens, `/api/health` answers | the Gatekeeper steps for a downloaded copy |
| second open does not start a second server | a notification is visible, and permission wording |
| `open moodlemobile://...` reaches the launcher (test link) | start at login after a real login |
| plist is valid (`plutil -lint`), 0600 mode, dmg mounts | Moodle sign-in from Safari, look and feel |

## 6. Data safety, upgrades, moving computers

- A `.db` backup is already portable across OSes. "Move to another computer" is: download backup, install, restore.
- After a restore, machine-bound things are reset or flagged: notifications go off unless this machine is set up for them; folder links are kept and shown as "not on this computer"; Moodle asks to connect again (keys are never in a backup).
- Readable export: one zip with a JSON file per table plus settings. Export only; the `.db` file is the import format.
- Pre-upgrade and pre-rollover copies get their own file prefix. Reason: `compass-*.db` keeps only 14 and one is made at every start, so the copy that matters is pruned within days.
- A database newer than the app must show a message (`host.tell_user`), not fail silently in a windowed build.
- Migrations: append only, each in its own transaction, tested from a stored schema 12 fixture.

## 7. Accessibility, phone width, time

- Every control reachable by keyboard with a visible focus ring; dialogs trap and return focus; status never by colour alone; text contrast 4.5:1 in both themes; reduced motion respected.
- Layout works at 360 px wide with no sideways scrolling and 44 px touch targets. This means a narrow window: the server listens on 127.0.0.1 only, so a phone cannot open it, and that does not change here.
- Times are naive local wall time through `app/localtime.py`. New code never calls `datetime.now()` or `toISOString()`.
