-- A populated Compass database as written before migration 14 (sample data only). Versions 12 and 13 have
-- the same tables, so tests/test_upgrade_v12.py sets PRAGMA user_version itself.
BEGIN TRANSACTION;
CREATE TABLE assessments (
  id INTEGER PRIMARY KEY,
  course_id INTEGER NOT NULL REFERENCES courses(id) ON DELETE CASCADE,
  type TEXT NOT NULL DEFAULT 'other',
  title TEXT NOT NULL,
  due TEXT NOT NULL,
  weight REAL,
  status TEXT NOT NULL DEFAULT 'upcoming',
  score REAL,
  max_score REAL,
  recoverable TEXT NOT NULL DEFAULT 'unknown',
  recovery_action TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  uid TEXT,
  import_title TEXT,
  import_due TEXT,
  confirmed INTEGER NOT NULL DEFAULT 1,
  source_note TEXT NOT NULL DEFAULT '',
  postponed INTEGER NOT NULL DEFAULT 0,
  news_at TEXT,
  duration_min INTEGER,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
INSERT INTO "assessments" VALUES(1,1,'midterm','Midterm','2026-11-05T10:00',25.0,'upcoming',NULL,NULL,'unknown','','',NULL,NULL,NULL,1,'',0,NULL,NULL,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "assessments" VALUES(2,1,'quiz','Quiz 1','2026-10-01T10:00',NULL,'graded',9.0,10.0,'unknown','','',NULL,NULL,NULL,1,'',0,NULL,NULL,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "assessments" VALUES(3,2,'lab_report','Report 1','2026-10-10T23:59',NULL,'missed',NULL,NULL,'unknown','','',NULL,NULL,NULL,1,'',0,NULL,NULL,'2026-10-18T09:00','2026-10-18T09:00');
CREATE TABLE assistant_log (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'tell', text TEXT NOT NULL DEFAULT '', engine TEXT, model TEXT, ms INTEGER, status TEXT NOT NULL DEFAULT 'pending', source_ref TEXT UNIQUE, source TEXT, proposal TEXT, applied TEXT, undo TEXT, applied_at TEXT, undone_at TEXT);
INSERT INTO "assistant_log" VALUES(1,'2026-10-18T09:00','tell','add a task',NULL,NULL,NULL,'pending',NULL,NULL,NULL,NULL,NULL,NULL,NULL);
CREATE TABLE attendance (
  id INTEGER PRIMARY KEY,
  event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  date TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  UNIQUE(event_id, date)
);
INSERT INTO "attendance" VALUES(1,1,'2026-10-13','absent','');
INSERT INTO "attendance" VALUES(2,1,'2026-10-11','present','ok');
CREATE TABLE courses (
  id INTEGER PRIMARY KEY,
  code TEXT NOT NULL,
  title TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'lecture',
  instructor TEXT NOT NULL DEFAULT '',
  crn TEXT NOT NULL DEFAULT '',
  credits INTEGER,
  color TEXT NOT NULL DEFAULT '#7c8aa5',
  folder_path TEXT NOT NULL DEFAULT '',
  absences_baseline INTEGER,
  absence_limit INTEGER,
  dn_warnings INTEGER NOT NULL DEFAULT 0,
  standing TEXT NOT NULL DEFAULT 'unknown',
  current_grade REAL,
  standing_note TEXT NOT NULL DEFAULT '',
  archived INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
INSERT INTO "courses" VALUES(1,'CS 101','Programming','lecture','','',3,'#7c8aa5','',1,6,0,'unknown',NULL,'',0,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "courses" VALUES(2,'CS 101 L','Programming Lab','lab','','',NULL,'#7c8aa5','',NULL,NULL,0,'unknown',NULL,'',0,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "courses" VALUES(3,'MA 100','Old Calculus','lecture','','',NULL,'#7c8aa5','',NULL,NULL,0,'good',88.0,'',1,'2026-10-18T09:00','2026-10-18T09:00');
CREATE TABLE day_plans (
  date TEXT PRIMARY KEY,
  academic_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  commitment_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  optional_task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  mode TEXT NOT NULL DEFAULT 'normal',
  note TEXT NOT NULL DEFAULT '',
  energy INTEGER,
  reflection TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
INSERT INTO "day_plans" VALUES('2026-10-18',6,NULL,NULL,'normal','start',NULL,'','2026-10-18T09:00','2026-10-18T09:00');
CREATE TABLE decisions (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  portfolio TEXT NOT NULL DEFAULT '',
  owner_id INTEGER REFERENCES people(id) ON DELETE SET NULL,
  needs_president INTEGER NOT NULL DEFAULT 0,
  status TEXT NOT NULL DEFAULT 'open',
  due TEXT,
  next_step TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
INSERT INTO "decisions" VALUES(1,'Pick a venue','Events',1,0,'open',NULL,'','','2026-10-18T09:00','2026-10-18T09:00');
CREATE TABLE event_exceptions (id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, date TEXT NOT NULL, action TEXT NOT NULL CHECK (action IN ('skip', 'move')), new_start TEXT, new_end TEXT, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(event_id, date));
INSERT INTO "event_exceptions" VALUES(1,1,'2026-10-20','skip',NULL,NULL,'holiday','2026-10-18T09:00','2026-10-18T09:00');
CREATE TABLE events (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  category TEXT NOT NULL DEFAULT '',
  course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE,
  kind TEXT NOT NULL DEFAULT 'event',
  start TEXT NOT NULL,
  end TEXT NOT NULL,
  all_day INTEGER NOT NULL DEFAULT 0,
  recurrence TEXT NOT NULL DEFAULT 'none',
  days_of_week TEXT,
  repeat_until TEXT,
  location TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT '',
  confirmed INTEGER NOT NULL DEFAULT 1,
  required INTEGER NOT NULL DEFAULT 0,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
INSERT INTO "events" VALUES(1,'CS 101 Lecture','academic',1,'lecture','2026-09-06T10:00','2026-09-06T11:15',0,'weekly','[0,2]',NULL,'B1','',1,1,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "events" VALUES(2,'CS 101 Lab','academic',2,'lab','2026-09-07T13:00','2026-09-07T15:00',0,'weekly','[1]','2026-12-10','','',1,1,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "events" VALUES(3,'Gym','personal',NULL,'event','2026-09-09T18:00','2026-09-09T19:00',0,'weekly','[3]',NULL,'','',1,0,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "events" VALUES(4,'Open day','academic',NULL,'event','2026-10-22T10:00','2026-10-22T12:00',0,'none',NULL,NULL,'','',1,0,'2026-10-18T09:00','2026-10-18T09:00');
CREATE TABLE flashcards (
  id INTEGER PRIMARY KEY,
  deck TEXT NOT NULL,
  front TEXT NOT NULL,
  back TEXT NOT NULL,
  ease REAL NOT NULL DEFAULT 2.5,
  interval_days INTEGER NOT NULL DEFAULT 0,
  reps INTEGER NOT NULL DEFAULT 0,
  lapses INTEGER NOT NULL DEFAULT 0,
  due TEXT NOT NULL,
  created_at TEXT NOT NULL
);
INSERT INTO "flashcards" VALUES(1,'CS 101','What is a list?','An ordered collection',2.5,0,0,0,'2026-10-18','2026-10-18T09:00');
CREATE TABLE focus_sessions (
  id INTEGER PRIMARY KEY,
  task_id INTEGER REFERENCES tasks(id) ON DELETE SET NULL,
  course_id INTEGER REFERENCES courses(id) ON DELETE SET NULL,
  category TEXT NOT NULL DEFAULT 'academic',
  started_at TEXT NOT NULL,
  minutes INTEGER NOT NULL DEFAULT 0,
  planned_minutes INTEGER NOT NULL DEFAULT 0,
  completed INTEGER NOT NULL DEFAULT 0,
  note TEXT NOT NULL DEFAULT ''
);
INSERT INTO "focus_sessions" VALUES(1,6,1,'academic','2026-10-18T09:00',25,0,1,'');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('seeded_at','2026-10-18T09:00');
CREATE TABLE moodle_courses (moodle_id INTEGER PRIMARY KEY, shortname TEXT NOT NULL DEFAULT '', fullname TEXT NOT NULL DEFAULT '', course_ids TEXT NOT NULL DEFAULT '[]', ignored INTEGER NOT NULL DEFAULT 0, confirmed INTEGER NOT NULL DEFAULT 0, last_seen TEXT, updated_at TEXT NOT NULL);
INSERT INTO "moodle_courses" VALUES(501,'CS101','CS 101 Programming','[1]',0,0,NULL,'2026-10-18T09:00');
CREATE TABLE moodle_items (key TEXT PRIMARY KEY, moodle_course_id INTEGER, assessment_id INTEGER REFERENCES assessments(id) ON DELETE SET NULL, last_seen TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL);
INSERT INTO "moodle_items" VALUES('quiz:9',501,1,'{}','2026-10-18T09:00');
CREATE TABLE moodle_runs (id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL DEFAULT 'running', progress TEXT NOT NULL DEFAULT '', diff TEXT, errors TEXT NOT NULL DEFAULT '[]');
CREATE TABLE notifications (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', ref TEXT, shown_at TEXT, result TEXT);
INSERT INTO "notifications" VALUES(1,'2026-10-18T09:00','exam_added','Midterm','',NULL,NULL,NULL);
CREATE TABLE opportunities (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT '',
  deadline TEXT,
  est_hours REAL,
  conflicts TEXT NOT NULL DEFAULT '',
  goal_fit INTEGER NOT NULL DEFAULT 3,
  decision TEXT NOT NULL DEFAULT 'pending',
  notes TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL
);
INSERT INTO "opportunities" VALUES(1,'Coding contest','','2026-11-20',NULL,'',3,'pending','','2026-10-18T09:00');
CREATE TABLE people (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT '',
  portfolio TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT ''
);
INSERT INTO "people" VALUES(1,'Sam Example','member','','sam@example.edu','');
CREATE TABLE resources (
  id INTEGER PRIMARY KEY,
  course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  path TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'file'
);
INSERT INTO "resources" VALUES(1,1,'Course site','https://example.edu/cs101','link');
CREATE TABLE reviews (
  id INTEGER PRIMARY KEY,
  week_start TEXT NOT NULL,
  answers TEXT NOT NULL DEFAULT '{}',
  stop_doing TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(week_start)
);
INSERT INTO "reviews" VALUES(1,'2026-10-11','{"q1":"fine"}','','2026-10-18T09:00','2026-10-18T09:00');
CREATE TABLE runway (assessment_id INTEGER PRIMARY KEY REFERENCES assessments(id) ON DELETE CASCADE, due TEXT NOT NULL, wanted INTEGER NOT NULL DEFAULT 0, planned INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
INSERT INTO "runway" VALUES(1,'2026-11-05T10:00',4,4,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "runway" VALUES(2,'',2,0,'2026-10-18T09:00','2026-10-18T09:00');
CREATE TABLE settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "settings" VALUES('wake_time','"07:30"');
INSERT INTO "settings" VALUES('sleep_time','"23:30"');
INSERT INTO "settings" VALUES('buffer_min','15');
INSERT INTO "settings" VALUES('max_planned_ratio','0.6');
INSERT INTO "settings" VALUES('block_min','25');
INSERT INTO "settings" VALUES('block_max','50');
INSERT INTO "settings" VALUES('meals','[{"name": "Lunch", "start": "13:30", "end": "14:15"}, {"name": "Dinner", "start": "20:00", "end": "20:45"}]');
INSERT INTO "settings" VALUES('prayer_blocks','false');
INSERT INTO "settings" VALUES('prayer_auto','true');
INSERT INTO "settings" VALUES('prayer_block_min','30');
INSERT INTO "settings" VALUES('prayer_times','[]');
INSERT INTO "settings" VALUES('prayer_city','"Riyadh"');
INSERT INTO "settings" VALUES('prayer_lat','24.7136');
INSERT INTO "settings" VALUES('prayer_lon','46.6753');
INSERT INTO "settings" VALUES('prayer_method','"umm_al_qura"');
INSERT INTO "settings" VALUES('prayer_asr','"standard"');
INSERT INTO "settings" VALUES('week_start','0');
INSERT INTO "settings" VALUES('class_days','[0, 1, 2, 3, 4]');
INSERT INTO "settings" VALUES('term_end','"2026-12-17"');
INSERT INTO "settings" VALUES('weekly_targets','{"academic_blocks": [5, 8], "club_blocks": [0, 0], "skill_sessions": [0, 0], "planning_min": 15}');
INSERT INTO "settings" VALUES('reminder_leads','{"exam": [4320, 1440, 120], "quiz": [1440, 120], "assignment": [2880, 720, 120], "lecture": [15], "default": [60]}');
INSERT INTO "settings" VALUES('review_day','0');
INSERT INTO "settings" VALUES('allowed_roots','[]');
INSERT INTO "settings" VALUES('onboarding','{"items": [{"key": "lecture_times", "label": "Add your courses and their lecture and lab times", "link": "#/courses", "done": false}, {"key": "deadlines", "label": "Add upcoming deadlines (or import a calendar .ics)", "link": "#/triage", "done": false}, {"key": "dn_absences", "label": "Set absence limits and record absences so far", "link": "#/triage", "done": false}, {"key": "grades", "label": "Record current grades or standing", "link": "#/triage", "done": false}, {"key": "sleep_focus", "label": "Check your sleep, wake and focus hours", "link": "#/settings", "done": false}, {"key": "club_people", "label": "Add your club or organisation contacts", "link": "#/club", "done": false}], "dismissed": false}');
INSERT INTO "settings" VALUES('theme','"auto"');
INSERT INTO "settings" VALUES('windows_notifications','false');
INSERT INTO "settings" VALUES('career','{"goals": [], "habit": {"name": "", "minutes_per_week": 25}}');
INSERT INTO "settings" VALUES('club','{"teams": ["Events", "Marketing", "Partnerships", "Finance"]}');
INSERT INTO "settings" VALUES('assistant','{"enabled": true, "model": "qwen3:8b", "submit_on_pause": false}');
INSERT INTO "settings" VALUES('email','{"enabled": false, "source": "outlook_classic", "days": 3}');
INSERT INTO "settings" VALUES('trusted_email_domains','[]');
INSERT INTO "settings" VALUES('profile_name','"Alex Sample"');
INSERT INTO "settings" VALUES('university','"Example University"');
INSERT INTO "settings" VALUES('student_id','"0000000"');
INSERT INTO "settings" VALUES('programme','""');
INSERT INTO "settings" VALUES('moodle_url','""');
INSERT INTO "settings" VALUES('modules','{"club": true, "career": false, "research": true, "prayer": false}');
INSERT INTO "settings" VALUES('setup_done','true');
CREATE TABLE tasks (
  id INTEGER PRIMARY KEY,
  title TEXT NOT NULL,
  category TEXT NOT NULL,
  course_id INTEGER REFERENCES courses(id) ON DELETE SET NULL,
  assessment_id INTEGER REFERENCES assessments(id) ON DELETE SET NULL,
  kind TEXT NOT NULL DEFAULT 'other',
  due TEXT,
  consequence INTEGER NOT NULL DEFAULT 2,
  estimate_min INTEGER NOT NULL DEFAULT 25,
  status TEXT NOT NULL DEFAULT 'todo',
  planned_date TEXT,
  owner TEXT,
  optional INTEGER NOT NULL DEFAULT 0,
  recur TEXT NOT NULL DEFAULT 'none',
  recur_dow INTEGER,
  notes TEXT NOT NULL DEFAULT '',
  reschedule_count INTEGER NOT NULL DEFAULT 0,
  source TEXT NOT NULL DEFAULT 'manual',
  completed_at TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
INSERT INTO "tasks" VALUES(1,'Prepare: Midterm','academic',1,1,'exam_prep','2026-11-05T10:00',5,50,'todo',NULL,NULL,0,'none',NULL,'',0,'engine',NULL,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "tasks" VALUES(2,'Study for Midterm (1 of 4)','academic',1,1,'study','2026-10-29T23:59',4,50,'todo','2026-10-29',NULL,0,'none',NULL,'',0,'engine',NULL,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "tasks" VALUES(3,'Study for Midterm (2 of 4)','academic',1,1,'study','2026-10-31T23:59',4,50,'todo','2026-10-31',NULL,0,'none',NULL,'',0,'engine',NULL,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "tasks" VALUES(4,'Study for Midterm (3 of 4)','academic',1,1,'study','2026-11-02T23:59',4,50,'todo','2026-11-02',NULL,0,'none',NULL,'',0,'engine',NULL,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "tasks" VALUES(5,'Study for Midterm (4 of 4)','academic',1,1,'study','2026-11-04T23:59',4,50,'todo','2026-11-04',NULL,0,'none',NULL,'',0,'engine',NULL,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "tasks" VALUES(6,'Read chapter 3','academic',1,NULL,'reading','2026-10-25T23:59',2,25,'todo',NULL,NULL,0,'none',NULL,'',0,'manual',NULL,'2026-10-18T09:00','2026-10-18T09:00');
INSERT INTO "tasks" VALUES(7,'Buy a notebook','personal',NULL,NULL,'other',NULL,2,25,'done',NULL,NULL,0,'none',NULL,'',0,'manual','2026-10-18T09:00','2026-10-18T09:00','2026-10-18T09:00');
CREATE INDEX idx_events_start ON events(start);
CREATE UNIQUE INDEX idx_assessments_uid ON assessments(uid) WHERE uid IS NOT NULL;
CREATE INDEX idx_assessments_course ON assessments(course_id, due);
CREATE INDEX idx_tasks_status_due ON tasks(status, due);
CREATE INDEX idx_tasks_planned ON tasks(planned_date);
CREATE INDEX idx_focus_started ON focus_sessions(started_at);
CREATE INDEX idx_flashcards_deck_due ON flashcards(deck, due);
CREATE INDEX idx_assistant_log_created ON assistant_log(created_at);
CREATE UNIQUE INDEX idx_moodle_items_assessment ON moodle_items(assessment_id) WHERE assessment_id IS NOT NULL;
CREATE INDEX idx_notifications_created ON notifications(created_at);
CREATE INDEX idx_notifications_ref ON notifications(ref);
COMMIT;
