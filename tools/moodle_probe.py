"""Manual read-only probe of the Moodle web service (V3-DESIGN 6 and 7, step 4). The maintainer runs it once after connecting.

    python tools\\moodle_probe.py            # calls each allowlisted function once and prints a redacted summary
    python tools\\moodle_probe.py --dry-run  # prints the plan only: no key is read and nothing is sent

What it does:
  * reads the key from Windows Credential Manager (Settings > Moodle > Connect puts it there);
  * calls each of the 11 allowlisted functions exactly once, one at a time (0.2 s apart), through app.moodle.Client,
    so a function that is not on the read-only list cannot be sent. Nothing is written to Moodle;
  * prints the SHAPE of every answer (field names, types, list lengths), never values, with these exceptions that
    help build step 5: course codes and the shortname/fullname format, and forum names and types;
  * never prints the key and never prints message bodies. The key is also scrubbed from every saved file;
  * saves each raw answer as <function>.json in %LOCALAPPDATA%\\Compass\\probe (outside OneDrive; it refuses a folder
    inside OneDrive), plus index.json with the parameters used. These files hold your own Moodle data (names,
    grades, announcement text). They are for building the test fixtures of step 5. Delete them afterwards if you like.

A failed function is reported and the rest still run. Exit code 0 when at least one function worked.
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from app import moodle      # noqa: E402

DAY = 86400
COURSE_CODE = re.compile(r"^[A-Z]{2,4} \d{3}")
MAX_DEPTH = 6

#: The order the probe calls things in. Every allowlisted function appears exactly once.
PLAN = (
    "core_webservice_get_site_info",
    "core_course_get_enrolled_courses_by_timeline_classification",
    "core_calendar_get_action_events_by_timesort",
    "mod_assign_get_assignments",
    "mod_assign_get_submission_status",
    "mod_quiz_get_quizzes_by_courses",
    "mod_quiz_get_user_attempts",
    "gradereport_user_get_grade_items",
    "gradereport_overview_get_course_grades",
    "mod_forum_get_forums_by_courses",
    "mod_forum_get_forum_discussions",
)


# --------------------------------------------------------------------------
# Pure helpers (unit tested)
# --------------------------------------------------------------------------

def scrub(text: str, *secrets: str) -> str:
    """Replace every secret in ``text``."""
    for secret in secrets:
        if secret:
            text = text.replace(secret, "REDACTED")
    return text


def shape(value, depth: int = 0):
    """The structure of ``value`` without its content: types for leaves, the first five items merged for lists of objects."""
    if isinstance(value, bool):
        return "bool"
    if isinstance(value, int):
        return "int"
    if isinstance(value, float):
        return "float"
    if value is None:
        return "null"
    if isinstance(value, str):
        return "str" if value else "str(empty)"
    if depth >= MAX_DEPTH:
        return "..."
    if isinstance(value, list):
        if not value:
            return [0]
        first = value[:5]
        if all(isinstance(v, dict) for v in first):          # fields that only some items have still show up
            merged: dict = {}
            for item in first:
                item_shape = shape(item, depth + 1)
                if not isinstance(item_shape, dict):                # cut off at MAX_DEPTH
                    return [len(value), item_shape]
                for key, sub in item_shape.items():
                    if key not in merged or merged[key] in ("null", "str(empty)", [0]):
                        merged[key] = sub
            return [len(value), merged]
        return [len(value), shape(value[0], depth + 1)]
    if isinstance(value, dict):
        return {k: shape(v, depth + 1) for k, v in value.items()}
    return type(value).__name__


def shape_lines(value, indent: int = 0) -> list[str]:
    """``shape`` as indented text lines. Lists read ``name: list[3] of`` followed by the item's shape."""
    pad = "  " * indent
    s = shape(value) if indent == 0 else value
    lines: list[str] = []
    if isinstance(s, dict):
        for key, sub in s.items():
            if isinstance(sub, dict) and sub:
                lines.append(f"{pad}{key}:")
                lines.extend(shape_lines(sub, indent + 1))
            elif isinstance(sub, list):
                if len(sub) == 2 and isinstance(sub[1], dict) and sub[1]:
                    lines.append(f"{pad}{key}: list[{sub[0]}] of")
                    lines.extend(shape_lines(sub[1], indent + 1))
                elif len(sub) == 2:
                    lines.append(f"{pad}{key}: list[{sub[0]}] of {sub[1]}")
                else:
                    lines.append(f"{pad}{key}: list[0]")
            else:
                lines.append(f"{pad}{key}: {sub if not isinstance(sub, dict) else '{}'}")
    elif isinstance(s, list):
        if len(s) == 2 and isinstance(s[1], dict) and s[1]:
            lines.append(f"{pad}list[{s[0]}] of")
            lines.extend(shape_lines(s[1], indent + 1))
        else:
            lines.append(f"{pad}list[{s[0]}]" + (f" of {s[1]}" if len(s) == 2 else ""))
    else:
        lines.append(f"{pad}{s}")
    return lines


