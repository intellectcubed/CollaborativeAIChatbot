"""The admin conversation: Other asks for a command, a command is confirmed with YES, and the hours rules."""

import json
from datetime import date, datetime, timedelta, timezone

import pytest
from fastapi.testclient import TestClient

from chatbot.agent.stages.admin_turn import resolve_hours, Resolved, Ask, Read
from chatbot.agent.admin_command import parse
from chatbot.agent.worker import handle
from chatbot.channels import Channels, OutboundMessage, SendResult
from chatbot.models import Event, RedactedText
from chatbot.policy import Policy
from chatbot.schedule.mock import MockCalendar
from chatbot.tracing.store import TraceStore
from tests.fakes import FakeLlm

ADMIN_GROUP = "ADMIN-GROUP"
DRY = Policy(mode="dry_run", clarify_with="admin")
MONDAY = date(2026, 11, 2)
SATURDAY = date(2026, 11, 7)
DAY = (360, 1080)     # 0600-1800
NIGHT = (1080, 1800)  # 1800-0600


class Recorder:
    def __init__(self, name):
        self.name, self.sent = name, []

    def send(self, msg: OutboundMessage) -> SendResult:
        self.sent.append(msg)
        return SendResult("sent")


class StubDay:
    def __init__(self, coverage=None, no_crew=None):
        self._c, self._n = coverage or {}, no_crew or {}

    def coverage(self):
        return self._c

    def no_crew(self):
        return self._n


class StubCalendar:
    def __init__(self, days=None):
        self.days = days or {}

    def get_day(self, d):
        return self.days.get(d, StubDay())


@pytest.fixture
def store(tmp_path):
    s = TraceStore(tmp_path / "t.db")
    return s


def channels(admin):
    return Channels({"replay": Recorder("replay"), "groupme_admin": admin, "log": Recorder("log")},
                    {"replay": "replay", "admin": "groupme_admin"})


def turn(store, text, kind, ref=None, trace="a1"):
    store.start_trace(trace, "admin", "555", "2026-11-02T14:10:00-05:00")
    return Event(trace_id=trace, source="admin", group_id=ADMIN_GROUP, sender_id="555", member=None, squad=None,
                 sent_at=datetime.fromisoformat("2026-11-02T14:10:00-05:00"), text=RedactedText.mint(text),
                 pii_outcome="pass", admin_turn={"kind": kind, "ref": ref})


def choice(store, ref, option, trace="c1"):
    store.start_trace(trace, "admin", "555", "2026-11-02T14:10:00-05:00")
    return Event(trace_id=trace, source="admin", group_id=ADMIN_GROUP, sender_id="555", member="Member-1", squad="35",
                 sent_at=datetime.fromisoformat("2026-11-02T14:10:00-05:00"),
                 text=RedactedText.mint(f"Admin chose option {option} for {ref}"), pii_outcome="pass",
                 admin_choice={"ref": ref, "option": option, "note_length": 0})


def open_question(store, ref, squad="35", options=2):
    opts = [{"label": f"option {i}", "commands": []} for i in range(1, options + 1)]
    store.open_clarification(ref, "t1", squad, "Member-1", RedactedText.mint(json.dumps(opts)),
                             (datetime.now(timezone.utc) + timedelta(hours=24)).isoformat())


def run(store, event, admin, cal=None):
    handle(event, store, FakeLlm("unused"), calendar=cal, policy=DRY, channels=channels(admin))
    return admin.sent[-1].text if admin.sent else ""


def seeded_monday():
    c = MockCalendar()
    c.seed(MONDAY, 35, "1800", "0600")
    return c


# ---- the hours rules (no calendar needed for the given cases)

def test_hours_given_are_used_as_they_are():
    cmd = parse("NoCrew 35 1800 - 2100", MONDAY)
    assert resolve_hours(cmd, None) == Resolved("1800", "2100")


def test_no_hours_on_a_night_only_squad_is_the_night_shift():
    cal = StubCalendar({MONDAY: StubDay({35: [NIGHT]})})
    assert resolve_hours(parse("NoCrew 35 11-02", MONDAY), cal) == Resolved("1800", "0600")


