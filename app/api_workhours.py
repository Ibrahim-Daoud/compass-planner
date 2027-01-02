"""Routes for work hours. The logic is in ``app/workhours.py``."""

from __future__ import annotations

from datetime import timedelta

from app import db, localtime, workhours
from app.api import Response, json_response, route


def _now(rq):
    """The wall time now, marked when it is the second reading of an hour that a clock change repeats: the clock
    drops that, and the real time tells."""
    wall = rq.app.exact_clock()
    again = wall.replace(fold=1)
    return again if abs(localtime.to_utc(again) - localtime.now_utc()) < timedelta(minutes=5) else wall


@route("GET", r"/api/work")
def h_work(rq):
    return workhours.overview(rq.conn, _now(rq))


@route("POST", r"/api/work/workplaces")
def h_workplace_create(rq):
    return json_response(db.insert_row(rq.conn, "workplaces", rq.json(), rq.now), 201)


@route("PATCH", r"/api/work/workplaces/(\d+)")
def h_workplace_patch(rq, workplace_id):
    return workhours.update_workplace(rq.conn, rq.now, int(workplace_id), rq.json())


@route("DELETE", r"/api/work/workplaces/(\d+)")
def h_workplace_delete(rq, workplace_id):
    workhours.delete_workplace(rq.conn, int(workplace_id), rq.query.get("force") == "1")
    return {"deleted": True, "id": int(workplace_id)}


@route("GET", r"/api/work/workplaces/(\d+)/sessions")
def h_workplace_sessions(rq, workplace_id):
    return workhours.list_sessions(rq.conn, int(workplace_id))


@route("POST", r"/api/work/workplaces/(\d+)/import")
def h_workplace_import(rq, workplace_id):
    return workhours.import_backup(rq.conn, rq.now, int(workplace_id), rq.json())


@route("GET", r"/api/work/workplaces/(\d+)/export\.csv")
def h_workplace_csv(rq, workplace_id):
    name, data = workhours.csv_file(rq.conn, int(workplace_id))
    return Response(200, data, "text/csv; charset=utf-8",
                    {"Content-Disposition": f'attachment; filename="{name}"', "Cache-Control": "no-store"})


@route("POST", r"/api/work/sessions")
def h_session_create(rq):
    return json_response(workhours.add_session(rq.conn, rq.now, rq.json()), 201)


@route("POST", r"/api/work/sessions/restore")
def h_session_restore(rq):
    return json_response(workhours.restore_session(rq.conn, rq.now, rq.json()), 201)


@route("PATCH", r"/api/work/sessions/(\d+)")
def h_session_patch(rq, session_id):
    return workhours.update_session(rq.conn, rq.now, int(session_id), rq.json())


@route("DELETE", r"/api/work/sessions/(\d+)")
def h_session_delete(rq, session_id):
    return {"deleted": True, "session": workhours.delete_session(rq.conn, int(session_id))}


@route("POST", r"/api/work/timer/start")
def h_timer_start(rq):
    return json_response(workhours.start_timer(rq.conn, _now(rq), rq.json()), 201)


@route("POST", r"/api/work/timer/pause")
def h_timer_pause(rq):
    return workhours.pause_timer(rq.conn, _now(rq))


@route("POST", r"/api/work/timer/resume")
def h_timer_resume(rq):
    return workhours.resume_timer(rq.conn, _now(rq))


@route("POST", r"/api/work/timer/stop")
def h_timer_stop(rq):
    return json_response(workhours.stop_timer(rq.conn, _now(rq), rq.json(default={})), 201)


@route("DELETE", r"/api/work/timer")
def h_timer_discard(rq):
    workhours.discard_timer(rq.conn, rq.query.get("started_at"))
    return {"deleted": True}
