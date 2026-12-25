"""Tell Compass: from the words the user typed to a stored proposal (V3-DESIGN 2.1).

``interpret`` is the one entry point:  words -> local model (Ollama) -> rule parser -> validator
-> stored proposal. ``_propose`` is the seam: it tries the model first when it is switched on and
up, and uses ``assistant_rules.parse`` when the model is off, slow, unreadable or has nothing
useful. The answer says which engine understood and, after a fallback, why.

Nothing here writes to the planner itself. A proposal is a row in ``assistant_log`` that
``actions.apply_proposal`` turns into changes only after the user presses Apply.
"""

from __future__ import annotations

import re
import sqlite3
import time
from datetime import datetime, timedelta

from app import actions, assistant_prompt, assistant_rules, db, engine, ollama, when
from app import recurrence as rc

ENGINE_PARSER = "parser"
ENGINE_MODEL = "model"
ENGINE_LABELS = {"parser": "Simple parser", "model": "Qwen"}
COMING_SOON_OP = "change_occurrence"      # one day of a weekly event, as the model says it; turned into
                                          # skip/move/restore_occurrence by actions.resolve_occurrence
COMING_SOON_NOTE = "Changing a single day of a weekly event isn't available yet. It's coming soon."
NO_SUCH_BLOCK = "I couldn't find that weekly block on that day, so nothing was changed."
WHICH_ONE = "Which one do you mean?"
MIN_RETRY_SECONDS = 4.0          # a second try after bad JSON needs at least this much of the budget left
HINTS = {
    "disabled": "The model is switched off in Settings.",
    "down": "Ollama isn't running, so the simple parser answers.",
    "not_pulled": "{model} isn't installed in Ollama yet.",
    "cold": "The first request loads the model, which takes a few seconds.",
}
FALLBACK_NOTES = {
    "down": "Ollama isn't running, so the simple parser answered.",
    "not_pulled": "{label} isn't installed in Ollama, so the simple parser answered.",
    "timeout": "{label} took too long, so the simple parser answered.",
    "bad_output": "{label} gave an answer I couldn't read, so the simple parser answered.",
    "invalid": "{label} gave an answer that didn't check out, so the simple parser answered.",
    "partial": "{label} missed part of what you said, so the simple parser answered.",
    "empty": "{label} had nothing to propose, so the simple parser answered.",
    "error": "{label} didn't answer, so the simple parser answered.",
}


def model_label(model: str | None) -> str:
    """``qwen3:8b`` -> ``Qwen 8B``; a name that is not a Qwen tag is shown as it is."""
    found = re.match(r"qwen[\d.]*:(\d+(?:\.\d+)?)b", (model or "").lower())
    return f"Qwen {found.group(1)}B" if found else (model or ENGINE_LABELS[ENGINE_MODEL])


def label_for(engine_name: str, model: str | None) -> str:
    return model_label(model) if engine_name == ENGINE_MODEL else ENGINE_LABELS[engine_name]


def assistant_config(conn: sqlite3.Connection) -> dict:
    config = db.get_settings(conn).get("assistant") or {}
    return {"enabled": bool(config.get("enabled", True)),
            "model": config.get("model") or db.DEFAULT_ASSISTANT["model"],
            "submit_on_pause": bool(config.get("submit_on_pause", False))}


def clean_text(text) -> str:
    """The sentence to understand: a string of 1 to 500 characters."""
    if not isinstance(text, str) or not text.strip():
        raise db.ValidationError("text: is required")
    text = " ".join(text.split())
    if len(text) > actions.MAX_TEXT:
        raise db.ValidationError(f"text: is too long (at most {actions.MAX_TEXT} characters)")
    return text


# --------------------------------------------------------------------------
# The model path
# --------------------------------------------------------------------------

def _fail(reason: str, detail: str = "") -> dict:
    return {"ok": False, "reason": reason, "detail": detail}


def _is_date(value) -> bool:
    try:
        rc.parse_date(value)
        return True
    except (ValueError, TypeError, AttributeError):
        return False