def in_onedrive(path: Path) -> bool:
    """True when ``path`` is inside a OneDrive folder (by environment variable or by folder name)."""
    resolved = Path(path).expanduser().resolve()
    roots = [os.environ.get(k) for k in ("OneDrive", "OneDriveConsumer", "OneDriveCommercial")]
    for root in roots:
        if root:
            try:
                resolved.relative_to(Path(root).resolve())
                return True
            except ValueError:
                pass
    return any(part.lower().startswith("onedrive") for part in resolved.parts)


def default_out_dir() -> Path:
    base = os.environ.get("LOCALAPPDATA") or str(Path.home() / "AppData" / "Local")
    return Path(base) / "Compass" / "probe"


def first_course_ids(courses) -> list[int]:
    return [c["id"] for c in courses if isinstance(c, dict) and isinstance(c.get("id"), int)]


def pick_grade_course(courses):
    """A course that looks like a real class (``SW 612 ...``), else the first one."""
    for c in courses:
        if isinstance(c, dict) and COURSE_CODE.match(str(c.get("fullname") or "")):
            return c.get("id")
    return courses[0].get("id") if courses and isinstance(courses[0], dict) else None


def plan_params(function: str, ctx: dict, now: float):
    """Parameters for ``function`` given what earlier answers found (``ctx``), or ``None`` to skip it."""
    ids = ctx.get("course_ids")
    uid = ctx.get("userid")
    table = {
        "core_webservice_get_site_info": lambda: {},
        "core_course_get_enrolled_courses_by_timeline_classification":
            lambda: {"classification": "inprogress", "limit": 0, "offset": 0, "sort": "fullname"},
        "core_calendar_get_action_events_by_timesort":
            lambda: {"timesortfrom": int(now - 14 * DAY), "timesortto": int(now + 60 * DAY), "limitnum": 50},
        "mod_assign_get_assignments": lambda: {"courseids": ids} if ids else None,
        "mod_assign_get_submission_status":
            lambda: {"assignid": ctx["assign_id"], "userid": uid} if ctx.get("assign_id") and uid else None,
        "mod_quiz_get_quizzes_by_courses": lambda: {"courseids": ids} if ids else None,
        "mod_quiz_get_user_attempts":
            lambda: {"quizid": ctx["quiz_id"], "userid": uid, "status": "all"} if ctx.get("quiz_id") and uid else None,
        "gradereport_user_get_grade_items":
            lambda: {"courseid": ctx["grade_course"], "userid": uid} if ctx.get("grade_course") and uid else None,
        "gradereport_overview_get_course_grades": lambda: {},
        "mod_forum_get_forums_by_courses": lambda: {"courseids": ids} if ids else None,
        "mod_forum_get_forum_discussions":
            lambda: {"forumid": ctx["news_forum"], "sortorder": -1, "page": 0, "perpage": 20} if ctx.get("news_forum") else None,
    }
    return table[function]()


def learn(function: str, data, ctx: dict) -> None:
    """Remember what later calls need (ids only)."""
    if function == "core_webservice_get_site_info" and isinstance(data, dict):
        ctx["userid"] = data.get("userid") if isinstance(data.get("userid"), int) else None
    elif function == "core_course_get_enrolled_courses_by_timeline_classification" and isinstance(data, dict):
        courses = [c for c in data.get("courses") or [] if isinstance(c, dict)]
        ctx["courses"] = courses
        ctx["course_ids"] = first_course_ids(courses)
        ctx["grade_course"] = pick_grade_course(courses)
    elif function == "mod_assign_get_assignments" and isinstance(data, dict):
        for course in data.get("courses") or []:
            for assignment in (course or {}).get("assignments") or []:
                if isinstance(assignment.get("id"), int):
                    ctx.setdefault("assign_id", assignment["id"])
    elif function == "mod_quiz_get_quizzes_by_courses" and isinstance(data, dict):
        for quiz in data.get("quizzes") or []:
            if isinstance(quiz.get("id"), int):
                ctx.setdefault("quiz_id", quiz["id"])
    elif function == "mod_forum_get_forums_by_courses" and isinstance(data, list):
        news = [f for f in data if isinstance(f, dict) and f.get("type") == "news" and isinstance(f.get("id"), int)]
        ctx["forums"] = [{"id": f["id"], "course": f.get("course"), "type": f.get("type"), "name": f.get("name")} for f in data
                         if isinstance(f, dict)]
        if news:
            ctx["news_forum"] = news[0]["id"]


