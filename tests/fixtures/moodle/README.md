# Moodle test fixtures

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
