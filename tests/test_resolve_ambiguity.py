import json
from datetime import date, datetime

import pytest

from chatbot.agent.worker import handle
from chatbot.interfaces.llm_config import ComponentConfig, ModelSettings, from_models
from chatbot.interfaces.llm_manager import LLMManager
from chatbot.models import Event, RedactedText
from chatbot.policy import Policy
from chatbot.prompts import load_prompt
from chatbot.schedule.mock import MockCalendar
from chatbot.tracing.store import TraceStore
from tests.fakes import FakeLlm, cmd, reply

MONDAY = date(2026, 11, 2)
DRY = Policy(mode="dry_run", clarify_with="admin")  # the resolve stage only runs in admin mode
MODEL = "claude-haiku-5-5"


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


def event():
    return Event(trace_id="t1", source="replay", group_id="g", sender_id="u", member="Member-1", squad="35",
                 sent_at=datetime.fromisoformat("2026-11-02T14:10:00-05:00"),
                 text=RedactedText.mint("we don't have a crew for the first 3 hours, still working on it"),
                 pii_outcome="pass")


def manager(store, client, with_resolve=True):
    config = from_models(MODEL, None)  # no intent step, as in the calendar tests
    if with_resolve:
        config.components["resolve"] = ComponentConfig(ModelSettings("anthropic", "claude-sonnet-5-5", 2048, "medium"))
    return LLMManager({"anthropic": client}, store, config)


def options_reply(*options):
    return json.dumps({"options": list(options)})


def option(label, *commands):
    return {"label": label, "commands": list(commands)}


def no_crew_35(start, end):
    return {"action": "NoCrew", "squads": ["35"], "date": "2026-11-02", "start": start, "end": end, "end_date": ""}


UNSURE = reply(commands=[cmd("NoCrew", ["35"], "2026-11-02", "1800", "2100")], confidence=0.7,
               reasoning="Squad 35 hours are unclear")


def steps_by_name(store):
    return {s["name"]: s for s in store.get_trace("t1")["steps"]}


def test_unsure_message_records_options_for_the_admin(store, cal):
    good = options_reply(option("Squad 35 has no crew 2026-11-02, 1800-2100", no_crew_35("1800", "2100")),
                         option("Squad 35 has no crew 2026-11-02, 1800-0600", no_crew_35("1800", "0600")))
    llm = FakeLlm([UNSURE, good])
    handle(event(), store, manager(store, llm), calendar=cal, policy=DRY)

    assert len(llm.calls) == 2
    assert llm.calls[1]["model"] == "claude-sonnet-5-5"
    assert "Squad 35 hours are unclear" in llm.calls[1]["user"]  # the first reading's reasoning reaches the prompt
    out = steps_by_name(store)["resolve_ambiguity"]["output"]
    assert out["usable"] is True and out["decision"] == "confirm"
    assert [o["label"] for o in out["options"]] == [
        "Squad 35 has no crew 2026-11-02, 1800-2100", "Squad 35 has no crew 2026-11-02, 1800-0600"]


def test_unusable_answer_does_not_stop_the_message(store, cal):
    llm = FakeLlm([UNSURE, "not json"])
    handle(event(), store, manager(store, llm), calendar=cal, policy=DRY)

    out = steps_by_name(store)["resolve_ambiguity"]["output"]
    assert out["usable"] is False
    assert store.get_trace("t1")["status"] != "error"


def test_option_with_an_action_other_than_nocrew_or_addcrew_is_rejected(store, cal):
    bad = options_reply(option("Get the shift", {"action": "GetShift", "squads": ["35"], "date": "2026-11-02",
                                                 "start": "", "end": "", "end_date": ""}))
    llm = FakeLlm([UNSURE, bad])
    handle(event(), store, manager(store, llm), calendar=cal, policy=DRY)

    assert steps_by_name(store)["resolve_ambiguity"]["output"]["usable"] is False


def test_confident_message_does_not_call_the_resolve_prompt(store, cal):
    llm = FakeLlm(reply(commands=[cmd("NoCrew", ["35"], "2026-11-02", "1800", "2100")], confidence=0.95))
    handle(event(), store, manager(store, llm), calendar=cal, policy=DRY)

    assert len(llm.calls) == 1
    assert "resolve_ambiguity" not in steps_by_name(store)


def test_without_a_resolve_component_the_stage_is_skipped(store, cal):
    llm = FakeLlm([UNSURE])
    handle(event(), store, manager(store, llm, with_resolve=False), calendar=cal, policy=DRY)

    assert len(llm.calls) == 1
    assert "resolve_ambiguity" not in steps_by_name(store)


def test_committed_prompt_has_the_fields_the_stage_fills():
    prompt = load_prompt("resolve-ambiguity")
    assert "{first_reasoning}" in prompt.user_template
    assert "{message}" in prompt.user_template
    assert "options" in prompt.schema["properties"]
    assert "Propose 1 to 9 options" in prompt.system
