"""Webhook target: validate, filter PII, trace, enqueue.

The same route serves live GroupMe callbacks and the replay tool (header X-Source: replay).
Raw message text lives only in this function's memory. Nothing logs it, and the validation error
handler does not echo request bodies.
"""

import logging
import re
import secrets
from datetime import datetime, timezone

from fastapi import FastAPI, Header, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse

from chatbot.agent.admin_command import looks_like_request, parse, split_ref
from chatbot.config import Settings, load_allowlist, load_roster
from chatbot.models import Event, GroupMeCallback, admin_choice_text
from chatbot.pii.filter import PiiFilter
from chatbot.sqs import SqsPublisher, make_client
from chatbot.tracing.store import TraceStore

log = logging.getLogger("ingest")
SOURCES = {"live", "replay"}
# The admin replies with a number, optionally after the 4-character reference code: "7F3A 2" or "2".
# Anything after the number is a note for the record. It is counted, not acted on: only the option is applied.
YES = re.compile(r"^\s*(?:(?P<ref>[A-Za-z0-9]{4})\s+)?(?P<yes>y|yes)\s*[.!]?\s*$", re.IGNORECASE)
ADMIN_REPLY = re.compile(r"^\s*(?:(?P<ref>[A-Za-z0-9]{4})\s+)?(?P<option>\d{1,2})(?:\s+(?P<note>.*))?\s*$", re.DOTALL)


def _admin_turn(payload, store, publisher, x_source, pii):
    """A message from the admin that is not a number choice: a YES, a command for a pending question, or an ad-hoc
    command. Anything else is dropped without a trace. The agent decides what to say back."""
    now = datetime.now(timezone.utc).isoformat()
    text = (payload.text or "").strip()
    pendings = store.open_pendings(now)
    open_refs = {p["ref"] for p in pendings}
    yes = YES.match(text)
    if yes:
        kind, ref = "confirm", (yes.group("ref") or "").upper() or None
    elif pendings:
        ref, _ = split_ref(text, open_refs)
        kind = "command"
    else:
        ref, body = split_ref(text, open_refs)
        if parse(body, payload.sent_at.date()) is None and not looks_like_request(body):
            return {"status": "not_a_choice", "ref": None, "option": None}
        kind = "adhoc"
    result = pii.apply(text, payload.name, require_signal=False)  # admin text is filtered too: the model never sees raw text
    if not result.allowed:
        return {"status": "filtered", "ref": None, "option": None}
    source = "replay" if x_source == "replay" else "admin"
    trace_id = f"admin-{payload.id}"
    if not store.start_trace(trace_id, source, payload.sender_id, payload.sent_at.isoformat()):
        return {"status": "duplicate", "trace_id": trace_id, "ref": ref, "option": None}
    squad = None
    if ref:
        found = store.get_pending(ref)
        squad = found["squad"] if found else None
    event = Event(trace_id=trace_id, source=source, group_id=payload.group_id, sender_id=payload.sender_id,
                  member=None, squad=squad, sent_at=payload.sent_at, text=result.text, pii_outcome=result.outcome.value,
                  admin_turn={"kind": kind, "ref": ref})
    try:
        publisher.publish(event)
    except Exception:
        store.set_status(trace_id, "enqueue_failed")
        log.exception("trace=%s admin turn enqueue failed", trace_id)
        raise HTTPException(status_code=503, detail="queue unavailable")
    store.set_status(trace_id, "enqueued")
    return {"status": "enqueued", "trace_id": trace_id, "ref": ref, "option": None, "turn": kind}


def _admin_reply(payload, store, publisher, x_source="live", pii=None):
    """A message in the admin group. Only a valid choice for an open question is queued; anything else is dropped."""
    if payload.system or payload.sender_type == "bot":
        return {"status": "ignored"}
    match = ADMIN_REPLY.match(payload.text or "")
    if not match:
        return _admin_turn(payload, store, publisher, x_source, pii)
    now = datetime.now(timezone.utc).isoformat()
    if match.group("ref"):
        record = store.get_clarification(match.group("ref").upper())
        if record is None or record["status"] != "open" or record["expires_at"] <= now:
            return {"status": "closed_or_unknown", "ref": match.group("ref").upper(), "option": None}
    else:
        open_questions = store.open_clarifications(now)
        if len(open_questions) != 1:
            return {"status": "needs_reference", "open_questions": len(open_questions), "ref": None, "option": None}
        record = open_questions[0]
    option = int(match.group("option"))
    if not 1 <= option <= len(record["options"]) + 2:  # the options, then No action, then Other
        return {"status": "invalid_option", "ref": record["ref"], "option": option}
    trace_id = f"admin-{payload.id}"
    source = "replay" if x_source == "replay" else "admin"  # a test reply stays in the test system
    if not store.start_trace(trace_id, source, payload.sender_id, payload.sent_at.isoformat()):
        return {"status": "duplicate", "trace_id": trace_id, "ref": record["ref"], "option": option}
    event = Event(trace_id=trace_id, source=source, group_id=payload.group_id, sender_id=payload.sender_id,
                  member=record["member"], squad=record["squad"], sent_at=payload.sent_at,
                  text=admin_choice_text(option, record["ref"]), pii_outcome="pass",
                  admin_choice={"ref": record["ref"], "option": option,
                                "note_length": len(match.group("note") or "")})
    try:
        publisher.publish(event)
    except Exception:
        store.set_status(trace_id, "enqueue_failed")
        log.exception("trace=%s admin choice enqueue failed", trace_id)
        raise HTTPException(status_code=503, detail="queue unavailable")
    store.set_status(trace_id, "enqueued")
    return {"status": "enqueued", "trace_id": trace_id, "ref": record["ref"], "option": option,
            "note_length": len(match.group("note") or "")}