def test_no_hours_on_a_day_only_squad_is_the_day_shift():
    cal = StubCalendar({SATURDAY: StubDay({35: [DAY]})})
    assert resolve_hours(parse("NoCrew 35 11/7", MONDAY), cal) == Resolved("0600", "1800")


def test_no_hours_on_both_shifts_asks_the_admin():
    cal = StubCalendar({SATURDAY: StubDay({35: [DAY, NIGHT]})})
    outcome = resolve_hours(parse("NoCrew 35 11/7", MONDAY), cal)
    assert isinstance(outcome, Ask) and "both the day and the night shift" in outcome.question


def test_no_hours_on_a_squad_not_scheduled_asks_for_a_different_day():
    outcome = resolve_hours(parse("NoCrew 34 tonight", MONDAY), StubCalendar())
    assert isinstance(outcome, Ask) and "not scheduled" in outcome.question


def test_get_shift_reads_the_day():
    cal = StubCalendar({MONDAY: StubDay({35: [NIGHT]})})
    outcome = resolve_hours(parse("get tonight", MONDAY), cal)
    assert isinstance(outcome, Read) and "squad" not in outcome.text.split(":")[0]


# ---- the conversation

def test_other_asks_for_a_command_and_the_command_is_confirmed_then_applied(store):
    open_question(store, "ADC8")
    admin = Recorder("groupme_admin")
    cal = seeded_monday()

    prompt = run(store, choice(store, "ADC8", 4, trace="c1"), admin, cal)  # option 4 = Other (two options, then No action)
    assert "Reply with the command" in prompt
    assert store.get_pending("ADC8")["stage"] == "command"

    shown = run(store, turn(store, "NoCrew 35 1800 - 2100", "command", trace="a2"), admin, cal)
    assert "I'll call NoCrew for squad 35, 2026-11-02, 1800-2100. Reply YES to apply." in shown
    assert store.get_pending("ADC8")["stage"] == "confirm"

    result = run(store, turn(store, "Yes", "confirm", trace="a3"), admin, cal)
    assert store.get_pending("ADC8")["status"] == "applied"
    assert result  # the admin is told what happened


def test_a_command_without_hours_on_a_monday_gets_the_night_shift(store):
    admin = Recorder("groupme_admin")
    shown = run(store, turn(store, "NoCrew 35 11-02", "adhoc", trace="a1"), admin, seeded_monday())
    assert "1800-0600" in shown and "Reply YES" in shown


def test_yes_with_no_open_question_says_so_and_changes_nothing(store):
    admin = Recorder("groupme_admin")
    shown = run(store, turn(store, "Y", "confirm", trace="a1"), admin, seeded_monday())
    assert "Nothing is waiting for YES" in shown


def test_several_open_confirmations_need_the_reference(store):
    admin = Recorder("groupme_admin")
    cal = seeded_monday()
    run(store, turn(store, "NoCrew 35 1800 - 2100", "adhoc", trace="a1"), admin, cal)
    run(store, turn(store, "NoCrew 35 1800 - 2200", "adhoc", trace="a2"), admin, cal)
    shown = run(store, turn(store, "Y", "confirm", trace="a3"), admin, cal)
    assert "More than one is waiting for YES" in shown and "NoCrew 35" in shown


def test_an_unreadable_command_is_refused_and_the_question_stays_open(store):
    open_question(store, "ADC8")
    admin = Recorder("groupme_admin")
    run(store, choice(store, "ADC8", 4, trace="c1"), admin)
    shown = run(store, turn(store, "sure, go on then", "command", trace="a2"), admin, seeded_monday())
    assert "I couldn't read that" in shown
    assert store.get_pending("ADC8")["stage"] == "command"


def test_a_reply_to_an_unknown_reference_is_refused(store):
    admin = Recorder("groupme_admin")
    shown = run(store, turn(store, "ZZZZ Y", "confirm", ref="ZZZZ", trace="a1"), admin, seeded_monday())
    assert "Nothing is waiting for YES under ZZZZ" in shown


