-- A version 15 database (Compass 1.0.1 and 1.0.2) made by the 1.0.1 code, with rows in every table.
-- Invented data only. The test sets PRAGMA user_version itself.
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
INSERT INTO "assessments" VALUES(1,1,'midterm','Midterm','2027-01-09T09:00',25.0,'upcoming',NULL,NULL,'unknown','','',NULL,NULL,NULL,1,'',0,NULL,NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "assessments" VALUES(2,2,'other','Old quiz','2026-12-11T09:00',5.0,'graded',8.0,10.0,'unknown','','',NULL,NULL,NULL,1,'',0,NULL,NULL,'2026-12-31T18:25','2026-12-31T18:25');
CREATE TABLE assistant_log (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL DEFAULT 'tell', text TEXT NOT NULL DEFAULT '', engine TEXT, model TEXT, ms INTEGER, status TEXT NOT NULL DEFAULT 'pending', source_ref TEXT UNIQUE, source TEXT, proposal TEXT, applied TEXT, undo TEXT, applied_at TEXT, undone_at TEXT);
INSERT INTO "assistant_log" VALUES(1,'2026-12-31T18:25','tell','Skip CS 101 Lecture, Sun 27 Dec','calendar',NULL,NULL,'applied',NULL,NULL,'{"reply": null, "question": null, "items": [{"key": "1", "op": "skip_occurrence", "said": null, "fields": {"target": {"source": "event", "id": 1}, "date": "2026-12-27"}}]}','[{"key": "1", "op": "skip_occurrence", "ref": {"table": "event_exceptions", "id": 1, "event_id": 1, "date": "2026-12-27"}, "summary": "Skip CS 101 Lecture, Sun 27 Dec"}]','[{"key": "1", "op": "skip_occurrence", "summary": "Skip CS 101 Lecture, Sun 27 Dec", "undo": {"name": "CS 101 Lecture on Sun 27 Dec", "event_id": 1, "date": "2026-12-27", "before": null, "after": {"id": 1, "event_id": 1, "date": "2026-12-27", "action": "skip", "new_start": null, "new_end": null, "note": "", "created_at": "2026-12-31T18:25", "updated_at": "2026-12-31T18:25"}}, "undone": false}]','2026-12-31T18:25',NULL);
INSERT INTO "assistant_log" VALUES(2,'2026-12-30T08:00','tell','quiz friday',NULL,NULL,NULL,'applied',NULL,NULL,'[]','[]','[]',NULL,NULL);
CREATE TABLE attendance (
  id INTEGER PRIMARY KEY,
  event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE,
  date TEXT NOT NULL,
  status TEXT NOT NULL,
  note TEXT NOT NULL DEFAULT '',
  UNIQUE(event_id, date)
);
INSERT INTO "attendance" VALUES(1,1,'2027-01-03','absent','ill');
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
  term TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
INSERT INTO "courses" VALUES(1,'CS 101','Programming','lecture','','',3,'#7c8aa5','',NULL,NULL,0,'unknown',NULL,'',0,'','2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "courses" VALUES(2,'MATH 201','Calculus','lecture','','',NULL,'#7c8aa5','',NULL,5,0,'unknown',NULL,'',0,'','2026-12-31T18:25','2026-12-31T18:25');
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
INSERT INTO "day_plans" VALUES('2026-12-31',6,NULL,NULL,'normal','today',3,'','2026-12-31T18:25','2026-12-31T18:25');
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
INSERT INTO "decisions" VALUES(1,'Room booking','',NULL,0,'open',NULL,'ask','','2026-12-31T18:25','2026-12-31T18:25');
CREATE TABLE event_exceptions (id INTEGER PRIMARY KEY, event_id INTEGER NOT NULL REFERENCES events(id) ON DELETE CASCADE, date TEXT NOT NULL, action TEXT NOT NULL CHECK (action IN ('skip', 'move')), new_start TEXT, new_end TEXT, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, updated_at TEXT NOT NULL, UNIQUE(event_id, date));
INSERT INTO "event_exceptions" VALUES(1,1,'2026-12-27','skip',NULL,NULL,'','2026-12-31T18:25','2026-12-31T18:25');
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
  source_uid TEXT,
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL
);
INSERT INTO "events" VALUES(1,'Lecture','academic',1,'lecture','2026-12-17T10:00','2026-12-17T11:00',0,'weekly','[0,2]','2027-03-01','','',1,1,NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "events" VALUES(2,'One-off','',NULL,'event','2027-01-02T15:00','2027-01-02T16:00',0,'none',NULL,NULL,'','',1,0,NULL,'2026-12-31T18:25','2026-12-31T18:25');
CREATE TABLE export_keys (kind TEXT NOT NULL, row_id INTEGER NOT NULL, key TEXT NOT NULL, PRIMARY KEY (kind, row_id));
INSERT INTO "export_keys" VALUES('event',1,'015c12c6b964d18b');
INSERT INTO "export_keys" VALUES('event',2,'b4bdb7bd78c93363');
INSERT INTO "export_keys" VALUES('assessment',1,'96c7b37bbbb4ce30');
INSERT INTO "export_keys" VALUES('assessment',2,'9547a846386decb4');
INSERT INTO "export_keys" VALUES('task',1,'8695a1c590cca028');
INSERT INTO "export_keys" VALUES('task',7,'7959f24130483b40');
INSERT INTO "export_keys" VALUES('task',8,'1cd696dc9c35ac02');
INSERT INTO "export_keys" VALUES('task',6,'975e375283a516bb');
INSERT INTO "export_keys" VALUES('task',2,'1e6b4028319f6461');
INSERT INTO "export_keys" VALUES('task',3,'320e495520b4fce4');
INSERT INTO "export_keys" VALUES('task',4,'fa1e083ba36ddba9');
INSERT INTO "export_keys" VALUES('task',5,'a13b5bcd04a1f379');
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
INSERT INTO "flashcards" VALUES(1,'CS','stack?','LIFO',2.5,0,0,0,'2026-12-31','2026-12-31T18:25');
INSERT INTO "flashcards" VALUES(2,'CS','queue?','FIFO',2.6,1,1,0,'2027-01-01','2026-12-31T18:25');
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
INSERT INTO "focus_sessions" VALUES(1,6,1,'academic','2026-12-30T20:00',25,25,1,'');
CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL);
INSERT INTO "meta" VALUES('seeded_at','2026-12-31T18:25');
INSERT INTO "meta" VALUES('test_marker','kept');
CREATE TABLE moodle_courses (moodle_id INTEGER PRIMARY KEY, shortname TEXT NOT NULL DEFAULT '', fullname TEXT NOT NULL DEFAULT '', course_ids TEXT NOT NULL DEFAULT '[]', ignored INTEGER NOT NULL DEFAULT 0, confirmed INTEGER NOT NULL DEFAULT 0, last_seen TEXT, updated_at TEXT NOT NULL);
INSERT INTO "moodle_courses" VALUES(77,'CS101','Programming','[1]',0,1,NULL,'2026-12-30T08:00');
CREATE TABLE moodle_items (key TEXT PRIMARY KEY, moodle_course_id INTEGER, assessment_id INTEGER REFERENCES assessments(id) ON DELETE SET NULL, last_seen TEXT NOT NULL DEFAULT '{}', updated_at TEXT NOT NULL);
INSERT INTO "moodle_items" VALUES('assign:5',77,1,'{}','2026-12-30T08:00');
CREATE TABLE moodle_runs (id INTEGER PRIMARY KEY, started_at TEXT NOT NULL, finished_at TEXT, status TEXT NOT NULL DEFAULT 'running', progress TEXT NOT NULL DEFAULT '', diff TEXT, errors TEXT NOT NULL DEFAULT '[]');
INSERT INTO "moodle_runs" VALUES(1,'2026-12-30T08:00','2026-12-30T08:00','done','','{}','[]');
CREATE TABLE notifications (id INTEGER PRIMARY KEY, created_at TEXT NOT NULL, kind TEXT NOT NULL, title TEXT NOT NULL, body TEXT NOT NULL DEFAULT '', ref TEXT, shown_at TEXT, result TEXT);
INSERT INTO "notifications" VALUES(1,'2026-12-30T08:00','exam_added','Exam added','Midterm','assessment:1',NULL,NULL);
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
INSERT INTO "opportunities" VALUES(1,'Hackathon','','2027-01-20',10.0,'',3,'pending','','2026-12-31T18:25');
CREATE TABLE people (
  id INTEGER PRIMARY KEY,
  name TEXT NOT NULL,
  role TEXT NOT NULL DEFAULT '',
  portfolio TEXT NOT NULL DEFAULT '',
  email TEXT NOT NULL DEFAULT '',
  notes TEXT NOT NULL DEFAULT ''
);
INSERT INTO "people" VALUES(1,'A Person','Vice','','person@example.com','');
CREATE TABLE resources (
  id INTEGER PRIMARY KEY,
  course_id INTEGER REFERENCES courses(id) ON DELETE CASCADE,
  title TEXT NOT NULL,
  path TEXT NOT NULL,
  kind TEXT NOT NULL DEFAULT 'file'
);
INSERT INTO "resources" VALUES(1,1,'Syllabus','https://example.com/s.pdf','link');
CREATE TABLE reviews (
  id INTEGER PRIMARY KEY,
  week_start TEXT NOT NULL,
  answers TEXT NOT NULL DEFAULT '{}',
  stop_doing TEXT NOT NULL DEFAULT '',
  created_at TEXT NOT NULL,
  updated_at TEXT NOT NULL,
  UNIQUE(week_start)
);
INSERT INTO "reviews" VALUES(1,'2026-12-21','{}','late nights','2026-12-31T18:25','2026-12-31T18:25');
CREATE TABLE runway (assessment_id INTEGER PRIMARY KEY REFERENCES assessments(id) ON DELETE CASCADE, due TEXT NOT NULL, wanted INTEGER NOT NULL DEFAULT 0, planned INTEGER NOT NULL DEFAULT 0, created_at TEXT NOT NULL, updated_at TEXT NOT NULL);
INSERT INTO "runway" VALUES(1,'2027-01-09T09:00',4,4,'2026-12-31T18:25','2026-12-31T18:25');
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
INSERT INTO "settings" VALUES('prayer_city','""');
INSERT INTO "settings" VALUES('prayer_lat','null');
INSERT INTO "settings" VALUES('prayer_lon','null');
INSERT INTO "settings" VALUES('prayer_method','"mwl"');
INSERT INTO "settings" VALUES('prayer_asr','"standard"');
INSERT INTO "settings" VALUES('week_start','1');
INSERT INTO "settings" VALUES('class_days','[1, 2, 3, 4, 5]');
INSERT INTO "settings" VALUES('term_end','""');
INSERT INTO "settings" VALUES('weekly_targets','{"academic_blocks": [5, 8], "club_blocks": [0, 0], "skill_sessions": [0, 0], "planning_min": 15}');
INSERT INTO "settings" VALUES('reminder_leads','{"exam": [4320, 1440, 120], "quiz": [1440, 120], "assignment": [2880, 720, 120], "lecture": [15], "default": [60]}');
INSERT INTO "settings" VALUES('review_day','0');
INSERT INTO "settings" VALUES('allowed_roots','[]');
INSERT INTO "settings" VALUES('onboarding','{"items": [{"key": "lecture_times", "label": "Add your courses and their lecture and lab times", "link": "#/courses", "done": false}, {"key": "deadlines", "label": "Add upcoming deadlines (or import a calendar .ics)", "link": "#/triage", "done": false}, {"key": "dn_absences", "label": "Set absence limits and record absences so far", "link": "#/triage", "done": false}, {"key": "grades", "label": "Record current grades or standing", "link": "#/triage", "done": false}, {"key": "sleep_focus", "label": "Check your sleep, wake and focus hours", "link": "#/settings", "done": false}, {"key": "club_people", "label": "Add your club or organisation contacts", "link": "#/club", "done": false}], "dismissed": false}');
INSERT INTO "settings" VALUES('theme','"auto"');
INSERT INTO "settings" VALUES('windows_notifications','false');
INSERT INTO "settings" VALUES('career','{"goals": [], "habit": {"name": "", "minutes_per_week": 25}}');
INSERT INTO "settings" VALUES('club','{"teams": ["Events", "Marketing", "Partnerships", "Finance"]}');
INSERT INTO "settings" VALUES('assistant','{"enabled": false, "model": "qwen3:8b", "submit_on_pause": false}');
INSERT INTO "settings" VALUES('email','{"enabled": false, "source": "outlook_classic", "days": 3}');
INSERT INTO "settings" VALUES('trusted_email_domains','[]');
INSERT INTO "settings" VALUES('profile_name','"Test Student éا"');
INSERT INTO "settings" VALUES('university','""');
INSERT INTO "settings" VALUES('student_id','""');
INSERT INTO "settings" VALUES('programme','""');
INSERT INTO "settings" VALUES('moodle_url','""');
INSERT INTO "settings" VALUES('modules','{"club": false, "career": false, "research": false, "prayer": false}');
INSERT INTO "settings" VALUES('setup_done','true');
INSERT INTO "settings" VALUES('role','"student"');
INSERT INTO "settings" VALUES('hidden_pages','[]');
INSERT INTO "settings" VALUES('term_name','""');
INSERT INTO "settings" VALUES('term_start','""');
INSERT INTO "settings" VALUES('past_terms','[]');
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
INSERT INTO "tasks" VALUES(1,'Prepare: Midterm','academic',1,1,'exam_prep','2027-01-09T09:00',5,50,'todo',NULL,NULL,0,'none',NULL,'',0,'engine',NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "tasks" VALUES(2,'Study for Midterm (1 of 4)','academic',1,1,'study','2027-01-02T23:59',4,50,'todo','2027-01-02',NULL,0,'none',NULL,'',0,'engine',NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "tasks" VALUES(3,'Study for Midterm (2 of 4)','academic',1,1,'study','2027-01-04T23:59',4,50,'todo','2027-01-04',NULL,0,'none',NULL,'',0,'engine',NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "tasks" VALUES(4,'Study for Midterm (3 of 4)','academic',1,1,'study','2027-01-06T23:59',4,50,'todo','2027-01-06',NULL,0,'none',NULL,'',0,'engine',NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "tasks" VALUES(5,'Study for Midterm (4 of 4)','academic',1,1,'study','2027-01-08T23:59',4,50,'todo','2027-01-08',NULL,0,'none',NULL,'',0,'engine',NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "tasks" VALUES(6,'Read chapter 3','academic',1,NULL,'other',NULL,2,45,'todo','2027-01-01',NULL,0,'none',NULL,'line one
line two ''quoted''',1,'manual',NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "tasks" VALUES(7,'Weekly review','academic',NULL,NULL,'other',NULL,2,25,'todo',NULL,NULL,0,'weekly',4,'',0,'manual',NULL,'2026-12-31T18:25','2026-12-31T18:25');
INSERT INTO "tasks" VALUES(8,'Finished thing','academic',NULL,NULL,'other',NULL,2,25,'done',NULL,NULL,0,'none',NULL,'',0,'manual','2026-12-31T18:25','2026-12-31T18:25','2026-12-31T18:25');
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
