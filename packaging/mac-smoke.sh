#!/bin/sh
# Smoke test of a built .dmg on a Mac, meant for a GitHub runner: the left column of the table in
# docs/ARCHITECTURE.md, section 5. Run from anywhere:
#   sh packaging/mac-smoke.sh [Compass-<version>-macos-<arm64|x64>.dmg]
# It uses the real data folder, LaunchAgents folder and link registration of the account that runs it, so it refuses
# to start when Compass data or a Compass login item is already there.
set -eu

fail() { echo "FAIL: $*" >&2; exit 1; }
step() { echo "== $*"; }

ROOT=$(cd "$(dirname "$0")/.." && pwd)
PYTHON=${PYTHON:-python3}
[ "$(uname -s)" = Darwin ] || fail "this needs macOS."

DMG=${1:-}
if [ -z "$DMG" ]; then
    for found in "$ROOT"/dist/Compass-*-macos-*.dmg; do DMG=$found; done
fi
[ -f "$DMG" ] || fail "no disk image: build it with packaging/build-mac.sh."

DATA="$HOME/Library/Application Support/Compass"
AGENT="$HOME/Library/LaunchAgents/io.github.ibrahim-daoud.compass.plist"
LSREGISTER=/System/Library/Frameworks/CoreServices.framework/Frameworks/LaunchServices.framework/Support/lsregister
[ ! -e "$DATA" ] || fail "$DATA exists: run this on a machine without Compass data."
[ ! -e "$HOME/.compass/compass.db" ] || fail "$HOME/.compass holds data: run this on a machine without it."
[ ! -e "$AGENT" ] || fail "$AGENT exists: Compass is set to start at login here."
! pgrep -f "Contents/MacOS/CompassServer" >/dev/null || fail "a CompassServer is already running."

# Under the home folder: not /Volumes, and not a path with a symlink in it as /var/folders is.
WORK=$(mktemp -d "$HOME/compass-smoke.XXXXXX")
APP="$WORK/Applications/Compass.app"
SERVER="$APP/Contents/MacOS/CompassServer"
MOUNT="$WORK/mount"
LOG="$DATA/compass.log"

cleanup() {
    code=$?
    [ ! -x "$SERVER" ] || "$SERVER" --quit >/dev/null 2>&1 || true
    pkill -f "Contents/MacOS/CompassServer" 2>/dev/null || true
    pkill -f "osascript - Compass" 2>/dev/null || true
    if [ "$code" -ne 0 ] && [ -f "$LOG" ]; then echo "---- compass.log"; tail -n 60 "$LOG"; fi
    hdiutil detach "$MOUNT" >/dev/null 2>&1 || true
    "$LSREGISTER" -u "$APP" >/dev/null 2>&1 || true
    rm -rf "$WORK" "$DATA" "$AGENT"
    exit "$code"
}
trap cleanup EXIT

# wait_for SECONDS WHAT COMMAND...
wait_for() {
    left=$1
    what=$2
    shift 2
    until "$@" >/dev/null 2>&1; do
        [ "$left" -gt 0 ] || fail "timed out waiting for $what."
        left=$((left - 1))
        sleep 1
    done
}
servers() { pgrep -f "Contents/MacOS/CompassServer" | tr '\n' ' '; }
logged() { grep -c "$1" "$LOG" 2>/dev/null || true; }
more_logged() { [ "$(logged "$1")" -gt "$2" ]; }
launcher_gone() { ! pgrep -f "Contents/MacOS/Compass( |\$)" >/dev/null; }
server_gone() { ! pgrep -f "Contents/MacOS/CompassServer" >/dev/null; }
healthy() { curl -fsS "http://127.0.0.1:$(cat "$DATA/compass.port")/api/health" | grep -q '"app": *"compass"'; }
post() {                                            # post PATH JSON
    curl -fsS -X POST "http://127.0.0.1:$PORT$1" -H "X-Compass: 1" -H "Content-Type: application/json" -d "$2"
}

step "the checksum matches and the disk image mounts"
(cd "$(dirname "$DMG")" && shasum -a 256 -c "$(basename "$DMG").sha256")
mkdir -p "$MOUNT" "$WORK/Applications"
hdiutil attach -nobrowse -readonly -mountpoint "$MOUNT" "$DMG" >/dev/null
[ -d "$MOUNT/Compass.app" ] || fail "no Compass.app in the disk image."
[ -L "$MOUNT/Applications" ] || fail "no Applications link in the disk image."
ditto "$MOUNT/Compass.app" "$APP"
hdiutil detach "$MOUNT" >/dev/null

