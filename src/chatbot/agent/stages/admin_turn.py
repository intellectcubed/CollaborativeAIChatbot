"""A conversation with the admin: the command for an "Other" choice, a command given directly, and the YES that applies it.

Flow (docs/AdditonalChatbotRefinement1.md):
  - "Other" was chosen: the chatbot asks for a command (ApplyChoice opens the pending command).
  - The admin gives a command. It is read (agent/admin_command.py), its hours are worked out from the calendar
    when none were given, and the chatbot shows it back and asks for YES.
  - A YES (or Y) applies it through the usual validate and apply stages, so the calendar is checked again first.

Only what the admin says is acted on. The chatbot never changes the calendar from anything else in this stage.
"""

from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone

import json
import logging

from chatbot.agent.admin_command import ParsedCommand, from_model, parse, split_ref
from chatbot.models import RedactedText
from chatbot.prompts import load_prompt

log = logging.getLogger("agent")
from chatbot.agent.interpret import Command, Interpretation
from chatbot.agent.pipeline import Stage
from chatbot.agent.plan import PlannedAction
from chatbot.agent.schedule_info import DayInfo
from chatbot.agent.stages.respond import new_reference
from chatbot.schedule.windows import DAY_START, NIGHT_START, MINUTES_PER_DAY

COMMAND_HELP = "<date> <NoCrew|AddCrew|GetShift> <squad> <start> - <end>"
COMMAND_EXAMPLES = "for example: NoCrew 34 1800 - 0600, or 11/30 NoCrew 43 1900 - 0600"
PENDING_HOURS = 24  # a command or a YES that is not answered within this is dropped


@dataclass(frozen=True)
class Resolved:
    start: str
    end: str


@dataclass(frozen=True)
class Ask:
    question: str


@dataclass(frozen=True)
class Read:
    text: str


def command_prompt(ref: str, reference_needed: bool) -> str:
    """Asks for the command after "Other". With several questions open the reply must name the reference."""
    lead = f"{ref} " if reference_needed else ""
    return (f"Reply with the command, in the form: {COMMAND_HELP}\n"
            f"Start it with {ref} if more than one question is open. Example: {lead}NoCrew 34 1800 - 0600")


def _overlaps(intervals, lo: int, hi: int) -> bool:
    return any(s < hi and e > lo for s, e in intervals)


def resolve_hours(parsed: ParsedCommand, calendar):
    """The hours a command means. Hours given are used as they are. Without hours, the whole shift is meant:
    the squad must be on the calendar for it, and on a weekend the shift is day or night depending on which one it
    is on (both means the admin must say which)."""
    if parsed.action == "GetShift":
        return Read(_day_text(parsed, calendar))
    if parsed.start:
        return Resolved(parsed.start, parsed.end)
    if calendar is None:
        return Ask("I can't check the calendar right now. Give the hours, " + COMMAND_EXAMPLES + ".")
    day = calendar.get_day(parsed.date)
    squad = int(parsed.squad)
    intervals = day.coverage().get(squad, []) + day.no_crew().get(squad, [])
    if not intervals:
        return Ask(f"Squad {parsed.squad} is not scheduled on {_when(parsed.date)}. Did you mean a different day?")
    day_shift = _overlaps(intervals, DAY_START, NIGHT_START)
    night_shift = _overlaps(intervals, NIGHT_START, DAY_START + MINUTES_PER_DAY)
    if day_shift and night_shift:
        return Ask(f"Squad {parsed.squad} is on both the day and the night shift on {_when(parsed.date)}. "
                   f"Which one? Reply with the hours, for example {parsed.action} {parsed.squad} 0600 - 1800 (day) "
                   f"or {parsed.action} {parsed.squad} 1800 - 0600 (night).")
    if day_shift:
        return Resolved("0600", "1800")
    return Resolved("1800", "0600")


def _when(d: date) -> str:
    return d.strftime("%A %Y-%m-%d")


def _day_text(parsed: ParsedCommand, calendar) -> str:
    if calendar is None:
        return "I can't check the calendar right now."
    day = calendar.get_day(parsed.date)
    info = DayInfo(parsed.date, day.coverage(), day.no_crew())
    if parsed.squad:
        squad = int(parsed.squad)
        if squad not in info.squads():
            return f"Squad {parsed.squad} is not scheduled on {info.label()}."
        return f"{info.label()}: {info.squad_text(squad)}"
    if not info.squads():
        return f"{info.label()}: no squads"
    return f"{info.label()}: " + "; ".join(info.squad_text(s) for s in info.squads())


def confirmation(cmd: dict, ref: str, reference_needed: bool) -> str:
    when = date.fromisoformat(cmd["date"])
    lead = f"{ref} " if reference_needed else ""
    return (f"I'll call {cmd['action']} for squad {cmd['squad']}, {when.isoformat()}, {cmd['start']}-{cmd['end']}. "
            f"Reply {lead}YES to apply.")


