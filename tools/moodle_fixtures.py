"""Build the anonymised Moodle test fixtures (tests/fixtures/moodle) from the files `tools/moodle_probe.py` saved.

    python tools/moodle_fixtures.py PROBE_DIR            # writes tests/fixtures/moodle/*.json
    python tools/moodle_fixtures.py PROBE_DIR --check    # only reports what would be written and runs the leak check

The probe files hold your own Moodle data and must not be committed. This script keeps the *shapes*, renumbers every
Moodle id (the same real id always gets the same new one, so references stay consistent) and replaces with fake values: your name, user id, student
number and user name, file names and sizes, the text of intros, and every link. It reads the real values from the probe's
own site_info answer, so none of them is written in this file. Course, activity and site names are replaced with numbered
ones (only "Lab", "Midterm", "Final", a section suffix and "submission" are kept, because the app reads them), every
grade is replaced with a random one, and every date is moved by the same random number of whole weeks, which is not
recorded. Before it writes anything it checks that none of the real values (and nothing that looks like a key or an e-mail
address) is left in the output. Read the result anyway before committing it.

Some answers were not captured by the probe, so a few fixtures are derived from the one real answer of the same function:
the other submission states (submitted, draft, new) are the real graded answer with the fields that differ changed.
`calendar_events.json` is made up from Moodle's documented shape because the real answer had no events.
"""

from __future__ import annotations

import argparse
import json
import random
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = ROOT / "tests" / "fixtures" / "moodle"

FAKE = {"firstname": "Test", "lastname": "Student", "fullname": "Test Student", "username": "student1",
        "userid": 4242, "useridnumber": "202400000", "grader": 9001}
INTRO = "<p>Intro removed from this test fixture.</p>"
SITE = {"sitename": "Example University", "siteurl": "https://moodle.example.edu", "release": "5.1 (Build: 20270412)",
        "version": "2025100600.00"}
#: Grade fields of a grade item that are dropped rather than replaced.
DROPPED_GRADES = ("rank", "lettergradeformatted", "averageformatted", "contributiontocoursetotal", "weightraw",
                  "weightformatted")

README = """# Moodle test fixtures

Sample answers in the shape Moodle's web service gives them, for the tests. The person (`Test Student`, user 4242),
courses, activity names, ids, grades, dates, file names and sizes, intro text and links are made up; only the shape of
the answers is Moodle's. `tools/moodle_fixtures.py` builds a set like this from a probe of a real site and replaces the
same things.

| File | Function | Notes |
|---|---|---|
| site_info.json | core_webservice_get_site_info | function list cut down |
| enrolled_courses.json | core_course_get_enrolled_courses_by_timeline_classification | the 10 courses |
| assignments.json | mod_assign_get_assignments | four warnings = modules Moodle hides (another section) |
| submission_status_graded.json | mod_assign_get_submission_status | a graded submission |
| submission_status_submitted/draft/new.json | same | derived from the graded one |
| quizzes.json, quiz_attempts.json | mod_quiz_* | the BHV 650 midterm |
| grade_items_4110.json | gradereport_user_get_grade_items | BHV 650 |
| course_grades.json | gradereport_overview_get_course_grades | only the 10 courses |
| calendar_empty.json | core_calendar_get_action_events_by_timesort | an answer with no events |
| calendar_events.json | same | made up from the documented shape |

Never add the raw probe files here.
"""


def load(probe: Path, name: str):
    return json.loads((probe / f"{name}.json").read_text(encoding="utf-8"))


def pick(obj: dict, keys) -> dict:
    return {k: obj[k] for k in keys if k in obj}


#: Keys whose numbers are Moodle ids. ``id`` of a course is numbered from ``FIRST_COURSE_ID``, the rest after it.
ID_KEYS = frozenset({"id", "cmid", "course", "courseid", "coursemodule", "quiz", "uniqueid", "iteminstance",
                     "categoryid", "assignment", "itemid", "classid"})
FIRST_COURSE_ID, FIRST_OTHER_ID = 4101, 31001


