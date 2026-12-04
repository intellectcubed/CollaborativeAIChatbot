"""The admin group: questions posted by the bot, the admin's numbered replies, and applying the chosen option."""

import json
from datetime import date, datetime, timedelta, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from chatbot.agent.worker import handle
from chatbot.channels import Channels, OutboundMessage, SendResult
from chatbot.channels.groupme_admin import GroupMeAdminChannel
from chatbot.config import Roster, Settings, load_allowlist
from chatbot.ingest.app import create_app
from chatbot.interfaces.llm_config import ComponentConfig, ModelSettings, from_models
from chatbot.interfaces.llm_manager import LLMManager
from chatbot.models import Event, RedactedText
from chatbot.pii.filter import PiiFilter
from chatbot.policy import Policy
from chatbot.schedule.mock import MockCalendar
from chatbot.sqs import InMemoryPublisher
from chatbot.tracing.store import TraceStore
from tests.fakes import FakeLlm, cmd, reply

ADMIN_GROUP = "ADMIN-GROUP"
MONDAY = date(2026, 11, 2)
DRY = Policy(mode="dry_run", clarify_with="admin")
UNSURE = reply(commands=[cmd("NoCrew", ["35"], "2026-11-02", "1800", "2100")], confidence=0.7, reasoning="unclear hours")


def future(hours=24):
    return (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()


def past():
    return (datetime.now(timezone.utc) - timedelta(hours=1)).isoformat()


def options_json(*options):
    return RedactedText.mint(json.dumps(list(options)))


def option(label, *commands):
    return {"label": label, "commands": list(commands)}


def no_crew(start, end, squad="35"):
    return {"action": "NoCrew", "squads": [squad], "date": "2026-11-02", "start": start, "end": end, "end_date": ""}


TWO_OPTIONS = [option("Squad 35 has no crew 2026-11-02, 1800-2100", no_crew("1800", "2100")),
               option("Squad 35 has no crew 2026-11-02, 1800-0600", no_crew("1800", "0600"))]


class Recorder:
    def __init__(self, name):
        self.name, self.sent = name, []

    def send(self, msg: OutboundMessage) -> SendResult:
        self.sent.append(msg)
        return SendResult("sent")


class FakeHttp:
    def __init__(self, status=202):
        self.status, self.posts = status, []

    def post(self, url, json=None, timeout=None, params=None):
        self.posts.append({"url": url, "json": json})
        return httpx.Response(self.status)


@pytest.fixture
def store(tmp_path):
    s = TraceStore(tmp_path / "t.db")
    s.start_trace("t1", "replay", "u", "x")
    return s


@pytest.fixture
def cal():
    c = MockCalendar()
    c.seed(MONDAY, 35, "1800", "0600")
    return c


# ---- the store

def test_a_question_is_open_until_answered_once(store):
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    found = store.get_clarification("A1B2")
    assert found["status"] == "open" and found["options"][1]["label"].endswith("0600")
    assert store.open_clarification_for_squad("35", datetime.now(timezone.utc).isoformat())["ref"] == "A1B2"
    assert store.close_clarification("A1B2", "applied", 1) is True
    assert store.close_clarification("A1B2", "applied", 2) is False  # second answer does nothing


def test_unanswered_questions_expire(store):
    store.open_clarification("C3D4", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), past())
    assert store.expire_clarifications(datetime.now(timezone.utc).isoformat()) == 1
    assert store.get_clarification("C3D4")["status"] == "expired"


# ---- the bot posts to the admin group

def test_the_bot_posts_to_the_admin_group_whatever_group_the_message_came_from():
    http = FakeHttp()
    channel = GroupMeAdminChannel("BOT-ID", ADMIN_GROUP, client=http)
    msg = OutboundMessage("t1", "SQUAD-GROUP", "u", None, "admin_question", RedactedText.mint("Ref A1B2. Pick one."))
    assert channel.send(msg).status == "sent"
    assert http.posts[0]["url"].endswith("/bots/post")
    assert http.posts[0]["json"] == {"bot_id": "BOT-ID", "text": "Ref A1B2. Pick one."}


def test_without_bot_or_group_nothing_is_posted():
    http = FakeHttp()
    msg = OutboundMessage("t1", "g", "u", None, "admin_question", RedactedText.mint("x"))
    assert GroupMeAdminChannel("", ADMIN_GROUP, client=http).send(msg).error == "no_bot_id"
    assert GroupMeAdminChannel("BOT", "", client=http).send(msg).error == "no_admin_config"
    assert http.posts == []