class AdminTurn(Stage):
    """Handles one message from the admin that is not a number choice. Replies to the admin through the admin
    group, and, once the admin says YES, lets the command go on through validate and apply."""

    name = "admin_turn"

    def applies(self, ctx):
        return ctx.event.admin_turn is not None

    def run(self, ctx, step):
        ctx.short_circuit = True  # no intent check or Tier 1 for the admin's own words
        now = datetime.now(timezone.utc).isoformat()
        ctx.store.expire_pendings(now)
        turn = ctx.event.admin_turn
        open_pending = ctx.store.open_pendings(now)
        commands = [p for p in open_pending if p["stage"] == "command"]
        confirms = [p for p in open_pending if p["stage"] == "confirm"]
        body = ctx.event.text

        if turn["kind"] == "confirm":
            pending = self._pick(turn["ref"], confirms, "waiting for YES")
            if isinstance(pending, str):
                return self._say(ctx, step, pending, "confirm-refused")
            if not ctx.store.close_pending(pending["ref"], "applied"):
                return self._say(ctx, step, "That was already answered.", "confirm-refused")
            cmd = pending["command"]
            ctx.event = ctx.event.model_copy(update={"squad": cmd["squad"]})
            ctx.interpretation = Interpretation(
                is_scheduling=True, confidence=1.0, reasoning=f"Admin confirmed {pending['ref']}.",
                commands=[Command(action=cmd["action"], squads=[cmd["squad"]], date=cmd["date"], start=cmd["start"],
                                  end=cmd["end"], question="", end_date="")])
            step.output = {"ref": pending["ref"], "result": "confirmed", "command": cmd}
            return

        # A command: either for a pending question (reference or the only one waiting), or a new ad-hoc one.
        pending = None
        if turn["kind"] == "command" and commands:
            pending = self._pick(turn["ref"], commands, "waiting for a command")
            if isinstance(pending, str):
                return self._say(ctx, step, pending, "command-refused")
        today = ctx.event.sent_at.date()
        text = split_ref(body, {p["ref"] for p in open_pending})[1]
        # The squad the admin is talking about: the question this command answers, if that is clear.
        context = pending if pending else (commands[0] if len(open_pending) == 1 and commands else None)
        default_squad = context["squad"] if context else None
        parsed = parse(text, today, default_squad)
        source = "parser"
        if parsed is None and ctx.llm.has("admin"):
            parsed = self._ask_model(ctx, text, today, default_squad)
            source = "model"
        if parsed is None:
            hint = f"I couldn't read that. Reply with: {COMMAND_HELP} ({COMMAND_EXAMPLES})."
            step.output = {"result": "not_understood", "tried": "model" if ctx.llm.has("admin") else "parser"}
            return self._say(ctx, step, hint, "not-understood")
        step.output = {"read_by": source}

        outcome = resolve_hours(parsed, ctx.calendar)
        if isinstance(outcome, Read):
            step.output = {"result": "read"}
            return self._say(ctx, step, outcome.text, "read")
        if isinstance(outcome, Ask):
            step.output = {"result": "ask", "question": RedactedText.mint(outcome.question)}
            return self._say(ctx, step, outcome.question, "ask")

        cmd = {"action": parsed.action, "squad": parsed.squad, "date": parsed.date.isoformat(),
               "start": outcome.start, "end": outcome.end}
        ref = pending["ref"] if pending else (turn["ref"] or new_reference(ctx.store))
        expires = (datetime.now(timezone.utc) + timedelta(hours=PENDING_HOURS)).isoformat()
        if pending:
            ctx.store.set_pending_stage(ref, "confirm", cmd)
        else:
            ctx.store.open_pending(ref, "confirm", cmd, cmd["squad"], expires)
        still_open = ctx.store.open_pendings(now)
        reference_needed = len(still_open) > 1
        step.output = {"result": "confirm", "ref": ref, "command": cmd}
        return self._say(ctx, step, confirmation(cmd, ref, reference_needed), "confirm")

    @staticmethod
    def _ask_model(ctx, text: str, today: date, default_squad: str | None = None) -> ParsedCommand | None:
        """Ask the model to read a command the parser could not. Any failure returns None, and the admin is asked again."""
        prompt = load_prompt("admin-command")
        user = RedactedText.mint(prompt.user_template.format(today=f"{today.isoformat()} ({today.strftime('%A')})",
                                                              message=text))
        try:
            answer = ctx.llm.complete("admin", prompt, user).text
            parsed = from_model(json.loads(answer), today, default_squad)
        except Exception as exc:  # a model failure must not stop the admin conversation
            log.warning("trace=%s admin command model step failed: %s", ctx.event.trace_id, type(exc).__name__)
            parsed = None
        AdminTurn._check_admin_spend(ctx)
        return parsed

    @staticmethod
    def _check_admin_spend(ctx) -> None:
        """Warn when admin model use for the UTC day passes its threshold. A person should then look at why."""
        now = datetime.now(timezone.utc)
        since = now.replace(hour=0, minute=0, second=0, microsecond=0).isoformat()
        spent = ctx.store.admin_spend(since)
        threshold = ctx.llm.manager.config().budget.admin_per_day_usd
        if spent > threshold:
            log.warning("admin model spend today is $%.4f, over the admin threshold of $%.2f: investigate admin use",
                        spent, threshold)

    @staticmethod
    def _pick(ref, items, waiting: str):
        """The one item the turn is about: by reference, or the only one open. A string is a reply to send instead."""
        if ref:
            found = next((p for p in items if p["ref"] == ref), None)
            return found if found else f"Nothing is {waiting} under {ref}."
        if len(items) == 1:
            return items[0]
        if not items:
            return f"Nothing is {waiting} right now."
        lines = [f"{p['ref']}: {_excerpt(p)}" for p in items]
        return f"More than one is {waiting}. Start your reply with the reference:\n" + "\n".join(lines)

    @staticmethod
    def _say(ctx, step, text: str, result: str):
        ctx.plan = [PlannedAction("result", status="noop", reason=result, line=text)]
        step.output = {**(step.output or {}), "reply": RedactedText.mint(text)}  # long replies must be redacted text to be stored


def _excerpt(pending: dict) -> str:
    cmd = pending.get("command") or {}
    if cmd.get("action"):
        return f"{cmd['action']} {cmd.get('squad', '')} {cmd.get('date', '')} {cmd.get('start', '')}-{cmd.get('end', '')}"
    return "waiting for a command"


