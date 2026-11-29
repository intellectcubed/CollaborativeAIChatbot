import json
import logging
import secrets
from datetime import datetime, timedelta, timezone

from chatbot.agent.pipeline import Stage
from chatbot.channels import OutboundMessage
from chatbot.models import RedactedText, admin_originated

log = logging.getLogger("agent")

ASK = "Ask sender: "
CONFIRM = "Ask sender to confirm before changing the calendar: "
QUESTION_HOURS = 24  # an unanswered admin question expires after this long


class Respond(Stage):
    """Say something back, through the channel the message's source routes to. Replies to the admin's own
    choices (source "admin") always go back to the admin group.

    Questions (clarify, confirm) and refusals (blocked) are always sent. Results (applied, previewed or
    no change) are sent when the policy says announce_results, or always for an admin choice. Flags for the
    admin are recorded but not posted. Every reply is written to the outbox before delivery, so a
    redelivered message sends nothing twice, and a failed send leaves the trace outcome alone (the calendar
    may already be changed).

    In admin mode an unclear message opens a question: a short reference code is recorded with the numbered
    options before the admin sees it. Only one question is open per squad; a second one for the same squad is
    not queued, and the admin is told so.
    """

    name = "respond"
    fail_open = True

    def applies(self, ctx):
        return ctx.channels is not None and bool(self._messages(ctx))

    def run(self, ctx, step):
        channel = ctx.channels.for_source(ctx.event.source)
        # In admin mode nothing goes to the squad chat: questions, confirmations and notices all go to the admin.
        admin_mode = ctx.policy.clarify_with == "admin" and not admin_originated(ctx.event)
        ref, blocked_by = None, None
        if self._asks_admin(ctx):
            now = datetime.now(timezone.utc).isoformat()
            blocked_by = ctx.store.open_clarification_for_squad(ctx.event.squad, now)
            if blocked_by is None:
                ref = new_reference(ctx.store)
        out = []
        for seq, msg in enumerate(self._messages(ctx, ref, blocked_by), start=1):
            row = {"seq": seq, "kind": msg.kind, "text": msg.text}
            to_admin = msg.kind == "admin_question" or admin_mode or admin_originated(ctx.event)
            target = ctx.channels.for_admin(ctx.event.source) if (msg.kind == "admin_question" or admin_mode) else channel
            if not ctx.store.outbox_begin(msg.trace_id, seq, msg.kind, msg.to_member, msg.text, msg.squad):
                out.append({**row, "channel": target.name, "status": "already_sent"})
                continue
            if msg.kind == "admin_question" and ref is not None:
                # Open the question before the admin can answer it.
                expires = (datetime.now(timezone.utc) + timedelta(hours=QUESTION_HOURS)).isoformat()
                options_json = RedactedText.mint(json.dumps(ctx.ambiguity_options))  # labels derive from redacted text
                ctx.store.open_clarification(ref, msg.trace_id, ctx.event.squad, ctx.event.member, options_json, expires)
            if msg.kind == "flag":
                result_channel, status, error = "-", "skipped", ""  # admin destination is not set up yet
            else:
                try:
                    result = target.send(msg)
                    result_channel, status, error = target.name, result.status, result.error
                except Exception as exc:
                    log.warning("trace=%s send via %s failed: %s", msg.trace_id, target.name, type(exc).__name__)
                    result_channel, status, error = target.name, "failed", type(exc).__name__
            ctx.store.outbox_finish(msg.trace_id, seq, result_channel, status, error)
            if status == "sent" and msg.squad and not to_admin:
                # Only what was actually delivered to the squad is part of the chat. The admin group is not squad chat.
                ctx.store.record_message(kind="bot", sent_at=ctx.event.sent_at, squad=msg.squad, speaker="bot",
                                         addressee=msg.to_member, text=msg.text, source=ctx.event.source,
                                         trace_id=msg.trace_id)
            out.append({**row, "channel": result_channel, "status": status, "error": error})
        step.output = {"announce_results": ctx.policy.announce_results, "reference": ref,
                       "blocked_by": blocked_by["ref"] if blocked_by else None, "messages": out}

    @staticmethod
    def _asks_admin(ctx) -> bool:
        return (bool(ctx.plan) and ctx.policy.clarify_with == "admin" and not admin_originated(ctx.event)
                and any(a.status in ("held", "flagged", "clarify") for a in ctx.plan))

    @staticmethod
    def _messages(ctx, ref=None, blocked_by=None) -> list[OutboundMessage]:
        e = ctx.event

        def msg(kind, text):
            return OutboundMessage(e.trace_id, e.group_id, e.sender_id, e.member, kind, RedactedText.mint(text), e.squad)

        found = []
        if ctx.plan:
            admin_mode = ctx.policy.clarify_with == "admin"
            if Respond._asks_admin(ctx):
                # One private message to the admin covers every unclear action in this message.
                found.append(OutboundMessage(e.trace_id, e.group_id, e.sender_id, None, "admin_question",
                                             RedactedText.mint(admin_question_text(ctx, ref, blocked_by))))
            for a in ctx.plan:
                if a.status == "clarify" and not admin_mode:
                    found.append(msg("clarify", a.line.removeprefix(ASK)))
                elif a.status == "held" and not admin_mode:
                    found.append(msg("confirm", "Can you confirm? " + a.line.removeprefix(CONFIRM)))
                elif a.status == "blocked":
                    found.append(msg("blocked", a.line))
                elif a.status == "flagged" and not admin_mode:
                    found.append(msg("flag", a.line))
                elif a.status in ("applied", "previewed", "noop") and (ctx.policy.announce_results or admin_originated(e)):
                    found.append(msg("result", a.line))
        elif ctx.interpretation is not None and ctx.interpretation.is_scheduling:
            # No calendar configured: the interpreter's own questions still go back to the sender.
            found = [msg("clarify", c.question) for c in ctx.interpretation.commands if c.action == "Clarify"]
        return found


def new_reference(store) -> str:
    """A 4-character code that is not already in use. The admin quotes it in the reply."""
    while True:
        ref = secrets.token_hex(2).upper()
        if store.get_clarification(ref) is None:
            return ref


def admin_question_text(ctx, ref=None, blocked_by=None) -> str:
    """The question for the admin: the unclear message, the proposed outcomes, then No action and Other.
    The admin replies with the number, or with the reference and the number when more than one question is open."""
    e = ctx.event
    who = f"{e.member} (squad {e.squad})" if e.squad else (e.member or "a member")
    if blocked_by is not None:
        return (f'Unclear message from {who}: "{e.text}"\n'
                f"Not queued: squad {e.squad} already has an open question, {blocked_by['ref']}. "
                "Settle that one first, then send this message again.")
    labels = [o["label"] for o in ctx.ambiguity_options]
    lines = [f"Ref {ref}. Unclear message from {who}: \"{e.text}\"", "What is the correct course of action?"]
    lines += [f"Question for the sender: {a.line.removeprefix(ASK)}" for a in ctx.plan if a.status == "clarify"]
    if not labels:
        lines.append("No specific calendar change was worked out. Please check the message in the group chat.")
    lines += [f"{i}. {label}" for i, label in enumerate(labels, start=1)]
    lines.append(f"{len(labels) + 1}. No action")
    lines.append(f"{len(labels) + 2}. Other (please specify)")
    lines.append(f"Reply with the number, for example '{ref} 1'. The question expires in {QUESTION_HOURS} hours.")
    return "\n".join(lines)