def renumber(files: dict, course_ids) -> dict:
    """``files`` with every Moodle id replaced, in the order of the real ids."""
    def walk(node, change):
        if isinstance(node, dict):
            return {k: change(v) if k in ID_KEYS and type(v) is int and v >= 100 else walk(v, change)
                    for k, v in node.items()}
        return [walk(v, change) for v in node] if isinstance(node, list) else node

    seen: set[int] = set()
    walk(list(files.values()), lambda v: seen.add(v) or v)
    new = {old: FIRST_COURSE_ID + n for n, old in enumerate(sorted(course_ids))}
    new.update({old: FIRST_OTHER_ID + n for n, old in enumerate(sorted(seen - set(new)))})
    return {name: walk(content, new.__getitem__) for name, content in files.items()}


def scrub_name(name: str, number: int, quiz: bool = False) -> str:
    """A numbered stand-in for an activity name, keeping only the words the app reads."""
    text = " ".join(str(name or "").split())
    section = re.search(r"\s*-\s*(?:sun|mon|tues|wednes|thurs|fri|satur)day\s+section$", text, re.IGNORECASE)
    exam = re.search(r"\b(midterm|final)\b", text, re.IGNORECASE)
    if re.match(r"(?:[A-Za-z]{2,5}\s*\d{2,4}\s+)?labs?\b", text, re.IGNORECASE):
        word = "Lab"
    elif quiz:
        word = exam.group(1).title() if exam else "Quiz"
    else:
        word = "Assignment"
    tail = " submission" if re.search(r"\bsubmission\b", text, re.IGNORECASE) else ""
    return f"{word} {number}{tail}{section.group(0) if section else ''}"


def scrub_course(course: dict, number: int) -> dict:
    """The made-up names of one course; "L" or "Lab" stays, since it decides where lab items go."""
    old = f"{course.get('shortname', '')} {course.get('fullname', '')}"
    lab = " + L" if re.search(r"\+\s*L\b", old) else " L" if re.search(r"\d\s*L\b|\bLab\b", old) else ""
    code = f"CRS {100 + number}{lab}"
    return {"shortname": code, "fullname": f"{code} - Example Course {number}"}


def shift_dates(node, seconds: int):
    """``node`` with every Unix timestamp (any whole number from 2001 to 2033) moved by ``seconds``."""
    if isinstance(node, dict):
        return {k: shift_dates(v, seconds) for k, v in node.items()}
    if isinstance(node, list):
        return [shift_dates(v, seconds) for v in node]
    return node + seconds if type(node) is int and 10 ** 9 <= node < 2 * 10 ** 9 else node