def test_from_env_reads_the_bot_and_the_group(monkeypatch):
    monkeypatch.setenv("GROUPME_ADMIN_BOT_ID", "BOT-ID")
    monkeypatch.setenv("GROUPME_ADMIN_GROUP_ID", ADMIN_GROUP)
    channel = GroupMeAdminChannel.from_env()
    assert (channel.group_id, channel._inner.bot_ids) == (ADMIN_GROUP, {ADMIN_GROUP: "BOT-ID"})


# ---- the webhook routes admin-group messages

@pytest.fixture
def ingest(tmp_path, store):
    base = Settings.from_env()
    s = Settings(str(tmp_path / "trace.db"), base.queue_url, None, base.roster_path, None, admin_group_id=ADMIN_GROUP)
    pub = InMemoryPublisher()
    pii = PiiFilter(load_allowlist(), set())
    app = create_app(s, store, pub, roster=Roster(), pii=pii)
    return TestClient(app), pub


def admin_message(id, text, sender_type="user"):
    return {"id": id, "created_at": 1741115400, "group_id": ADMIN_GROUP, "sender_id": "555", "sender_type": sender_type,
            "name": "Admin", "text": text, "system": False, "attachments": []}


def test_a_valid_choice_is_queued_for_the_agent(ingest, store):
    client, pub = ingest
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    r = client.post("/webhook", json=admin_message("a1", "A1B2 1"))
    assert r.json()["status"] == "enqueued"
    assert len(pub.bodies) == 1
    event = Event.model_validate_json(pub.bodies[-1])
    assert event.source == "admin" and event.squad == "35"
    assert event.admin_choice == {"ref": "A1B2", "option": 1, "note_length": 0}


def test_a_bare_number_works_while_only_one_question_is_open(ingest, store):
    client, _ = ingest
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    assert client.post("/webhook", json=admin_message("a2", "2")).json()["status"] == "enqueued"


def test_a_bare_number_is_refused_while_several_questions_are_open(ingest, store):
    client, _ = ingest
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    store.open_clarification("C3D4", "t1", "42", "Member-2", options_json(*TWO_OPTIONS), future())
    assert client.post("/webhook", json=admin_message("a3", "1")).json()["status"] == "needs_reference"


def test_an_option_outside_the_list_is_refused(ingest, store):
    client, pub = ingest
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    assert client.post("/webhook", json=admin_message("a4", "A1B2 9")).json()["status"] == "invalid_option"
    assert pub.bodies == []


def test_a_closed_or_expired_question_is_refused(ingest, store):
    client, _ = ingest
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    store.close_clarification("A1B2", "applied", 1)
    assert client.post("/webhook", json=admin_message("a5", "A1B2 1")).json()["status"] == "closed_or_unknown"


def test_chatter_in_the_admin_group_is_not_queued(ingest, store):
    client, _ = ingest
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    assert client.post("/webhook", json=admin_message("a6", "thanks, that worked")).json()["status"] == "not_a_choice"
    assert client.post("/webhook", json=admin_message("a7", "1", sender_type="bot")).json()["status"] == "ignored"


# ---- applying the admin's choice

def admin_event(ref, option, trace="admin-1"):
    return Event(trace_id=trace, source="admin", group_id=ADMIN_GROUP, sender_id="555", member="Member-1", squad="35",
                 sent_at=datetime.fromisoformat("2026-11-02T14:10:00-05:00"),
                 text=RedactedText.mint(f"Admin chose option {option} for {ref}"), pii_outcome="pass",
                 admin_choice={"ref": ref, "option": option})


def manager_with_resolve(store, llm):
    config = from_models("claude-haiku-5-5", None)
    config.components["resolve"] = ComponentConfig(ModelSettings("anthropic", "claude-sonnet-5-5", 2048, "medium"))
    return LLMManager({"anthropic": llm}, store, config)


def channels_with(admin):
    return Channels({"replay": Recorder("replay"), "groupme_admin": admin, "log": Recorder("log")},
                    {"replay": "replay", "admin": "groupme_admin"})


def test_choosing_an_option_runs_its_commands_through_validate_and_apply(store, cal):
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    store.start_trace("admin-1", "admin", "555", "x")
    admin = Recorder("groupme_admin")
    handle(admin_event("A1B2", 1), store, FakeLlm("unused"), calendar=cal, policy=DRY, channels=channels_with(admin))

    assert store.get_clarification("A1B2")["status"] == "applied"
    steps = {s["name"] for s in store.get_trace("admin-1")["steps"]}
    assert {"validate", "apply_choice"} <= steps and "intent" not in steps and "interpret" not in steps
    assert admin.sent, "the admin is told what happened"


