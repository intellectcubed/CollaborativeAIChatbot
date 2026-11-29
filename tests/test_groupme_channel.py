import json
from datetime import date, datetime

import httpx
import pytest

from chatbot.agent.worker import handle
from chatbot.channels import Channels, OutboundMessage, load_channels
from chatbot.channels.builtin import LogChannel, ReplayChannel
from chatbot.channels.groupme import MAX_LEN, GroupMeChannel, split_text
from chatbot.config import CONFIG_DIR
from chatbot.models import Event, RedactedText
from chatbot.policy import Policy
from chatbot.schedule.mock import MockCalendar
from chatbot.tracing.store import TraceStore
from tests.fakes import FakeLlm, cmd, reply


def msg(text="Which date is that for squad 42?", group_id="g1"):
    return OutboundMessage("t1", group_id, "u", "Member-1", "clarify", RedactedText.mint(text), "42")


def channel(handler, **kw):
    return GroupMeChannel(client=httpx.Client(transport=httpx.MockTransport(handler)), **kw)


def test_posts_the_bot_id_and_text_to_groupme():
    seen = []

    def handler(request):
        seen.append((str(request.url), json.loads(request.content)))
        return httpx.Response(202)

    result = channel(handler, default_bot_id="bot-1").send(msg())
    assert result.status == "sent"
    assert seen == [("https://api.groupme.com/v3/bots/post", {"bot_id": "bot-1", "text": "Which date is that for squad 42?"})]


def test_no_bot_id_means_skipped_and_nothing_is_posted():
    def handler(request):
        raise AssertionError("must not post")

    result = channel(handler).send(msg())
    assert (result.status, result.error) == ("skipped", "no_bot_id")


def test_the_group_picks_the_bot():
    bots = []
    ch = channel(lambda r: bots.append(json.loads(r.content)["bot_id"]) or httpx.Response(202),
                 bot_ids={"g1": "bot-1", "g2": "bot-2"}, default_bot_id="fallback")
    for g in ("g2", "g1", "other"):
        ch.send(msg(group_id=g))
    assert bots == ["bot-2", "bot-1", "fallback"]


def test_a_failure_status_is_reported_without_the_message_text():
    result = channel(lambda r: httpx.Response(500), default_bot_id="b").send(msg("secret schedule text"))
    assert (result.status, result.error) == ("failed", "http_500")
    assert "secret" not in result.error


def test_a_network_error_is_reported_by_type():
    def handler(request):
        raise httpx.ConnectError("boom", request=request)

    result = channel(handler, default_bot_id="b").send(msg())
    assert (result.status, result.error) == ("failed", "ConnectError")


def test_long_replies_are_split_under_the_limit():
    posts = []
    ch = channel(lambda r: posts.append(json.loads(r.content)["text"]) or httpx.Response(202), default_bot_id="b")
    text = " ".join(["word"] * 600)  # about 3000 characters
    assert ch.send(msg(text)).status == "sent"
    assert len(posts) > 1 and all(len(p) <= MAX_LEN for p in posts)
    assert " ".join(posts).split() == text.split()  # nothing lost


def test_split_text_handles_a_block_with_no_break_points():
    pieces = split_text("x" * 2500)
    assert [len(p) for p in pieces] == [1000, 1000, 500]
    assert split_text("") == [] and split_text("short") == ["short"]


def test_from_env(monkeypatch):
    monkeypatch.setenv("GROUPME_BOT_ID", " bot-1 ")
    monkeypatch.setenv("GROUPME_BOT_IDS", '{"g2": "bot-2"}')
    ch = GroupMeChannel.from_env()
    assert (ch.default_bot_id, ch.bot_ids) == ("bot-1", {"g2": "bot-2"})
    for bad in ("not json", "[1, 2]"):
        monkeypatch.setenv("GROUPME_BOT_IDS", bad)
        assert GroupMeChannel.from_env().bot_ids == {}  # unusable: ignored, not fatal
    monkeypatch.delenv("GROUPME_BOT_ID")
    monkeypatch.delenv("GROUPME_BOT_IDS")
    assert GroupMeChannel.from_env().default_bot_id is None


def test_groupme_is_registered_but_the_committed_default_still_logs():
    assert "groupme" in load_channels().available
    assert load_channels().routes["live"] == "log"  # a plain checkout never posts


def test_the_docker_routes_file_sends_live_replies_to_groupme():
    ch = load_channels(CONFIG_DIR / "channels.groupme.toml")
    assert ch.routes == {"live": "groupme", "replay": "replay", "admin": "groupme_admin"}
    assert ch.for_source("live").name == "groupme" and ch.for_source("replay").name == "replay"


@pytest.fixture
def store(tmp_path):
    s = TraceStore(tmp_path / "t.db")
    s.start_trace("t1", "live", "u", "x")
    return s


def live_event():
    return Event(trace_id="t1", source="live", group_id="g1", sender_id="u", member="Member-1", squad="42",
                 sent_at=datetime.fromisoformat("2026-11-02T14:10:00-05:00"), text=RedactedText.mint("msg"), pii_outcome="pass")


def test_a_live_question_is_posted_recorded_and_traced(store, monkeypatch):
    monkeypatch.setenv("CALENDAR_ALLOW_WRITES", "1")
    posts = []
    groupme = channel(lambda r: posts.append(json.loads(r.content)) or httpx.Response(202), default_bot_id="bot-1")
    channels = Channels({"groupme": groupme, "replay": ReplayChannel(), "log": LogChannel()}, {"live": "groupme", "replay": "replay"})
    cal = MockCalendar()
    cal.seed(date(2026, 11, 2), 42, "1800", "0600")
    handle(live_event(), store, FakeLlm(reply(commands=[cmd("NoCrew", ["42"], "", "2200", "0100")])), calendar=cal,
           policy=Policy(), channels=channels)
    assert posts == [{"bot_id": "bot-1", "text": "Which date is that for squad 42?"}]
    [row] = store.get_outbox("t1")
    assert (row["channel"], row["status"]) == ("groupme", "sent")
    trace = store.get_trace("t1")
    assert trace["status"] == "done" and "respond" in [s["name"] for s in trace["steps"]]
