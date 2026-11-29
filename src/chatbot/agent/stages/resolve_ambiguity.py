import json
from typing import Literal

from pydantic import BaseModel, Field, field_validator

from chatbot.agent import interpret as interpret_mod
from chatbot.agent.pipeline import Stage
from chatbot.agent.schedule_info import NO_SCHEDULE
from chatbot.models import RedactedText, admin_originated
from chatbot.prompts import load_prompt

MAX_OPTIONS = 4


class OptionCommand(BaseModel):
    action: Literal["NoCrew", "AddCrew"]
    squads: list[str]
    date: str
    start: str
    end: str
    end_date: str = ""

    @field_validator("date", "end_date")
    @classmethod
    def _date(cls, v):
        if v:
            from datetime import date
            date.fromisoformat(v)  # raises ValueError on garbage
        return v


class Option(BaseModel):
    label: str
    commands: list[OptionCommand]


class OptionsReply(BaseModel):
    options: list[Option] = Field(max_length=MAX_OPTIONS)


class ResolveAmbiguity(Stage):
    """For a message the chatbot is not sure about, propose the calendar outcomes the admin can choose from.

    Runs only when the gate would ask the sender to confirm or flag the admin. Nothing is posted here:
    the options are recorded on the trace and in ctx.ambiguity_options for the admin poll. A bad answer
    from the model is recorded as unusable and the message continues without options.
    """

    name = "resolve_ambiguity"
    fail_open = True

    def applies(self, ctx):
        return (ctx.policy.clarify_with == "admin"  # group-chat clarification does not use outcome options
                and not admin_originated(ctx.event)  # an admin's own choice or command is never asked back
                and ctx.interpretation is not None
                and any(a.status in ("held", "flagged", "clarify") for a in ctx.plan)
                and ctx.llm.has("resolve"))

    def run(self, ctx, step):
        prompt = load_prompt("resolve-ambiguity")
        user = interpret_mod.build_user_message(
            ctx.event, prompt, ctx.dates.text() if ctx.dates else interpret_mod.NO_DATES,
            ctx.schedule.text() if ctx.schedule else NO_SCHEDULE, ctx.history,
            first_reasoning=ctx.interpretation.reasoning)
        reply = ctx.llm.complete("resolve", prompt, user)
        try:
            parsed = OptionsReply.model_validate(json.loads(reply.text))
        except ValueError as exc:  # json and pydantic errors both subclass ValueError
            step.output = {"usable": False, "error": type(exc).__name__, "decision": ctx.decision}
            return
        ctx.ambiguity_options = [{"label": o.label, "commands": [c.model_dump() for c in o.commands]}
                                 for o in parsed.options]
        step.output = {"usable": True, "decision": ctx.decision,
                       "options": [{"label": RedactedText.mint(o.label), "commands": [c.model_dump() for c in o.commands]}
                                   for o in parsed.options]}