def test_no_action_closes_the_question_and_changes_nothing(store, cal):
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    store.start_trace("admin-1", "admin", "555", "x")
    admin = Recorder("groupme_admin")
    handle(admin_event("A1B2", 3), store, FakeLlm("unused"), calendar=cal, policy=DRY, channels=channels_with(admin))

    assert store.get_clarification("A1B2")["status"] == "no_action"
    assert "validate" not in {s["name"] for s in store.get_trace("admin-1")["steps"]}
    assert "No change made" in admin.sent[0].text


def test_a_choice_for_a_closed_question_is_told_so(store, cal):
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    store.close_clarification("A1B2", "applied", 1)
    store.start_trace("admin-1", "admin", "555", "x")
    admin = Recorder("groupme_admin")
    handle(admin_event("A1B2", 2), store, FakeLlm("unused"), calendar=cal, policy=DRY, channels=channels_with(admin))

    assert store.get_clarification("A1B2")["status"] == "applied"  # not changed by the second answer
    assert "closed or has expired" in admin.sent[0].text


# ---- asking the admin

def test_an_unclear_message_opens_a_question_and_the_admin_sees_its_reference(store, cal):
    admin = Recorder("groupme_admin")
    llm = FakeLlm([UNSURE, json.dumps({"options": [
        {"label": "Squad 35 has no crew 2026-11-02, 1800-2100",
         "commands": [{"action": "NoCrew", "squads": ["35"], "date": "2026-11-02", "start": "1800", "end": "2100", "end_date": ""}]},
        {"label": "Squad 35 has no crew 2026-11-02, 1800-0600",
         "commands": [{"action": "NoCrew", "squads": ["35"], "date": "2026-11-02", "start": "1800", "end": "0600", "end_date": ""}]}]})])
    handle(_message("t1", "we are short tonight"), store, manager_with_resolve(store, llm), calendar=cal, policy=DRY,
           channels=channels_with(admin))

    question = store.open_clarification_for_squad("35", datetime.now(timezone.utc).isoformat())
    assert question is not None and len(question["options"]) == 2
    text = admin.sent[0].text
    assert f"Ref {question['ref']}." in text
    assert "1. Squad 35 has no crew 2026-11-02, 1800-2100" in text
    assert "3. No action" in text and "4. Other" in text


def test_a_second_unclear_message_for_the_same_squad_is_not_queued(store, cal):
    admin = Recorder("groupme_admin")
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    store.start_trace("t2", "replay", "u", "x")
    llm = FakeLlm([UNSURE, json.dumps({"options": []})])
    handle(_message("t2", "still short"), store, manager_with_resolve(store, llm), calendar=cal, policy=DRY,
           channels=channels_with(admin))

    assert "Not queued" in admin.sent[0].text and "A1B2" in admin.sent[0].text
    assert store.open_clarification_for_squad("35", datetime.now(timezone.utc).isoformat())["ref"] == "A1B2"


def _message(trace, text, source="live"):
    return Event(trace_id=trace, source=source, group_id="g", sender_id="u", member="Member-1", squad="35",
                 sent_at=datetime.fromisoformat("2026-11-02T14:10:00-05:00"), text=RedactedText.mint(text),
                 pii_outcome="pass")


# ---- admin mode never talks to the squad chat

def test_a_models_own_question_goes_to_the_admin_only(store, cal):
    admin, sender = Recorder("groupme_admin"), Recorder("replay")
    channels = Channels({"replay": sender, "groupme_admin": admin, "log": Recorder("log")},
                        {"replay": "replay", "admin": "groupme_admin"})
    ask = reply(commands=[cmd("Clarify", ["35"], "2026-11-02", "", "", question="Which hours will you be short?")],
                confidence=0.95, reasoning="hours missing")
    llm = FakeLlm([ask, json.dumps({"options": [
        {"label": "Squad 35 has no crew 2026-11-02, 1800-2100",
         "commands": [{"action": "NoCrew", "squads": ["35"], "date": "2026-11-02", "start": "1800", "end": "2100", "end_date": ""}]}]})])
    handle(_message("t1", "we are short tonight"), store, manager_with_resolve(store, llm), calendar=cal, policy=DRY,
           channels=channels)

    assert sender.sent == []  # nothing is said to the squad chat
    assert "Question for the sender: Which hours will you be short?" in admin.sent[0].text
    assert "1. Squad 35 has no crew 2026-11-02, 1800-2100" in admin.sent[0].text


def test_group_mode_still_asks_the_sender_and_not_the_admin(store, cal):
    admin, sender = Recorder("groupme_admin"), Recorder("replay")
    channels = Channels({"replay": sender, "groupme_admin": admin, "log": Recorder("log")},
                        {"replay": "replay", "admin": "groupme_admin"})
    ask = reply(commands=[cmd("Clarify", ["35"], "2026-11-02", "", "", question="Which hours?")], confidence=0.95)
    handle(_message("t1", "we are short tonight", source="replay"), store, FakeLlm(ask), calendar=cal,
           policy=Policy(mode="dry_run", clarify_with="group"), channels=channels)

    assert [m.kind for m in sender.sent] == ["clarify"]
    assert admin.sent == []