def _reconcile(item: dict, ctx: "assistant_rules.Ctx", text: str, only_item: bool) -> None:
    """The code's reading of the words beats the model's (V3-DESIGN 2.4).

    With exactly one date phrase in what the user said for this action, that phrase's date replaces the
    model's, and a note says so. A prayer-relative time the resolver found replaces a clock time the
    model guessed, and a plain clock time ("at 1" is 13:00) replaces a different one. Everything
    else the model proposed stays; ``actions.validate`` still checks all of it.
    """
    op, fields = item["op"], item["fields"]
    said = item.get("said") or (text if only_item else "")
    if not said or op in ("what_now", "complete_task", "mark_assessment"):
        return
    prepared = ctx.prep(said)
    slots = assistant_rules.Slots(ctx, assistant_rules._cut(prepared, ctx.courses_in(prepared)),
                                  past=(op == "mark_attendance"))
    allowed = assistant_prompt.OP_FIELDS[op]
    notes = item.setdefault("notes", [])
    if op in ("add_assessment", "add_task"):
        _reconcile_course(item, ctx, prepared)
    if op == "add_assessment":
        _reconcile_type(item, assistant_rules._cut(prepared, ctx.courses_in(prepared)))
    if op in ("add_task", "add_event"):
        _reconcile_category(item, ctx, prepared)
    if "date" in allowed and len(slots.dates) == 1:
        entry = slots.dates[0]
        resolved, phrase = entry["date"], entry["text"]
        shown = when.fmt_day(rc.parse_date(resolved))
        if fields.get("date") == resolved:
            notes.append(f'"{phrase}" = {shown}')
        else:
            said_what = when.fmt_day(rc.parse_date(fields["date"])) if _is_date(fields.get("date")) else "no date"
            notes.append(f'"{phrase}" = {shown} (the model said {said_what}).')
            fields["date"] = resolved
        if entry.get("note"):
            notes.append(entry["note"])
    if op == "mark_attendance":
        _reconcile_class(item, ctx, prepared)
    if "time" not in allowed:
        return
    many = any("more than one time" in w for w in slots.notes)
    if slots.time_ref:
        fields["time_ref"] = slots.time_ref
        fields.pop("time", None)
    elif slots.time and not many:
        if fields.get("time") != slots.time:
            notes.append(f'"{slots.time_text}" = {slots.time}')
        fields["time"] = slots.time
        fields.pop("time_ref", None)
        if "end_time" in allowed and slots.end_time:
            fields["end_time"] = slots.end_time
    elif "time_ref" in fields:
        fields.pop("time", None)
    if "weight" in allowed and slots.weight is not None and "weight" not in fields:
        fields["weight"] = slots.weight
    _reconcile_length(item, slots, allowed)


def _reconcile_length(item: dict, slots: "assistant_rules.Slots", allowed: tuple) -> None:
    """"Two hours tomorrow evening": a block runs for the length the user said, and a task takes that long. An end
    that is not after the start (the model's guess against the code's start time) is dropped."""
    op, fields = item["op"], item["fields"]
    if op == "add_task" and slots.duration and "estimate_min" not in fields:
        fields["estimate_min"] = slots.duration
    if op != "add_event" or not fields.get("time") or slots.end_time:
        return
    try:
        start = rc.parse_hm(fields["time"])
    except (ValueError, TypeError, AttributeError):
        return
    if slots.duration:
        end = datetime.combine(datetime.min, start) + timedelta(minutes=slots.duration)
        if end.date() == datetime.min.date():
            fields["end_time"] = f"{end:%H:%M}"
            return
    if fields.get("end_time") and str(fields["end_time"]) <= fields["time"]:
        fields.pop("end_time")


def _reconcile_course(item: dict, ctx: "assistant_rules.Ctx", prepared: str) -> None:
    """A course the user named by code or nickname ("SW 612", "hydraulics", "TS lab") is the course, whatever id
    the model wrote. Two different courses in one clause: the model's choice stays."""
    found = {m["course"]["id"]: m for m in ctx.courses_in(prepared)}
    if len(found) != 1:
        return
    course = next(iter(found.values()))["course"]
    fields = item["fields"]
    if fields.get("course_id") == course["id"]:
        return
    was = ctx.by_id.get(fields.get("course_id"))
    item["notes"].append(f'"{next(iter(found.values()))["text"]}" = {course["code"]}'
                         + (f" (the model said {was['code']})." if was else ""))
    fields["course_id"] = course["id"]