step "Info.plist is valid and declares moodlemobile://"
plutil -lint "$APP/Contents/Info.plist"
[ "$(plutil -extract CFBundleURLTypes.0.CFBundleURLSchemes.0 raw "$APP/Contents/Info.plist")" = moodlemobile ] \
    || fail "the link scheme is missing."
[ "$(plutil -extract LSUIElement raw "$APP/Contents/Info.plist")" = true ] || fail "LSUIElement is not set."
codesign --verify --deep --strict "$APP"
"$LSREGISTER" -f "$APP"

step "opening the app starts the server, which answers /api/health"
open "$APP"
wait_for 120 "the port file" test -f "$DATA/compass.port"
wait_for 60 "/api/health" healthy
wait_for 90 "the launcher to leave" launcher_gone
PORT=$(cat "$DATA/compass.port")
FIRST=$(servers)
[ "$(echo "$FIRST" | wc -w)" -eq 1 ] || fail "expected one CompassServer, got: $FIRST"
[ "$(stat -f %Lp "$DATA/compass.secret")" = 600 ] || fail "compass.secret is not 0600."
for page in / /js/app.js; do                       # the web files inside the bundle are served
    curl -fsS -o /dev/null "http://127.0.0.1:$PORT$page" || fail "$page is not served."
done

step "a second open shows the running Compass and starts no second server"
before=$(logged "launcher: opening")
open "$APP"
wait_for 60 "the second launcher" more_logged "launcher: opening" "$before"
wait_for 60 "the second launcher to leave" launcher_gone
[ "$(servers)" = "$FIRST" ] || fail "the servers changed: $FIRST -> $(servers)"
[ "$(cat "$DATA/compass.port")" = "$PORT" ] || fail "the port changed."

step "a moodlemobile:// link reaches the launcher while the server runs"
open "moodlemobile://token=c21va2V0ZXN0"           # made up: Compass turns it down, which is fine here
wait_for 90 "the link to arrive" more_logged "Moodle link handled" 0
wait_for 60 "the launcher to leave" launcher_gone
! grep -q c21va2V0ZXN0 "$LOG" || fail "the link was written to the log."
[ "$(servers)" = "$FIRST" ] || fail "the link started another server."

step "start at login writes a valid plist, and removes it"
post /api/alerts/startup '{"on": true}' | grep -q '"state": *"on"' || fail "start at login did not turn on."
plutil -lint "$AGENT"
[ "$(plutil -extract ProgramArguments.0 raw "$AGENT")" = "$SERVER" ] || fail "the plist starts something else."
[ "$(plutil -extract ProgramArguments.1 raw "$AGENT")" = --background ] || fail "the plist would open a browser."
[ "$(plutil -extract RunAtLoad raw "$AGENT")" = true ] || fail "RunAtLoad is not set."
post /api/alerts/startup '{"on": false}' >/dev/null
[ ! -e "$AGENT" ] || fail "the plist was not removed."

step "osascript takes a title that starts with a dash and a text with quotes and newlines"
(cd "$ROOT" && "$PYTHON" -c 'from app.host import macos
answer = macos.Shell().toast("-e \"title\"", "say \"hi\"\nsecond line \\ done", "")
assert answer == (True, ""), answer')
post /api/alerts/windows '{"on": true}' >/dev/null
post /api/alerts/test '{}' | grep -q '"ok": *true' || fail "the built app could not send a test notification."

step "the secrets file is 0600; --cleanup removes the login item, and the file only with --forget-keys"
(cd "$ROOT" && "$PYTHON" -c 'from app.host import posix
posix.secrets.write("Compass/MoodleCalendar", "made-up smoke test value")')
[ "$(stat -f %Lp "$DATA/secrets.json")" = 600 ] || fail "secrets.json is not 0600."
post /api/alerts/startup '{"on": true}' >/dev/null
[ -f "$AGENT" ] || fail "the plist was not written again."
"$SERVER" --quit
wait_for 30 "the server to stop" server_gone
"$SERVER" --cleanup
[ ! -e "$AGENT" ] || fail "--cleanup left the login item."
[ -f "$DATA/secrets.json" ] || fail "--cleanup must keep the saved keys."
"$SERVER" --cleanup --forget-keys
[ ! -e "$DATA/secrets.json" ] || fail "--cleanup --forget-keys left the secrets file."
[ -f "$DATA/compass.db" ] || fail "--cleanup must keep the data."

echo "All Mac smoke checks passed."