def build(probe: Path, rng: random.Random | None = None) -> tuple[dict, list[str]]:
    """({file name: content}, [real strings that must not appear in any of them])."""
    rng = rng or random.SystemRandom()
    info = load(probe, "core_webservice_get_site_info")
    secrets = [str(info[k]) for k in ("fullname", "firstname", "lastname", "username", "sitename", "siteurl")
               if info.get(k)]
    secrets += [str(info["userid"])]
    out: dict = {}

    def fraction() -> float:
        return rng.randint(55, 95) / 100

    out["site_info.json"] = {
        "sitename": SITE["sitename"], "username": FAKE["username"], "firstname": FAKE["firstname"],
        "lastname": FAKE["lastname"], "fullname": FAKE["fullname"], "lang": "en", "userid": FAKE["userid"],
        "siteurl": SITE["siteurl"], "userpictureurl": "", "release": SITE["release"], "version": SITE["version"],
        "functions": [{"name": "core_webservice_get_site_info", "version": "2024"}]}

    courses = load(probe, "core_course_get_enrolled_courses_by_timeline_classification")
    out["enrolled_courses.json"] = {
        "courses": [{**pick(c, ("id", "startdate", "enddate", "visible", "progress", "hasprogress", "isfavourite",
                                "hidden")),
                     "idnumber": "", "coursecategory": "Example Faculty", "summary": "", "viewurl": ""}
                    for c in courses["courses"]],
        "nextoffset": courses.get("nextoffset", 0)}
    course_ids = {c["id"] for c in courses["courses"]}
    names = {c["id"]: scrub_course(c, n) for n, c in enumerate(courses["courses"], 1)}
    for c in out["enrolled_courses.json"]["courses"]:
        c.update(names[c["id"]])

    assigns = load(probe, "mod_assign_get_assignments")
    keep = ("id", "cmid", "course", "name", "nosubmissions", "submissiondrafts", "duedate", "allowsubmissionsfromdate",
            "grade", "timemodified", "cutoffdate", "gradingduedate", "teamsubmission", "maxattempts", "markingworkflow")
    renamed: dict = {}                       # (module, instance id) -> the new name, for the grade items
    maximum: dict = {}                       # assignment id -> its maximum grade

    def assignment(a: dict, number: int) -> dict:
        renamed["assign", a["id"]] = name = scrub_name(a.get("name"), number)
        maximum[a["id"]] = a.get("grade") or 100
        return {**pick(a, keep), "name": name, "intro": INTRO, "introformat": 1, "introattachments": []}

    out["assignments.json"] = {
        "courses": [{**pick(c, ("id", "timemodified")), **names.get(c["id"], scrub_course(c, 0)),
                     "assignments": [assignment(a, n) for n, a in enumerate(c.get("assignments") or [], 1)]}
                    for c in assigns["courses"]],
        "warnings": assigns.get("warnings", [])}

    status = load(probe, "mod_assign_get_submission_status")
    graded = json.loads(json.dumps(status))
    last = graded["lastattempt"]
    last["submission"]["userid"] = FAKE["userid"]
    last["usergroups"] = [1, 2]
    for plugin in last["submission"].get("plugins", []):
        for area in plugin.get("fileareas", []):
            for n, f in enumerate(area.get("files", []), 1):
                ext = f["filename"].rsplit(".", 1)[-1]
                f.update(filename=f"student_file{n}.{ext}", fileurl="https://example.invalid/file", filesize=1000 * n)
    fb = graded["feedback"]
    fb["grade"]["userid"], fb["grade"]["grader"] = FAKE["userid"], FAKE["grader"]
    for plugin in fb.get("plugins", []):
        for area in plugin.get("fileareas", []):
            area["files"] = []
        for field in plugin.get("editorfields", []):
            field["text"] = ""
    top = maximum.get(last["submission"].get("assignment"), 100)
    score = round(abs(top) * fraction(), 2)
    fb["grade"]["grade"] = f"{score:.5f}"
    fb["gradefordisplay"] = f"{score:.2f} / {abs(top):.2f}"
    graded.pop("previousattempts", None)
    graded["assignmentdata"] = {"attachments": {"intro": []}}
    out["submission_status_graded.json"] = graded

    submitted = json.loads(json.dumps(graded))
    submitted["lastattempt"].update(graded=False, gradingstatus="notgraded", canedit=False, cansubmit=False,
                                    extensionduedate=0)
    del submitted["feedback"]
    out["submission_status_submitted.json"] = submitted
    draft = json.loads(json.dumps(submitted))
    draft["lastattempt"]["submission"]["status"] = "draft"
    draft["lastattempt"].update(canedit=True, cansubmit=False)
    out["submission_status_draft.json"] = draft
    new = json.loads(json.dumps(submitted))
    del new["lastattempt"]["submission"]
    new["lastattempt"].update(canedit=True, cansubmit=True)
    out["submission_status_new.json"] = new

    quizzes = load(probe, "mod_quiz_get_quizzes_by_courses")
    found = []
    for n, q in enumerate(quizzes["quizzes"], 1):
        renamed["quiz", q["id"]] = name = scrub_name(q.get("name"), n, quiz=True)
        found.append({**{k: v for k, v in q.items() if k not in ("password", "subnet")},
                      "name": name, "intro": INTRO, "introfiles": []})
    out["quizzes.json"] = {"quizzes": found, "warnings": quizzes.get("warnings", [])}
    attempts = load(probe, "mod_quiz_get_user_attempts")
    totals_of = {q["id"]: q.get("sumgrades") or 100 for q in quizzes["quizzes"]}
    tried = []
    for a in attempts["attempts"]:
        a = {**{k: v for k, v in a.items() if k != "layout"}, "userid": FAKE["userid"]}
        if a.get("sumgrades") is not None:
            a["sumgrades"] = round(float(totals_of.get(a.get("quiz"), 100)) * fraction(), 2)
        tried.append(a)
    out["quiz_attempts.json"] = {"attempts": tried, "warnings": attempts.get("warnings", [])}

    items = load(probe, "gradereport_user_get_grade_items")
    for u in items["usergrades"]:
        secrets += [u.get("userfullname") or "", u.get("useridnumber") or ""]
        u.update(userid=FAKE["userid"], userfullname=FAKE["fullname"], useridnumber=FAKE["useridnumber"],
                 courseidnumber="")
        for n, item in enumerate(u.get("gradeitems") or [], 1):
            for key in DROPPED_GRADES:
                item.pop(key, None)
            if item.get("itemname") is not None:
                module = item.get("itemmodule")
                item["itemname"] = renamed.get((module, item.get("iteminstance")),
                                               "Attendance" if module == "attendance" else f"Grade item {n}")
            item["idnumber"], item["feedback"] = "", ""
            if item.get("graderaw") is not None:
                part, most = fraction(), float(item.get("grademax") or 100)
                item.update(graderaw=round(most * part, 5), gradeformatted=f"{most * part:.2f}",
                            percentageformatted=f"{part * 100:.2f} %")
    out["grade_items_course.json"] = items

    totals = load(probe, "gradereport_overview_get_course_grades")
    course_totals = []
    for g in totals["grades"]:
        if g["courseid"] in course_ids:
            if g.get("rawgrade") is not None:
                value = fraction() * 100
                g = {"courseid": g["courseid"], "grade": f"{value:.2f}", "rawgrade": f"{value:.5f}"}
            else:
                g = {"courseid": g["courseid"], "grade": "-", "rawgrade": None}
            course_totals.append(g)
    out["course_grades.json"] = {"grades": course_totals, "warnings": totals.get("warnings", [])}
    out["calendar_empty.json"] = {"events": [], "firstid": None, "lastid": None}

    real_grade_file = next(n for n in out if n.startswith("grade_items_"))
    out = renumber(out, course_ids)
    course = out[real_grade_file]["usergrades"][0]["courseid"]
    out[f"grade_items_{course}.json"] = out.pop(real_grade_file)

    # Made up (the real answer had no events): the documented shape of an action event for a non-assignment activity.
    out["calendar_events.json"] = {"events": [
        {"id": 900001, "name": "Project survey closes", "modulename": "feedback", "instance": 501, "eventtype": "close",
         "timestart": 1823799600, "timesort": 1823799600, "overdue": False,
         "course": {"id": 4104, "shortname": "SW 610 - A1/B1 (Fall 27-28)"}},
        {"id": 900002, "name": "Lab 9 is due", "modulename": "assign", "instance": 99999, "eventtype": "due",
         "timestart": 1823799600, "timesort": 1823799600, "overdue": False,
         "course": {"id": 4107, "shortname": "SW 614 L - A1/A2/A3/B1/B2 (Fall 27-28)"}},
        {"id": 900003, "name": "Reading quiz opens", "modulename": "feedback", "instance": 502, "eventtype": "open",
         "timestart": 1823449600, "timesort": 1823449600, "overdue": False,
         "course": {"id": 4104, "shortname": "SW 610 - A1/B1 (Fall 27-28)"}}],
        "firstid": 900001, "lastid": 900003}
    out = shift_dates(out, rng.randint(10, 80) * 7 * 86400)
    return out, [s for s in secrets if s]


