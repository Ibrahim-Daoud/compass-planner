"""Routes for courses the user teaches. The logic is in ``app/teaching.py``."""

from __future__ import annotations

from app import teaching
from app.api import route


@route("POST", r"/api/teaching/assessments/(\d+)/plan")
def h_teaching_plan(rq, assessment_id):
    return teaching.plan(rq.conn, rq.now, int(assessment_id), rq.json(default={}))
