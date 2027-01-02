# Packaging and releases

Compass ships as a Windows installer, `Compass-Setup-<version>.exe`: a PyInstaller one-folder build (windowed, no
console) wrapped by Inno Setup 6. The default install is per user, in `%LOCALAPPDATA%\Programs\Compass`, with no
administrator prompt (the setup dialog lets people pick all users instead). There is also a macOS disk image,
in beta: see [macOS (beta)](#macos-beta). Everything up to that section is about Windows.

## Where things live

- Program files: the install folder (read-only resources `web/` and `tools/` sit in its `_internal` folder).
- Your data: `%LOCALAPPDATA%\Compass` (`compass.db`, `backups\`, `compass.log`, `compass.port`). Uninstalling never
  deletes it. Anyone who already has `~/.compass/compass.db` keeps using that folder; nothing is moved.
- If Compass cannot start after a double-click (no free port, a first copy that never answers, or data it cannot
  open) it says why in a message box. A start at sign-in (`--background`) only writes it to `compass.log`.
- `COMPASS_HOME` overrides the data folder (used by tests and for trying a build safely).
- `app/paths.py` is the one place that knows these locations.

## Build locally

You need Python 3.13 with `pip install pyinstaller`, and Inno Setup 6.

```powershell
powershell -ExecutionPolicy Bypass -File packaging\build.ps1
# or, with explicit tools:
powershell -ExecutionPolicy Bypass -File packaging\build.ps1 -Python C:\path\to\python.exe -Iscc "C:\Program Files (x86)\Inno Setup 6\ISCC.exe"
```

The script reads `VERSION` from `app/__init__.py`, runs `packaging/compass.spec` through PyInstaller, then
`packaging/compass.iss` through ISCC. Output: `dist\Compass-Setup-<version>.exe` and a `.sha256` file next to it.

Check a build without installing it:

```powershell
$env:COMPASS_HOME = "$env:TEMP\compass-try"
dist\Compass\Compass.exe --background
# open the address in compass-try\compass.port (http://127.0.0.1:<port>/), then:
dist\Compass\Compass.exe --quit
```

`Compass.exe` options: no argument (start and open the browser), `--background`, `--quit`,
`--moodle-link URL` (used by Windows for the one-click Moodle connect), and `--port` / `--db` for development.
A second launch opens the running Compass instead of starting another; if 8765 is taken by another program it uses
the next free port up to 8775 and records it in `compass.port`.

## Cut a release

1. Set `VERSION` in `app/__init__.py` (and `GITHUB_REPO` once, to the real `owner/name`), commit, push.
2. Tag and push: `git tag vX.Y.Z && git push origin vX.Y.Z`.
3. `.github/workflows/release.yml` builds on `windows-latest` (it checks the tag matches `VERSION`), creates the
   GitHub release for the tag if needed and uploads the Setup exe and its `.sha256`. The tests run first (the Mac
   jobs wait for their own run on macOS), the token is read-only except in the publishing jobs, and checkouts do not
   keep it on disk. The installer is installed, started and uninstalled on the runner (`packaging/win-smoke.ps1`)
   before it is uploaded. Actions > Windows build does the same without releasing anything.

Running copies check `https://api.github.com/repos/<GITHUB_REPO>/releases/latest` once a day, show a small
dismissible "Compass X.Y.Z is available" note with a link to the release page, and never download or install
anything. Nothing is asked of GitHub until setup is finished (or skipped). It can be switched off with `PUT /api/update {"enabled": false}` (stored in `update_check.json` in the
data folder).

`.github/workflows/ci.yml` runs both test suites (`python -m unittest discover -s tests`, `node --test tests/web`) on
Windows, Ubuntu and macOS on every push and pull request.

## Notes

- Uninstalling keeps the saved Moodle keys unless you answer Yes to the question about them (a silent uninstall keeps
  them): another copy of Compass may use the same entries.
- An upgrade empties the program's `_internal` folder before copying, so files of the old version do not stay. A folder
  shared with another program is left as it is. A Start menu `Compass.lnk` that starts something else is not replaced.
- The installer shows `LICENSE` from the repository root when that file exists.
- The installer and uninstaller run `Compass.exe --quit` first. If Compass is still running after that, they stop
  without changing anything and say so (`--quit` itself exits 1 then).
- The build is not code-signed, so Windows SmartScreen may warn on first run.

## macOS (beta)

`Compass-<version>-macos-arm64.dmg` (Apple silicon) and `-x64.dmg` (Intel), each with a `.sha256`. **Beta: built and
checked by scripts only; nobody has tried it on a real Mac yet.**

### Installing

1. Open the disk image and drag Compass to Applications. Start at login is refused while Compass runs from the disk
   image or from the temporary folder macOS uses for a freshly downloaded app.
2. The app is not signed or notarised, so the first launch is blocked. Open System Settings > Privacy & Security, scroll
   down and press **Open Anyway**. This can be needed again after an update. Removing the step needs a paid Apple
   Developer account.
3. Compass has no Dock icon. Opening it again shows the page of the running one; "Quit Compass" in the sidebar closes it.

### What is inside

`Compass.app` holds two programs (`packaging/compass-mac.spec`):

- `Compass` (`compass_launcher.py`) is what macOS opens. It hands a `moodlemobile://` link to the running Compass, or
  starts the server if none runs, opens the browser and ends. PyInstaller's argv emulation only delivers the event that
  opens an app, so the program that receives links must not stay running.
- `CompassServer` (`compass_main.py`) is the server, with the same options as `Compass.exe`.

The bundle identifier is `io.github.ibrahim-daoud.compass`. Changing it breaks start at login for existing users.

### Where things live

- Data: `~/Library/Application Support/Compass` (or an existing `~/.compass` with data; `COMPASS_HOME` overrides).
- Moodle keys: `secrets.json` there, readable only by you (mode 0600). Not in the database and not in backups. It is
  not encrypted. Linux uses the same file in `~/.compass`.
- Log: `compass.log` there.
- One copy at a time: a lock on `compass.lock` there.
- Start at login: `~/Library/LaunchAgents/io.github.ibrahim-daoud.compass.plist`, which runs `CompassServer --background`.
  Compass writes or deletes the file and never calls `launchctl`, so a change counts from the next login.
- Notifications are sent with `osascript`: macOS may list them under Script Editor, and a click does not open Compass.

There is no uninstaller. Before deleting the app, remove the login item and the saved keys (the data stays; leave
out `--forget-keys` to keep the keys for another copy of Compass):

```sh
/Applications/Compass.app/Contents/MacOS/CompassServer --quit
/Applications/Compass.app/Contents/MacOS/CompassServer --cleanup --forget-keys
```

`--cleanup` also says it could not remove the Moodle link handler. That is expected: the link is part of the app and
goes when the app does.

### Building and releasing

PyInstaller cannot cross-build, so each download is built on its own kind of Mac:

```sh
python3 -m pip install pyinstaller==6.22.3
sh packaging/build-mac.sh        # dist/Compass-<version>-macos-<arm64|x64>.dmg and .sha256
sh packaging/mac-smoke.sh        # only on a throwaway Mac: it refuses if Compass data is already there
```

- `.github/workflows/mac-build.yml` is started by hand: tests, build and smoke test on `macos-15` and
  `macos-15-intel`, with the disk images kept on the run. Run it before the first release with a Mac download.
- `release.yml` publishes the Windows installer first. The Mac jobs then build, smoke test, upload their disk images
  and add the "beta" note to the release. A Mac failure marks the run failed but the Windows release is already out.

The smoke test can show that the app builds, opens and answers, that a second open and a `moodlemobile://` link reach it
without a second server, and that the plist, the file modes and the disk image are right. A person with a Mac still has
to check:

- the Gatekeeper steps with a downloaded copy;
- that a notification is visible, and what macOS asks about permission;
- that Compass starts at login after a real login;
- Moodle sign-in from Safari;
- look and feel.