def leaks(files: dict, secrets: list[str]) -> list[str]:
    """What is left in the output that must not be: a real value, a 32-character key or an e-mail address."""
    problems = []
    for name, content in files.items():
        text = json.dumps(content, ensure_ascii=False)
        for secret in secrets:
            if secret in SITE.values():          # a probe of an example site
                continue
            found = (re.search(rf"(?<!\d){re.escape(secret)}(?!\d)", text) if secret.isdigit()
                     else secret.lower() in text.lower())
            if found:
                problems.append(f"{name}: contains a real value ({len(secret)} characters)")
        if re.search(r"\b[0-9a-f]{32}\b", text):
            problems.append(f"{name}: looks like it contains a key")
        if re.search(r"[\w.+-]+@[\w-]+\.[\w.]+", text):
            problems.append(f"{name}: contains an e-mail address")
    return problems


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("probe", help="the folder tools/moodle_probe.py saved its answers in")
    ap.add_argument("--check", action="store_true", help="only run the leak check")
    args = ap.parse_args(argv)
    files, secrets = build(Path(args.probe))
    problems = leaks(files, secrets)
    if problems:
        print("Not written. Real data would be left in the fixtures:\n  " + "\n  ".join(problems))
        return 1
    if args.check:
        print(f"{len(files)} fixtures would be written; no real values left.")
        return 0
    OUT.mkdir(parents=True, exist_ok=True)
    for name, content in files.items():
        (OUT / name).write_text(json.dumps(content, indent=1, ensure_ascii=False) + "\n", encoding="utf-8")
    (OUT / "README.md").write_text(README, encoding="utf-8")
    print(f"Wrote {len(files)} fixtures to {OUT}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