# ---- what the webhook lets through from the admin group

@pytest.fixture
def ingest(tmp_path, store):
    from chatbot.config import Roster, Settings, load_allowlist
    from chatbot.ingest.app import create_app
    from chatbot.pii.filter import PiiFilter
    from chatbot.sqs import InMemoryPublisher
    base = Settings.from_env()
    s = Settings(str(tmp_path / "trace.db"), base.queue_url, None, base.roster_path, None, admin_group_id=ADMIN_GROUP)
    pub = InMemoryPublisher()
    app = create_app(s, store, pub, roster=Roster(), pii=PiiFilter(load_allowlist(), set()))
    return TestClient(app), pub


def admin_post(text, id="m1"):
    return {"id": id, "created_at": 1741115400, "group_id": ADMIN_GROUP, "sender_id": "555", "sender_type": "user",
            "name": "Admin", "text": text, "system": False, "attachments": []}


def test_yes_is_queued_as_a_confirmation_when_one_is_waiting(ingest, store):
    client, pub = ingest
    store.open_pending("ADC8", "confirm", {"action": "NoCrew", "squad": "35", "date": "2026-11-02", "start": "1800", "end": "0600"},
                       "35", (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    r = client.post("/webhook", json=admin_post("Yes", "y1")).json()
    assert r["status"] == "enqueued" and r["turn"] == "confirm"
    assert json.loads(pub.bodies[-1])["admin_turn"] == {"kind": "confirm", "ref": None}


def test_a_command_while_a_question_is_pending_is_queued_as_a_command(ingest, store):
    client, pub = ingest
    store.open_pending("ADC8", "command", {}, "35", (datetime.now(timezone.utc) + timedelta(hours=1)).isoformat())
    r = client.post("/webhook", json=admin_post("ADC8 NoCrew 35 1800 - 2100", "c1")).json()
    assert r["turn"] == "command"
    body = json.loads(pub.bodies[-1])
    assert body["admin_turn"] == {"kind": "command", "ref": "ADC8"} and body["squad"] == "35"


def test_an_ad_hoc_command_is_queued_without_a_pending_question(ingest):
    client, pub = ingest
    r = client.post("/webhook", json=admin_post("NoCrew 34 tonight", "h1")).json()
    assert r["turn"] == "adhoc"


def test_chatter_is_dropped_without_a_trace(ingest, store):
    client, pub = ingest
    before = len(pub.bodies)
    assert client.post("/webhook", json=admin_post("thanks, that worked", "t1")).json()["status"] == "not_a_choice"
    assert len(pub.bodies) == before


# ---- the model fallback for a command the parser cannot read

def manager_with_admin(store, llm):
    from chatbot.interfaces.llm_config import ComponentConfig, ModelSettings, from_models
    from chatbot.interfaces.llm_manager import LLMManager
    config = from_models("claude-haiku-5-5", None)
    config.components["admin"] = ComponentConfig(ModelSettings("anthropic", "claude-haiku-5-5", 512, "low"))
    return LLMManager({"anthropic": llm}, store, config)


def model_run(store, text, answer, kind="adhoc", exc=None):
    from tests.fakes import FakeLlm as Fake
    admin = Recorder("groupme_admin")
    llm = Fake(answer, exc=exc)
    handle(turn(store, text, kind, trace="m1"), store, manager_with_admin(store, llm), calendar=seeded_monday(),
           policy=DRY, channels=channels(admin))
    return admin.sent[-1].text, llm


def model_answer(**fields):
    base = {"understood": True, "action": "NoCrew", "squad": "34", "date": "2026-11-02", "start": "1800", "end": "2000",
            "reason": ""}
    return json.dumps({**base, **fields})


def test_the_model_reads_a_command_the_parser_cannot(store):
    shown, llm = model_run(store, "can we cover 34 tonight from 6 to 8?", model_answer())
    assert "I'll call NoCrew for squad 34, 2026-11-02, 1800-2000. Reply YES to apply." in shown
    assert len(llm.calls) == 1 and llm.calls[0]["model"] == "claude-haiku-5-5"


def test_the_model_saying_it_does_not_understand_asks_the_admin_again(store):
    shown, _ = model_run(store, "sure, whatever you think", model_answer(understood=False, reason="no command"))
    assert "I couldn't read that" in shown


def test_unusable_model_output_asks_the_admin_again(store):
    shown, _ = model_run(store, "tonight please", "not json at all")
    assert "I couldn't read that" in shown


def test_a_squad_the_model_invents_is_refused(store):
    shown, _ = model_run(store, "cover the big squad tonight", model_answer(squad="99"))
    assert "I couldn't read that" in shown


def test_hours_must_come_in_pairs_from_the_model(store):
    shown, _ = model_run(store, "34 from 6 to 8", model_answer(start="1800", end=""))
    assert "I couldn't read that" in shown


def test_a_failed_model_call_asks_the_admin_again(store):
    from chatbot.agent.stages.admin_turn import AdminTurn
    shown, _ = model_run(store, "tonight 34", "", exc=RuntimeError("model unavailable"))
    assert "I couldn't read that" in shown


def test_without_an_admin_model_only_the_parser_is_used(store):
    admin = Recorder("groupme_admin")
    shown = run(store, turn(store, "can we cover 34 tonight from 6 to 8?", "adhoc", trace="p1"), admin, seeded_monday())
    assert "I couldn't read that" in shown


def test_a_command_the_model_reads_still_goes_through_the_confirmation(store):
    shown, _ = model_run(store, "35 tonight please", model_answer(squad="35", start="", end=""))
    assert "1800-0600" in shown and "Reply YES" in shown  # whole shift, from the calendar


# ---- the admin spend threshold

def manager_with_budget(store, llm, admin_per_day_usd):
    from chatbot.interfaces.llm_config import Budget, ComponentConfig, LlmConfig, ModelSettings, from_models
    from chatbot.interfaces.llm_manager import LLMManager
    base = from_models("claude-haiku-5-5", None)
    base.components["admin"] = ComponentConfig(ModelSettings("anthropic", "claude-haiku-5-5", 512, "low"))
    config = LlmConfig(base.components, Budget(admin_per_day_usd=admin_per_day_usd))
    return LLMManager({"anthropic": llm}, store, config)


def test_admin_model_use_over_the_threshold_is_warned_for_a_person(store, caplog):
    import logging
    llm = FakeLlm(model_answer())
    with caplog.at_level(logging.WARNING, logger="agent"):
        handle(turn(store, "tonight 35 from six", "adhoc", trace="s1"), store, manager_with_budget(store, llm, 0.0),
               calendar=seeded_monday(), policy=DRY, channels=channels(Recorder("groupme_admin")))
    assert "investigate admin use" in caplog.text


def test_admin_model_use_under_the_threshold_is_not_warned(store, caplog):
    import logging
    llm = FakeLlm(model_answer())
    with caplog.at_level(logging.WARNING, logger="agent"):
        handle(turn(store, "tonight 35 from six", "adhoc", trace="s2"), store, manager_with_budget(store, llm, 100.0),
               calendar=seeded_monday(), policy=DRY, channels=channels(Recorder("groupme_admin")))
    assert "investigate admin use" not in caplog.text


def test_the_admin_spend_counts_only_admin_model_steps(store):
    llm = FakeLlm(model_answer())
    handle(turn(store, "tonight 35 from six", "adhoc", trace="s3"), store, manager_with_budget(store, llm, 100.0),
           calendar=seeded_monday(), policy=DRY, channels=channels(Recorder("groupme_admin")))
    assert store.admin_spend("1970-01-01T00:00:00+00:00") > 0
    assert store.admin_spend("2999-01-01T00:00:00+00:00") == 0


def test_the_admin_threshold_is_read_from_the_config_file(tmp_path):
    from chatbot.interfaces.llm_config import load
    path = tmp_path / "llm.toml"
    path.write_text('[components.intent]\nsource = "anthropic"\nmodel = "claude-haiku-5-5"\nmax_tokens = 100\n'
                    '[budget]\nadmin_per_day_usd = 2.5\n')
    assert load(path).budget.admin_per_day_usd == 2.5
    path.write_text('[components.intent]\nsource = "anthropic"\nmodel = "claude-haiku-5-5"\nmax_tokens = 100\n')
    assert load(path).budget.admin_per_day_usd == 1.0  # the default


# ---- read-only questions

def test_is_a_squad_scheduled_is_answered_and_changes_nothing(store):
    admin = Recorder("groupme_admin")
    shown = run(store, turn(store, "Is 35 scheduled Monday?", "adhoc", trace="q1"), admin, seeded_monday())
    assert "squad 35" in shown and "Reply" not in shown  # an answer, not a confirmation
    assert store.open_pendings(datetime.now(timezone.utc).isoformat()) == []


def test_a_squad_not_on_the_calendar_is_told_so(store):
    admin = Recorder("groupme_admin")
    shown = run(store, turn(store, "Is 34 scheduled Monday?", "adhoc", trace="q2"), admin, seeded_monday())
    assert "Squad 34 is not scheduled on Monday 2026-11-02" in shown


def test_a_question_reaches_the_agent_from_the_webhook(tmp_path):
    from chatbot.config import Roster, Settings, load_allowlist
    from chatbot.ingest.app import create_app
    from chatbot.pii.filter import PiiFilter
    from chatbot.sqs import InMemoryPublisher
    base = Settings.from_env()
    s = Settings(str(tmp_path / "trace.db"), base.queue_url, None, base.roster_path, None, admin_group_id=ADMIN_GROUP)
    pub = InMemoryPublisher()
    client = TestClient(create_app(s, TraceStore(s.trace_db_path), pub, roster=Roster(), pii=PiiFilter(load_allowlist(), set())))
    body = {"id": "qq1", "created_at": 1741115400, "group_id": ADMIN_GROUP, "sender_id": "555", "sender_type": "user",
            "name": "Admin", "text": "Is 34 scheduled tomorrow?", "system": False, "attachments": []}
    r = client.post("/webhook", json=body).json()
    assert r["status"] == "enqueued" and r["turn"] == "adhoc"
    assert json.loads(pub.bodies[-1])["admin_turn"] == {"kind": "adhoc", "ref": None}


# ---- spelling, the squad from context, and "from"

def test_a_command_word_with_a_missed_letter_still_reads():
    from chatbot.agent.admin_command import parse
    t = MONDAY
    assert parse("nocew 35 1800-0600", t).action == "NoCrew"
    assert parse("nocrw 35 tonight", t).action == "NoCrew"
    assert parse("NO CREW 35 tonight", t).action == "NoCrew"


def test_a_plain_word_is_not_mistaken_for_a_command():
    from chatbot.agent.admin_command import parse
    assert parse("crew 35 tonight", MONDAY) is None


def test_from_is_allowed_in_a_command():
    from chatbot.agent.admin_command import parse
    cmd = parse("nocrew from 1800 - 0000 35", MONDAY)
    assert cmd and cmd.squad == "35" and (cmd.start, cmd.end) == ("1800", "0000")


def test_a_command_with_no_squad_uses_the_squad_of_the_question_it_answers(store):
    open_question(store, "ADC8", squad="43")
    admin = Recorder("groupme_admin")
    run(store, choice(store, "ADC8", 4, trace="c1"), admin)  # Other: asks for a command for squad 43
    shown = run(store, turn(store, "ADC8 nocrew from 1800 - 0000", "command", trace="a2"), admin, seeded_monday())
    assert "for squad 43" in shown and "1800-0000" in shown and "Reply" in shown


def test_without_a_clear_question_a_command_with_no_squad_is_still_refused(store):
    admin = Recorder("groupme_admin")
    shown = run(store, turn(store, "nocrew tonight", "adhoc", trace="a3"), admin, seeded_monday())
    assert "I couldn't read that" in shown