def _reconcile_type(item: dict, words: str) -> None:
    """The kind of graded work the user said ("midterm", "lab report") beats the model's."""
    found = assistant_rules.find_type(words)
    fields = item["fields"]
    if found and found[0] != fields.get("type"):
        was = fields.get("type")
        item["notes"].append(f'"{words[found[2]:found[3]]}" = {found[0].replace("_", " ")}'
                             + (f" (the model said {was.replace('_', ' ')})." if was else ""))
        fields["type"] = found[0]


#: "family" alone is no sign (family law, font family); the family's company or business is.
FAMILY_FIRM = r"family(?:'?s)? (?:company|business)"
CATEGORY_WORDS = (
    ("club", re.compile(r"\bclub\b")),
    ("research", re.compile(r"\b(?:research|ra work|ra hours)\b")),
    ("personal", re.compile(rf"\b(?:gym|bank|errands?|groceries|grocery|dentist|{FAMILY_FIRM}|part-?time job)\b")),
)
LAB_WORK = re.compile(r"\b(?:lab work|the lab|my lab)\b")
WORK_WORDS = re.compile(rf"\b(?:job|lab work|work|{FAMILY_FIRM})\b")


def _reconcile_category(item: dict, ctx: "assistant_rules.Ctx", prepared: str) -> None:
    """Words that only mean one part of the user's life set the category: "club" is club, "research" is
    research, "lab work" with no course named is lab or research work, the gym and the bank are personal.
    Words from two parts, or a course named, leave the model's choice."""
    fields = item["fields"]
    found = {name for name, pattern in CATEGORY_WORDS if pattern.search(prepared)}
    if not ctx.courses_in(prepared) and LAB_WORK.search(prepared):
        found.add("research")
    if item["op"] == "add_event" and WORK_WORDS.search(prepared) and fields.get("kind") in (None, "event"):
        fields["kind"] = "work"                                    # lab hours and a job are work blocks
    if len(found) != 1:
        return
    (name,) = found
    if fields.get("category") != name and not fields.get("course_id"):
        was = fields.get("category")
        item["notes"].append(f"Category: {name}" + (f" (the model said {was})." if was else ""))
        fields["category"] = name


def _reconcile_class(item: dict, ctx: "assistant_rules.Ctx", prepared: str) -> None:
    """"I missed chemistry on Wednesday": the class is the one of that course on that day, whichever event id
    the model copied. Two classes of the course that day (lecture and lab) leave the model's choice."""
    fields = item["fields"]
    found = {m["course"]["id"]: m["course"] for m in ctx.courses_in(prepared)}
    if len(found) != 1 or not _is_date(fields.get("date")):
        return
    course = next(iter(found.values()))
    occurrences = ctx.occurrences(course, rc.parse_date(fields["date"]))
    if len(occurrences) != 1:
        return
    target = {"source": "event", "id": occurrences[0]["event_id"]}
    if fields.get("target") != target:
        item["notes"].append(f"Class: {course['code']} on {when.fmt_day(rc.parse_date(fields['date']))}")
        fields["target"] = target


#: Words that are the request itself, not the thing it points at.
REQUEST_WORDS = re.compile(r"\b(?:move|moved|push|pushed|reschedule|postpone|shift|bump|delay|done|finish|finished|"
                           r"complete|completed|submit|submitted|handed|hand|turned|missed|miss|with|in|it|that|this|one|"
                           r"the|my|a|an)\b")


def _which_one(item: dict, ctx: "assistant_rules.Ctx", prepared: str) -> list | None:
    """Does the user's phrase fit more than one thing? ``None`` when the model's pick is fine, else the
    candidates (possibly an empty list: "move it to Sunday" points at nothing). Uses the same
    matching as the rule parser, so the two agree on what counts as unclear."""
    op, fields = item["op"], item["fields"]
    target = fields.get("target")
    if op not in ("reschedule", "complete_task", "mark_assessment") or not target or assistant_rules._REF.search(prepared):
        return None
    mode = {"reschedule": "reschedule", "complete_task": "done"}.get(op) or ("missed" if fields.get("status") == "missed" else "submitted")
    mentions = ctx.courses_in(prepared)
    course = mentions[0]["course"] if len({m["course"]["id"] for m in mentions}) == 1 else None
    leftover = assistant_rules.Slots(ctx, assistant_rules._cut(prepared, mentions)).leftover()
    words = re.sub(r"\s+", " ", REQUEST_WORDS.sub(" ", leftover)).strip()
    found = assistant_rules.match_targets(ctx, words, assistant_rules._candidates(ctx, mode), course)
    if found.many and any(c.source == target["source"] and c.id == target["id"] for c in found.many):
        return found.many
    if not assistant_rules._query_tokens(words)[0] and course is None:
        return []
    return None


