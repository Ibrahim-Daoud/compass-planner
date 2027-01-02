# Compass

Compass is a calm, local-first study and time planner for students. It helps you see what matters today, keep track of
courses, deadlines and absences, and plan your week without overbooking yourself. It works offline, and your data stays
on your computer.

![Compass: the Today page with two exams ahead, the study plan and the day's schedule](docs/screenshot.jpg)

## Install

**Windows:** [download the latest release](https://github.com/Ibrahim-Daoud/compass-planner/releases/latest), then:

1. Under **Assets** on that page, click `Compass-Setup-x.y.z.exe`. You do not need a GitHub account. The other files
   there ("Source code") are not needed.
2. Optional: check the download. In PowerShell, `Get-FileHash .\Compass-Setup-x.y.z.exe -Algorithm SHA256` should
   print the value in the `.sha256` file next to it.
3. Open the downloaded file. Windows SmartScreen may warn that the app is from an unknown publisher, because the installer is not
   signed. Choose **More info**, then **Run anyway**. The default install is per user and needs no administrator
   rights.
4. Open **Compass** from the Start menu. It starts in the background and opens in your browser.

Compass needs Windows 10 or 11 and a current browser.

Closing the browser tab does not close Compass: open **Compass** from the Start menu again to get the page back. To
close it completely, click **Quit Compass** in the sidebar.

**Mac (beta, not yet tried by a person on a real Mac):** from the same page, take the `.dmg` ending in `arm64` for Apple
silicon or `x64` for an Intel Mac. Open it and drag Compass to Applications. The app is not signed, so the first launch
is blocked: open System Settings > Privacy & Security and press **Open Anyway**. Your data is in
`~/Library/Application Support/Compass`.

## First steps

The first time you open Compass, a short setup asks what it needs to plan for you. It begins with **What will you use
Compass for?** (Studying, Teaching or Something else), which sets the wording, the pages shown and the steps that
follow. A student is asked for:

1. Your name, university and programme.
2. Your week: when it starts, class days, wake and sleep times, and the first and last day of term.
3. Your courses (or import a calendar file, .ics).
4. Your timetable: the days and times each class meets.
5. Your midterm and final dates, as far as you know them.
6. Which extra pages you want (club, career, research, prayer times, work hours).
7. Optional connections: your Moodle address, Windows notifications, start with Windows.

If you teach, setup asks for the term and the courses you teach (or import your teaching timetable, .ics), and skips
exam dates. For something else, it asks for your projects and weekly routines instead of courses and exams.

Every step can be skipped, and you can run it again from Settings under General. After that, open **Today** each morning:
it counts down to your exams, lays out study sessions before them and suggests at most three priorities.

For students and instructors: when a term is over, **Start a new term** in Settings under General sets up the next
one. Today also offers it from a week after the last day of term.

## What it does

- **Today planner.** At most three priorities a day (academic first, then a commitment, then something optional). It
  never plans more than a set share of your free time, keeps buffers around classes, and pauses optional work on heavy
  days.
- **Calendar.** Classes, exams and your own events, with weekly recurrence, one-day changes, and .ics import and export.
- **Courses.** Lecture times, absences against the limit, grades and standing, deadlines, and email drafts to
  instructors that you copy and send yourself.
- **Moodle sync.** Reads deadlines and grades from any Moodle site that allows the mobile web service. It is read
  only: Compass never writes to Moodle, and what it adds on your side can be undone.
- **Tell Compass.** An optional assistant for typing or dictating a change ("move the lab report to Friday"). It runs
  on a local model through [Ollama](https://ollama.com) on your own computer. Nothing is sent to a cloud service.
- **Windows notifications** for exams and new deadlines, and an option to start with Windows. Both are off until you
  turn them on.
- **Study tools.** Flashcards, study guides and a focus timer.
- **Weekly review** with a few short questions.
- **Optional sections** you can switch on in Settings: a club board for decisions and people, career goals, research
  work, prayer times, and work hours.
- **Work hours** (optional). Add each job or role with its own projects and, if you like, a weekly hour limit, a pay
  rate and the days you do not work there. Time it with a start and break timer or type past sessions in. See the week
  against the limit, a monthly timesheet you can copy into a spreadsheet, and download a CSV file. Limits and days off
  only warn: no hours are refused or dropped.
- **Backups.** A copy is saved on every start (the newest 14 are kept). If the data file is found to be damaged, the
  copy is named `damaged-…`, the good copies are kept and Compass tells you. A copy of a file with nothing in it is named
  `empty-…` and never pushes a good copy out. You can also download a backup file and restore
  from one in Settings.
- **New term.** Settings > General > Start a new term archives the courses you pick, sets the new dates and lists past
  terms. Nothing is deleted, and a `before-term` backup is saved first (the newest 5 are kept).

## Where your data lives

Everything is in `%LOCALAPPDATA%\Compass`:

- `compass.db`: your data (a single SQLite file)
- `backups\`: automatic and manual backups
- `compass.log`: a log file, for troubleshooting

Compass does not use any online storage. Keep `compass.db` out of OneDrive and similar sync tools, because syncing a
database that is open can damage it. Use the backups for safekeeping instead.

## Moving to another computer

1. On the old computer, open **Settings > Data** and click **Download backup**. Copy that file to the new computer.
2. Install Compass on the new computer and open it. On the first screen, choose **Restore a backup**, pick the file and
   click **Restore**, then **Reload Compass**.
3. Set up again what belongs to the computer and not to the backup: connect Moodle under **Settings > Moodle** (saved
   sign-in keys are not in a backup), turn **Start with Windows** on under **Settings > Alerts** if you want it, and
   check any course folders, which still name places on the old computer.

## Updating, and going back

To update on Windows, run the newer installer over the old one. It closes a running Compass first, and your data is
kept. On a Mac, quit Compass and drag the newer one over the old one in Applications.

Before a newer version changes your data for the first time, it saves a copy as
`backups\before-upgrade-<date>-<time>.db` (the newest 5 are kept). An older Compass cannot open data that a newer one
has upgraded. To go back to the version you had:

1. Close Compass (**Quit Compass** in the sidebar).
2. Uninstall it (your data is kept; see **Uninstall** below for what is removed) and install the older version from the
   [releases page](https://github.com/Ibrahim-Daoud/compass-planner/releases).
3. Open `%LOCALAPPDATA%\Compass`. Move `compass.db` somewhere else, together with `compass.db-wal` and
   `compass.db-shm` if they are there. Keep them until you are sure you do not need them.
4. Copy the newest `before-upgrade` file from `backups` into that folder and name the copy `compass.db`.
5. Open Compass. Anything you added after the update is not in that copy.

On a Mac the folder is `~/Library/Application Support/Compass`.

## If Compass says it could not open its data

If the message says the file is damaged, Compass has left it untouched. To go back to the newest copy:

1. Open `%LOCALAPPDATA%\Compass`. Move `compass.db` somewhere else, together with `compass.db-wal` and
   `compass.db-shm` if they are there.
2. Copy the newest file from `backups` whose name does not start with `damaged-` or `empty-` into that folder and name the copy
   `compass.db`.
3. Open Compass. If that copy does not open either, try the one before it.

On a Mac the folder is `~/Library/Application Support/Compass`.

## Uninstall

Use **Apps > Installed apps** in Windows. Your data is kept. To remove it as well, delete the `%LOCALAPPDATA%\Compass`
folder afterwards.

Uninstalling also removes the Start with Windows shortcut and the Moodle sign-in link handler, and asks whether to
remove the saved Moodle keys too (say no if another copy of Compass on this PC uses them). If you install again, turn
Start with Windows on again.

## Privacy

- No accounts and no telemetry. There is no Compass server.
- Network calls: the update check below is on by default and can be switched off; everything else happens only if you turn it on:
  - **Moodle**, to the address you enter, once you connect your account. Your Moodle key is not stored in the database:
    on Windows it is in Credential Manager, and on macOS and Linux it is in a file in the data folder that only your user
    account can read (not encrypted).
  - **Ollama**, on this computer (localhost), if you use Tell Compass.
  - **A daily check for new releases** on GitHub. It asks for the latest version number and nothing else. It starts only after setup is finished or skipped. Turn it off in
    Settings under General.
- The server listens on `127.0.0.1` only, so other computers cannot reach it.
- Compass has no sign-in, so while it is running, any program or other user account on the same computer can connect
  to it and read or change your data: do not use it on a computer you share with people you do not trust.

## Development

```
python -m unittest discover -s tests       # backend tests
node --test tests/web                      # frontend tests (Node 22, no packages)
python app/server.py --no-browser --port 8777 --db %TEMP%\compass-dev\dev.db
```

The backend is Python 3 standard library plus SQLite. The frontend is vanilla JavaScript with no build step.

- `docs/API-NOTES.md` covers the API.
- `docs/FRONTEND.md` covers the frontend conventions.
- `docs/PACKAGING.md` covers building the installer and making a release.

## License

MIT. See `LICENSE`.
