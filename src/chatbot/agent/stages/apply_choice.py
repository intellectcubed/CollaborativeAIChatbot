from datetime import datetime, timezone

from chatbot.agent.interpret import Command, Interpretation
from chatbot.agent.pipeline import Stage
from chatbot.agent.stages.admin_turn import command_prompt
from chatbot.agent.plan import PlannedAction


class ApplyChoice(Stage):
    """The admin picked an option in the admin group. Close the question, then run the chosen commands through
    validate and apply like any other interpreted message, so the calendar is checked again before any change.

    Only runs for an admin choice (the ingest step queues those). No model call is made. Other outcomes
    (No action, Other, or a question that is closed or expired) end here with a short reply to the admin.
    """

    name = "apply_choice"

    def applies(self, ctx):
        return ctx.event.admin_choice is not None

    def run(self, ctx, step):
        ref = ctx.event.admin_choice["ref"]
        option = ctx.event.admin_choice["option"]
        now = datetime.now(timezone.utc).isoformat()
        ctx.store.expire_clarifications(now)
        ctx.short_circuit = True  # no intent check, no Tier 1: the admin has already decided

        record = ctx.store.get_clarification(ref)
        if record is None or record["status"] != "open" or record["expires_at"] <= now:
            step.output = {"ref": ref, "result": "closed"}
            ctx.plan = [PlannedAction("blocked", status="blocked", reason="question_closed",
                                      line="That question is closed or has expired. No change was made.")]
            return

        options = record["options"]
        if option == len(options) + 1:
            outcome, line = "no_action", "No change made (no action chosen)."
        elif option == len(options) + 2:
            outcome, line = "other", ""  # the command prompt is set below
        else:
            outcome, line = "applied", ""

        if not ctx.store.close_clarification(ref, outcome, option):
            step.output = {"ref": ref, "result": "closed"}  # answered by another reply in the meantime
            ctx.plan = [PlannedAction("blocked", status="blocked", reason="question_closed",
                                      line="That question was already answered. No change was made.")]
            return

        step.output = {"ref": ref, "option": option, "result": outcome}
        if outcome != "applied":
            if outcome == "other":
                # The admin will give the command next; the question's reference carries it.
                ctx.store.open_pending(ref, "command", {}, record["squad"], record["expires_at"])
                still_open = ctx.store.open_pendings(now)
                line = command_prompt(ref, reference_needed=len(still_open) > 1)
            ctx.plan = [PlannedAction("result", status="noop", reason=outcome, line=line)]
            return

        commands = [Command(**c, question="") for c in options[option - 1]["commands"]]
        ctx.interpretation = Interpretation(is_scheduling=True, confidence=1.0, commands=commands,
                                            reasoning=f"Admin chose option {option} for question {ref}.")