def test_a_note_after_the_number_is_counted_but_the_choice_still_applies(ingest, store):
    client, pub = ingest
    store.open_clarification("ADC8", "t1", "34", "Member-1", options_json(*TWO_OPTIONS), future())
    r = client.post("/webhook", json=admin_message("a8", "ADC8 2 call NoCrew for 34 for 11-25 for the whole shift"))
    assert r.json()["status"] == "enqueued"
    event = Event.model_validate_json(pub.bodies[-1])
    assert event.admin_choice["option"] == 2 and event.admin_choice["note_length"] > 0


# ---- the admin view: replies and questions

def test_every_admin_reply_outcome_is_recorded_without_its_text(ingest, store):
    client, _ = ingest
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    client.post("/webhook", json=admin_message("r1", "hello there"))            # not a choice
    client.post("/webhook", json=admin_message("r2", "A1B2 2 please use 11-25"))  # enqueued, note counted
    client.post("/webhook", json=admin_message("r3", "2", sender_type="bot"))   # our own post: not recorded
    replies = store.list_admin_replies()
    assert [r["status"] for r in replies] == ["enqueued", "not_a_choice"]
    assert replies[0]["ref"] == "A1B2" and replies[0]["option"] == 2 and replies[0]["note_length"] > 0
    assert "please use 11-25" not in str(replies)  # the note is never stored


def test_the_admin_view_lists_questions_with_their_outcome(tmp_path, store):
    from chatbot.replay.app import create_app as create_replay
    base = Settings.from_env()
    s = Settings(str(tmp_path / "trace.db"), base.queue_url, None, base.roster_path, None)
    store.open_clarification("A1B2", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    store.close_clarification("A1B2", "applied", 1)
    client = TestClient(create_replay(s, store))
    view = client.get("/api/admin").json()
    assert view["questions"][0]["ref"] == "A1B2" and view["questions"][0]["chosen"] == 1
    assert view["questions"][0]["options"][0].startswith("Squad 35")
    assert view["replies"] == []


def test_a_test_message_asks_the_admin_in_the_replay_outbox_never_the_real_group(store, cal):
    admin, replay = Recorder("groupme_admin"), Recorder("replay")
    channels = Channels({"replay": replay, "groupme_admin": admin, "log": Recorder("log")},
                        {"replay": "replay", "admin": "groupme_admin"})
    llm = FakeLlm([UNSURE, json.dumps({"options": []})])
    handle(_message("t1", "we are short tonight", source="replay"), store, manager_with_resolve(store, llm),
           calendar=cal, policy=DRY, channels=channels)

    assert admin.sent == []  # the real admin group is not contacted by a test
    assert [m.kind for m in replay.sent] == ["admin_question"]


def test_a_test_answer_from_the_replay_tool_is_queued_as_a_replay_and_its_result_stays_in_the_test_system(tmp_path, store, cal):
    from chatbot.replay.app import create_app as create_replay
    base = Settings.from_env()
    s = Settings(str(tmp_path / "trace.db"), base.queue_url, None, base.roster_path, None, admin_group_id=ADMIN_GROUP)
    pub = InMemoryPublisher()
    ingest = TestClient(create_app(s, store, pub, roster=Roster(), pii=PiiFilter(load_allowlist(), set())))

    def post(payload):
        return ingest.post("/webhook", json=payload, headers={"X-Source": "replay"}).json()

    replay = TestClient(create_replay(s, store, post=post))
    store.open_clarification("Q7Q7", "t1", "35", "Member-1", options_json(*TWO_OPTIONS), future())
    r = replay.post("/api/admin/reply", json={"ref": "q7q7", "option": 1})
    assert r.json()["status"] == "enqueued"
    event = Event.model_validate_json(pub.bodies[-1])
    assert event.source == "replay" and event.admin_choice == {"ref": "Q7Q7", "option": 1, "note_length": 0}

    admin, replay_box = Recorder("groupme_admin"), Recorder("replay")
    channels = Channels({"replay": replay_box, "groupme_admin": admin, "log": Recorder("log")},
                        {"replay": "replay", "admin": "groupme_admin"})
    store.start_trace(event.trace_id, "replay", "admin-test", "x")
    handle(event, store, FakeLlm("unused"), calendar=cal, policy=DRY, channels=channels)
    assert admin.sent == []  # nothing from a test reaches the real admin group
    assert replay_box.sent and "Admin chose" not in replay_box.sent[0].text