def _clause_per_action(count: int, ctx: "assistant_rules.Ctx", text: str) -> list[str] | None:
    """When the model skipped "said" for several actions: the parser's clauses, if there are as many."""
    pieces = [text[a:b].strip() for a, b, _ in assistant_rules._segments(ctx, text)]
    if len(pieces) == count:
        return pieces
    # The parser only splits where both sides read as requests on their own; "skip tomorrow's lab and poster printing
    # monday from 4 to 6" has no verb on the right. Without a clause per action the code can't check the model's
    # dates, so fall back to a plain split at "and" / "then" when it gives exactly one piece per action.
    plain = [p.strip(" ,.") for p in re.split(r"\b(?:and then|and also|and|then)\b", text) if p.strip(" ,.")]
    return plain if len(plain) == count else None


def _weekly_move(item: dict, ctx: "assistant_rules.Ctx") -> dict:
    """A ``reschedule`` of a weekly event ("move tomorrow's lab to after Isha") means one day of it: the series
    itself is never moved from a sentence. It becomes a ``change_occurrence`` move on the day the user's words name."""
    fields = item["fields"]
    target = fields.get("target") or {}
    if item["op"] != "reschedule" or target.get("source") != "event":
        return item
    event = next((e for e in ctx.events if e["id"] == target.get("id") and e["recurrence"] == "weekly"), None)
    if event is None:
        return item
    named = when.parse_phrase(item.get("said") or "", ctx.now, ctx.settings)["dates"]
    day = named[0]["date"] if named else fields.get("date") or rc.fmt_date(ctx.today)
    moved = {"event_title": event["title"], "date": day, "action": "move",
             "new_start": fields.get("time") or fields.get("time_ref")}
    if fields.get("said"):
        moved["said"] = fields["said"]
    return {"op": COMING_SOON_OP, "fields": moved, "said": item.get("said"), "notes": list(item["notes"])}


def _items_from(parsed: dict, ctx: "assistant_rules.Ctx", text: str, check: bool = True) -> tuple[list[dict], list | None]:
    """``(items, unclear)``: the model's actions with the code's checks applied, and, if one of them points at
    something the words do not settle, the candidates (else ``None``)."""
    items, unclear = [], None
    acts = parsed["actions"][:actions.MAX_ACTIONS]
    only = len(acts) == 1
    clauses = _clause_per_action(len(acts), ctx, text) if len(acts) > 1 and not all(a.get("said") for a in acts) else None
    for n, action in enumerate(acts):
        said = action.get("said") or (text if only else (clauses[n] if clauses else None))
        fields = dict(action["fields"])
        if said:
            fields["said"] = said
        item = {"op": action["op"], "fields": fields, "said": said, "notes": []}
        if check:
            item = _weekly_move(item, ctx)
        if check and said:
            _reconcile(item, ctx, text, only)
            found = _which_one(item, ctx, ctx.prep(said))
            if found is not None and unclear is None:
                unclear = found
        if item["op"] == COMING_SOON_OP and check:
            item, ask = _occurrence_item(item, ctx)
            if ask and unclear is None:
                unclear = []                                       # two blocks fit, or none was named: the parser asks
        items.append(item)
    return items, unclear


def _clock(value) -> str | None:
    """``HH:MM`` from what the model wrote ("17:00" or "2026-10-16T17:00"); a prayer time_ref passes through."""
    if not value:
        return None
    text = str(value).strip()
    if re.fullmatch(r"(?:before|at|after)_\w+", text):
        return text
    m = re.search(r"(\d{1,2}):(\d{2})$", text)
    return f"{int(m[1]):02d}:{m[2]}" if m else None