def extras(function: str, data) -> list[str]:
    """The few values worth printing (no message bodies)."""
    out: list[str] = []
    if function == "core_course_get_enrolled_courses_by_timeline_classification" and isinstance(data, dict):
        for c in data.get("courses") or []:
            out.append(f"course {c.get('id')}: {c.get('shortname')!r} | {c.get('fullname')!r}")
    elif function == "mod_forum_get_forums_by_courses" and isinstance(data, list):
        for f in data:
            if isinstance(f, dict):
                out.append(f"forum {f.get('id')} (course {f.get('course')}, type {f.get('type')}): {f.get('name')!r}")
    return out


# --------------------------------------------------------------------------
# Running
# --------------------------------------------------------------------------

def run_probe(client, now: float, out_dir: Path | None, say=print, secrets: tuple = ()) -> list[dict]:
    """Call every function in ``PLAN`` once. ``client`` needs ``call(function, params)``. Returns a result per step."""
    ctx: dict = {}
    results = []
    if out_dir:
        out_dir.mkdir(parents=True, exist_ok=True)
    for function in PLAN:
        params = plan_params(function, ctx, now)
        entry = {"function": function, "params": params, "ok": False, "ms": None, "error": None}
        if params is None:
            entry["error"] = "skipped (an earlier answer had nothing to use)"
            say(f"SKIP  {function}: {entry['error']}")
            results.append(entry)
            continue
        started = time.monotonic()
        try:
            data = client.call(function, params)
        except moodle.MoodleError as exc:
            entry["ms"] = int((time.monotonic() - started) * 1000)
            entry["error"] = scrub(f"{exc.code}: {exc.message}", *secrets)
            say(f"FAIL  {function}: {entry['error']}")
            results.append(entry)
            continue
        entry["ms"] = int((time.monotonic() - started) * 1000)
        entry["ok"] = True
        learn(function, data, ctx)
        say(f"OK    {function}  ({entry['ms']} ms)")
        for line in shape_lines(data):
            say("      " + line)
        for line in extras(function, data):
            say("      > " + scrub(line, *secrets))
        if out_dir:
            text = scrub(json.dumps(data, ensure_ascii=False, indent=2), *secrets)
            (out_dir / f"{function}.json").write_text(text, encoding="utf-8")
        results.append(entry)
    if out_dir:
        index = scrub(json.dumps(results, ensure_ascii=False, indent=2), *secrets)
        (out_dir / "index.json").write_text(index, encoding="utf-8")
    return results


def check_plan() -> None:
    """The plan must call each allowlisted function exactly once, and nothing else."""
    if sorted(PLAN) != sorted(moodle.ALLOWED_FUNCTIONS):
        raise SystemExit("moodle_probe.PLAN does not match moodle.ALLOWED_FUNCTIONS")


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description="Read-only probe of the Moodle web service (redacted output).")
    parser.add_argument("--dry-run", action="store_true", help="print the plan only; read no key, send nothing")
    parser.add_argument("--out", type=Path, default=None, help="folder for the JSON answers (default %%LOCALAPPDATA%%\\Compass\\probe)")
    parser.add_argument("--url", help="your Moodle site address, e.g. https://moodle.example.edu (default: the moodle_url setting is not read here)")
    parser.add_argument("--no-save", action="store_true", help="do not write any files")
    args = parser.parse_args(argv)
    check_plan()
    if args.url:
        moodle.set_base_url(args.url)
    if args.dry_run:
        print(f"Would call {len(PLAN)} read-only functions on {args.url or 'your Moodle site (--url)'}, one at a time:")
        for i, function in enumerate(PLAN, 1):
            print(f"  {i:2d}. {function}")
        print("Nothing was read or sent.")
        return 0
    out_dir = None if args.no_save else (args.out or default_out_dir())
    if out_dir and in_onedrive(out_dir):
        print(f"Refusing to save inside OneDrive: {out_dir}\nChoose another folder with --out, or use --no-save.")
        return 2
    try:
        token = moodle.stored_token()
    except moodle.MoodleError as exc:
        print(exc.message)
        return 2
    if not token:
        print("Compass is not connected to Moodle yet. Open Compass > Settings > Moodle and follow the steps first.")
        return 2
    try:
        site = args.url or moodle.base_url_configured()
    except moodle.NotConfigured:
        print("Give your Moodle address with --url https://moodle.example.edu")
        return 2
    client = moodle.Client(token)
    print(f"Probing {site} (read only, {len(PLAN)} calls). The key is not shown anywhere.\n")
    results = run_probe(client, time.time(), out_dir, secrets=(token,))
    worked = sum(1 for r in results if r["ok"])
    print(f"\n{worked} of {len(results)} functions answered.")
    if out_dir and worked:
        print(f"Answers saved in {out_dir}")
    return 0 if worked else 1


if __name__ == "__main__":
    sys.exit(main())