def create_app(settings=None, store=None, publisher=None, roster=None, pii=None) -> FastAPI:
    settings = settings or Settings.from_env()
    store = store or TraceStore()
    roster = roster or load_roster(settings.roster_path)
    pii = pii or PiiFilter(load_allowlist(), roster.name_tokens())
    publisher = publisher or SqsPublisher(make_client(settings), settings.queue_url)

    app = FastAPI(title="chatbot ingest")

    @app.exception_handler(RequestValidationError)
    async def _invalid(request: Request, exc: RequestValidationError):
        # The default handler echoes the offending input, which could be message text.
        return JSONResponse({"status": "invalid", "fields": [".".join(map(str, e["loc"])) for e in exc.errors()]}, status_code=422)

    @app.get("/healthz")
    def healthz():
        return {"ok": True}

    @app.post("/webhook")
    def webhook(payload: GroupMeCallback, token: str | None = Query(None), x_source: str = Header("live")):
        if settings.webhook_token and not (token and secrets.compare_digest(token, settings.webhook_token)):
            raise HTTPException(status_code=401)
        if x_source not in SOURCES:
            raise HTTPException(status_code=422, detail="X-Source must be live or replay")

        if settings.admin_group_id and payload.group_id == settings.admin_group_id:
            result = _admin_reply(payload, store, publisher, x_source, pii)
            log.info("admin group message: %s", result["status"])  # the text itself is never logged
            if result["status"] != "ignored":  # our own bot posts are not recorded
                store.record_admin_reply(status=result["status"], ref=result.get("ref"), option=result.get("option"),
                                         note_length=result.get("note_length", 0), trace_id=result.get("trace_id"))
            return result

        trace_id = payload.id
        member = roster.lookup(payload.sender_id)
        if not store.start_trace(trace_id, x_source, payload.sender_id, payload.sent_at.isoformat()):
            return {"status": "duplicate", "trace_id": trace_id}

        with store.step(trace_id, "inbound") as s:
            s.output = {
                "source": x_source,
                "sender_type": payload.sender_type,
                "member": member.member if member else None,
                "text_length": len(payload.text or ""),
                "attachments": len(payload.attachments),
            }
        if payload.system or payload.sender_type == "bot":
            store.set_status(trace_id, "ignored")
            return {"status": "ignored", "trace_id": trace_id}

        with store.step(trace_id, "pii_filter") as s:
            # Every message is kept as history, so the scheduling-words check is not applied here.
            # Whether a message needs action is decided later, by the intent check.
            result = pii.apply(payload.text, payload.name, require_signal=False)
            s.output = {
                "outcome": result.outcome.value,
                "reason": result.reason,
                "redactions": result.redactions,
                "text": result.text,
            }
        if not result.allowed:
            store.set_status(trace_id, f"filtered_{result.outcome.value}")
            log.info("trace=%s outcome=%s reason=%s", trace_id, result.outcome.value, result.reason)
            return {"status": result.outcome.value, "trace_id": trace_id}

        if member is not None:
            # Every member message is kept for chat history, replays included (each replay is stored as it is played).
            store.record_message(kind="member", sent_at=payload.sent_at, squad=member.squad, speaker=member.member,
                                 text=result.text, source=x_source, trace_id=trace_id)
        event = Event(
            trace_id=trace_id,
            source=x_source,
            group_id=payload.group_id,
            sender_id=payload.sender_id,
            member=member.member if member else None,
            squad=member.squad if member else None,
            sent_at=payload.sent_at,
            text=result.text,
            pii_outcome=result.outcome.value,
            pii_redactions=result.redactions,
            live_calendar=payload.live_calendar if x_source == "replay" else True,
        )
        try:
            with store.step(trace_id, "enqueue") as s:
                s.output = {"message_id": publisher.publish(event)}
        except Exception:
            store.set_status(trace_id, "enqueue_failed")
            log.exception("trace=%s enqueue failed", trace_id)
            raise HTTPException(status_code=503, detail="queue unavailable")
        store.set_status(trace_id, "enqueued")
        log.info("trace=%s enqueued", trace_id)
        return {"status": "enqueued", "trace_id": trace_id}

    return app