def _occurrence_item(item: dict, ctx: "assistant_rules.Ctx") -> tuple[dict, bool]:
    """Turn the model's ``change_occurrence`` into the real one-day op through ``actions.resolve_occurrence``,
    which decides what "lab", "job" or "SW 610 lecture" means. ``(item, ask)``: ``ask`` when several blocks fit
    or none was named, so the parser can offer buttons."""
    f = item["fields"]
    words = f.get("event_title") or item.get("said") or ""
    if not words.strip() or words.strip().lower() in ("it", "that", "this"):
        return item, True
    action = f.get("action") if f.get("action") in ("skip", "move", "restore") else "skip"
    # A title copied from EVENTS names exactly one block: never let the loose matching swap in another one
    # ("Lab hours" on a day it doesn't happen must not become the course lab).
    exact = [e["id"] for e in ctx.events if e["recurrence"] == "weekly" and e["title"].lower() == words.strip().lower()]
    found = actions.resolve_occurrence(ctx.conn, ctx.now, words, f.get("date") or rc.fmt_date(ctx.today), action,
                                       new_time=_clock(f.get("new_start")), new_end=_clock(f.get("new_end")),
                                       event_id=exact[0] if len(exact) == 1 else None)
    if found.get("op"):
        fields = dict(found["fields"])
        if f.get("said"):
            fields["said"] = f["said"]
        return {"op": found["op"], "fields": fields, "said": item["said"], "notes": list(item["notes"])}, False
    if found.get("candidates"):
        return item, True
    return {"op": "say", "fields": {"reply": found.get("reply") or NO_SUCH_BLOCK}, "said": item["said"], "notes": []}, False


def model_propose(conn: sqlite3.Connection, now: datetime, text: str, model: str, state: dict | None = None) -> dict:
    """Ask the local model. Never raises.

    ``{ok: True, result, raw, ms, attempts, prompt_tokens, output_tokens}`` or ``{ok: False, reason,
    detail}`` with reason ``down``, ``not_pulled``, ``timeout``, ``bad_output`` or ``error``.
    ``result`` is ``{items, reply, question, choices}``, checked for shape and with the code's dates
    and times applied, but not yet for meaning: that is ``actions.validate``'s job. ``state`` is an
    ``ollama.status`` result when the caller already has one.
    """
    state = state or ollama.status_or_start(model)         # D18: starts Ollama if it is installed but not running
    if not state["up"]:
        return _fail("down", state.get("detail", ""))
    if not state["pulled"]:
        return _fail("not_pulled")
    deadline = time.monotonic() + (ollama.WARM_TIMEOUT if state["loaded"] else ollama.LOAD_TIMEOUT)
    ctx = assistant_rules.Ctx(conn, now)
    spoken = ctx.prep(text) or text                  # lower case, no fillers, "SW six twelve" as "sw 612"
    messages = assistant_prompt.build_messages(conn, now, spoken)
    problem = ""
    for attempt in (1, 2):
        remaining = deadline - time.monotonic()
        if attempt == 2 and remaining < MIN_RETRY_SECONDS:
            break
        options = None if attempt == 1 else {"temperature": 0.3, "seed": 11}     # the same words would give the same answer
        reply = ollama.chat(model, messages, assistant_prompt.SCHEMA, timeout=max(remaining, 1.0), options=options)
        if not reply["ok"]:
            reason = reply["reason"] if reply["reason"] in ("timeout", "not_pulled", "down") else "error"
            return _fail(reason, reply["detail"])
        try:
            parsed = assistant_prompt.parse_output(reply["content"])
        except assistant_prompt.BadOutput as exc:
            problem = str(exc)
            continue
        items, unclear = _items_from(parsed, ctx, text)
        says = [i for i in items if i["op"] == "say"]
        items = [i for i in items if i["op"] not in ("say", COMING_SOON_OP)]
        said_back = parsed["reply"] if not items else None
        if says and not items:
            said_back = says[0]["fields"]["reply"]
        result = {"items": items, "coming": [], "reply": said_back,
                  "question": None if items else parsed["question"], "choices": []}
        if says and not items:
            result["refused"] = True                              # Compass answered instead of changing something
        if unclear is not None:                                    # the words fit more than one thing: ask, don't guess
            result.update(items=[], coming=[], reply=None, question=WHICH_ONE, ambiguous=unclear)
        raw = _items_from(parsed, ctx, text, check=False)[0]       # what the model said before the code's checks
        return {"ok": True, "result": result, "raw": raw, "ms": reply["ms"], "attempts": attempt,
                "prompt_tokens": reply["prompt_tokens"], "output_tokens": reply["output_tokens"]}
    return _fail("bad_output", problem)


