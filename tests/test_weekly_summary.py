"""The weekly admin summary: counts and reference codes, no message text, appended to a log file."""

import json
from datetime import datetime, timedelta, timezone

from chatbot.models import RedactedText
from chatbot.reports.weekly import render, summarize, write
from chatbot.tracing.store import TraceStore

SECRET = "Member-5 said the hours are unclear tonight"  # must never appear in the summary


def _future():
    return (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat()


def _seed(store):
    options = RedactedText.mint(json.dumps([{"label": "Squad 34 has no crew 1800-2000", "commands": []}]))
    store.open_clarification("A1B2", "t1", "34", "Member-5", options, _future())
    store.close_clarification("A1B2", "applied", 1)
    store.open_clarification("C3D4", "t2", "35", "Member-6", options, _future())
    store.close_clarification("C3D4", "other", 3)
    store.open_clarification("E5F6", "t3", "42", "Member-7", options, _future())
    store.close_clarification("E5F6", "no_action", 2)
    store.record_admin_reply(status="enqueued", ref="A1B2", option=1, trace_id="admin-1")
    store.record_admin_reply(status="not_a_choice")
    store.start_trace("s1", "admin", "555", "x")
    with store.step("s1", "admin_turn") as s:
        s.output = {"read_by": "parser", "result": "confirm"}
    with store.step("s1", "admin_turn") as s:
        s.output = {"read_by": "model", "result": "confirm"}
    with store.step("s1", "admin_turn") as s:
        s.output = {"result": "not_understood", "tried": "model"}


def test_the_summary_counts_questions_outcomes_and_how_commands_were_read(tmp_path):
    store = TraceStore(tmp_path / "w.db")
    _seed(store)
    summary = summarize(store, days=7)
    assert summary["questions"]["total"] == 3
    assert summary["questions"]["by_status"] == {"applied": 1, "other": 1, "no_action": 1}
    assert summary["overrides_other"] == 1 and summary["declined_no_action"] == 1
    assert summary["chosen_option"] == {1: 1, 3: 1, 2: 1}
    assert summary["replies"] == {"enqueued": 1, "not_a_choice": 1}
    assert summary["commands"]["read_by"] == {"parser": 1, "model": 1}
    assert summary["commands"]["results"] == {"confirm": 2, "not_understood": 1}


def test_the_summary_leaves_out_message_text(tmp_path):
    store = TraceStore(tmp_path / "w2.db")
    _seed(store)
    text = render(summarize(store, days=7), threshold=1.0)
    assert SECRET not in text and "Squad 34 has no crew" not in text
    assert "A1B2 (applied)" in text and "Questions raised: 3" in text


def test_the_summary_is_appended_with_a_time_stamp(tmp_path):
    path = tmp_path / "logs" / "weekly-summary.log"
    write(path, "first\n")
    write(path, "second\n")
    lines = path.read_text().splitlines()
    assert lines.count("first") == 1 and lines.count("second") == 1
    assert sum(1 for line in lines if line.startswith("--- written ")) == 2


def test_an_over_threshold_summary_says_so(tmp_path):
    store = TraceStore(tmp_path / "w3.db")
    text = render(summarize(store, days=7), threshold=-1.0)  # any spend, even none, is over a negative threshold
    assert "OVER THRESHOLD: investigate admin use" in text
    assert "Admin model spend: $0.0000 of $-1.00 threshold" in text