def _fallback_note(reason: str, model: str) -> str | None:
    template = FALLBACK_NOTES.get(reason)
    return template.format(label=model_label(model), model=model) if template else None


def _valid_count(conn: sqlite3.Connection, now: datetime, items: list[dict]) -> int:
    return sum(1 for i in items if actions.validate(i["op"], i["fields"], conn, now)["ok"])


def _useful(result: dict) -> bool:
    return bool(result["items"] or result["question"])


def _propose(conn: sqlite3.Connection, now: datetime, text: str) -> tuple[str, str | None, dict]:
    """``(engine, model, result)`` where result is ``{items, reply, question, choices}``
    and, after a fallback, ``fallback`` (a short note for the card).

    The model goes first when it is on and up. The parser answers when the model is off, down,
    slow or unreadable, and when the parser does better: a sentence that names an id ("move task
    #7 to Sunday", from a question's buttons), an answer where every action fails validation, or
    no proposal at all.
    """
    config = assistant_config(conn)
    model = config["model"]
    if not config["enabled"]:
        return ENGINE_PARSER, None, assistant_rules.parse(text, conn, now)
    if assistant_rules._REF.search(text.lower()):                    # an id is exact: the parser reads it
        parsed = assistant_rules.parse(text, conn, now)
        if _useful(parsed):
            return ENGINE_PARSER, None, parsed
    attempt = model_propose(conn, now, text, model)
    if not attempt["ok"]:
        parsed = assistant_rules.parse(text, conn, now)
        parsed["fallback"] = _fallback_note(attempt["reason"], model)
        return ENGINE_PARSER, None, parsed
    result = attempt["result"]
    if result.get("ambiguous") is not None:
        parsed = assistant_rules.parse(text, conn, now)            # it can offer the candidates as buttons
        return (ENGINE_PARSER, None, parsed) if parsed["question"] else (ENGINE_MODEL, model, result)
    if result["items"] and _valid_count(conn, now, result["items"]):
        parsed = assistant_rules.parse(text, conn, now)
        got = len(result["items"]) + len(result["coming"])
        if (len(parsed["items"]) > got and not parsed["question"]
                and _valid_count(conn, now, parsed["items"]) == len(parsed["items"])):
            parsed["fallback"] = _fallback_note("partial", model)  # the model left part of the sentence out
            return ENGINE_PARSER, None, parsed
        return ENGINE_MODEL, model, result
    if (result["question"] or result["coming"] or result.get("refused")) and not result["items"]:
        return ENGINE_MODEL, model, result
    parsed = assistant_rules.parse(text, conn, now)
    if result["items"]:                                              # every action failed validation
        if parsed["question"] or (parsed["items"] and _valid_count(conn, now, parsed["items"])):
            parsed["fallback"] = _fallback_note("invalid", model)
            return ENGINE_PARSER, None, parsed
        return ENGINE_MODEL, model, result                           # show the model's, with its errors
    if _useful(parsed):                                              # the model proposed nothing
        parsed["fallback"] = _fallback_note("empty", model)
        return ENGINE_PARSER, None, parsed
    if result["reply"]:
        return ENGINE_MODEL, model, result
    parsed["fallback"] = _fallback_note("empty", model)
    return ENGINE_PARSER, None, parsed


def status(conn: sqlite3.Connection) -> dict:
    """What is available right now (V3-DESIGN 2.8): Ollama's real state, from two quick local calls
    (``/api/tags`` and ``/api/ps``, 0.5 s each). ``engine`` is the one a request would use."""
    config = assistant_config(conn)
    state = ollama.status(config["model"])
    engine_name = ENGINE_MODEL if config["enabled"] and state["up"] and state["pulled"] else ENGINE_PARSER
    if not config["enabled"]:
        hint = HINTS["disabled"]
    elif not state["up"]:
        hint = HINTS["down"]
    elif not state["pulled"]:
        hint = HINTS["not_pulled"].format(model=config["model"])
    elif not state["loaded"]:
        hint = HINTS["cold"]
    else:
        hint = None
    return {"ollama": "up" if state["up"] else "down", "engine": engine_name,
            "label": label_for(engine_name, config["model"]), "model": config["model"],
            "pulled": state["pulled"], "loaded": state["loaded"], "enabled": config["enabled"], "hint": hint}


def _coming_summary(item: dict) -> str:
    f = item["fields"]
    name = f.get("event_title") or "this event"
    day = f" on {when.fmt_day(rc.parse_date(f['date']))}" if _is_date(f.get("date")) else ""
    if f.get("action") == "move":
        span = "-".join(t for t in (f.get("new_start"), f.get("new_end")) if t)
        return f"Move {name}{day}" + (f" to {span}" if span else "")
    return f"Skip {name}{day}"


def coming_rows(coming: list[dict], first_key: int) -> list[dict]:
    """Rows for ``change_occurrence`` requests: shown in the preview but never stored or applied, so
    they are no error and no change. They say the feature is coming."""
    return [{"key": str(first_key + n), "op": COMING_SOON_OP, "said": item.get("said"), "fields": item["fields"],
             "summary": _coming_summary(item), "warnings": [], "notes": [*item.get("notes", []), COMING_SOON_NOTE],
             "error": None, "checked": False, "coming_soon": True} for n, item in enumerate(coming)]


def what_now(conn: sqlite3.Connection, now: datetime) -> dict:
    """The answer to "what should I do now": the day's picks and why, straight from the engine.
    Compass ranks; the words never do."""
    data = db.load_data(conn)
    settings = data["settings"]
    day = engine.logical_date(now, settings)
    payload = engine.today_payload(day, now, data)
    minutes = int(engine.setting(settings, "block_min"))
    picks = []
    for lane in ("academic", "commitment", "optional"):
        pick = (payload.get("picks") or {}).get(lane)
        if not pick or pick.get("done"):
            continue
        task = pick["task"]
        picks.append({"task_id": task["id"], "title": task["title"], "course_code": pick.get("course_code"),
                      "category": task["category"], "due": task.get("due"), "lane": lane,
                      "reasons": list(pick.get("reasons") or [])[:3], "minutes": minutes})
    return {"date": payload["date"], "mode": payload.get("mode"), "load": (payload.get("load") or {}).get("level"),
            "picks": picks, "note": payload.get("optional_paused")}


def interpret(conn: sqlite3.Connection, now: datetime, text) -> dict:
    """Understand ``text`` and store the result as a pending proposal.

    Returns ``{proposal_id, engine, model, ms, reply, question, choices, items, answer?}`` where
    ``items`` are ``{key, op, said, summary, fields, warnings, notes, error, checked}``. A reply,
    a question or a "what now" answer has no changes to apply, so its proposal is closed at once.
    """
    from app import announce                                        # announce uses this module: import it late
    if announce.is_paste(text):                                     # an email or announcement pasted in (4.2)
        return announce.interpret_paste(conn, now, text)
    text = clean_text(text)
    started = time.perf_counter()
    engine_name, model, result = _propose(conn, now, text)          # can take seconds: no write is open yet
    ms = int((time.perf_counter() - started) * 1000)
    actions.dismiss_stale(conn, now)
    items = result["items"][:actions.MAX_ACTIONS]
    log_id = actions.create_proposal(
        conn, now, "tell", text, [{"op": i["op"], "fields": i["fields"], "said": i.get("said")} for i in items],
        engine_name=engine_name, model=model, ms=ms, reply=result.get("reply"), question=result.get("question"))
    shown = actions.proposal_items(conn, now, log_id)
    for row, item in zip(shown, items):
        row["notes"] = list(dict.fromkeys([*item.get("notes", []), *row["notes"]]))
    answer = None
    if any(row["op"] == "what_now" for row in shown):
        answer = what_now(conn, now)
    changes = [row for row in shown if actions.OPS[row["op"]].changes]
    shown = shown + coming_rows(result.get("coming") or [], len(shown) + 1)
    if not changes:
        actions.dismiss_proposal(conn, log_id)          # nothing to apply, so nothing to wait for
    response = {"proposal_id": log_id, "engine": engine_name, "label": label_for(engine_name, model), "model": model,
                "ms": ms, "reply": result.get("reply"), "question": result.get("question"),
                "choices": result.get("choices") or [], "items": shown, "can_apply": bool(changes),
                "fallback": result.get("fallback")}
    if answer is not None:
        response["answer"] = answer
    return response
