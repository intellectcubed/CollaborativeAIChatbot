"""Wire and internal models.

`RedactedText` marks text that has passed the PII filter. The trace store and the queue only
accept message content in this type, so raw chat text cannot be persisted by accident.
"""

from datetime import datetime, timezone

from pydantic import BaseModel, ConfigDict, Field, GetCoreSchemaHandler
from pydantic_core import core_schema

from chatbot.config import GROUP_TZ


class RedactedText(str):
    """Text that is safe to persist, queue, log and send to a model.

    Mint one with `RedactedText.mint`. A test restricts which modules may call it.
    """

    __slots__ = ()

    @classmethod
    def mint(cls, value: str) -> "RedactedText":
        return cls(value)

    @classmethod
    def __get_pydantic_core_schema__(cls, source, handler: GetCoreSchemaHandler):
        # Python values must already be RedactedText (a plain str is rejected). JSON read back
        # from the queue or trace store is trusted: only redacted text is ever written there.
        return core_schema.json_or_python_schema(
            json_schema=core_schema.no_info_after_validator_function(cls.mint, core_schema.str_schema()),
            python_schema=core_schema.is_instance_schema(cls),
            serialization=core_schema.plain_serializer_function_ser_schema(str),
        )


class GroupMeCallback(BaseModel):
    """The JSON GroupMe POSTs to a bot callback URL (and what the replay tool imitates)."""

    model_config = ConfigDict(extra="ignore")

    id: str
    created_at: int  # unix seconds, UTC
    group_id: str = ""
    sender_id: str = ""
    sender_type: str = "user"
    name: str = ""
    text: str | None = None
    system: bool = False
    attachments: list[dict] = Field(default_factory=list)
    # Only the replay tool sends this (its live-calendar toggle). Live GroupMe messages always count as live.
    live_calendar: bool = True

    @property
    def sent_at(self) -> datetime:
        return datetime.fromtimestamp(self.created_at, timezone.utc).astimezone(GROUP_TZ)


def admin_choice_text(option: int, ref: str) -> RedactedText:
    """The text of an admin's choice event: no message content, only the option and the reference code."""
    return RedactedText.mint(f"Admin chose option {option} for {ref}")


def admin_originated(event) -> bool:
    """True for anything the admin sent (a choice, or a turn in a conversation with the admin). Such a message names
    its own squad and is never asked back to the admin."""
    return event.admin_choice is not None or event.admin_turn is not None


class Event(BaseModel):
    """What goes on the queue. Contains redacted text only."""

    trace_id: str
    source: str  # "live" or "replay"
    group_id: str
    sender_id: str
    member: str | None  # roster pseudonym, None for an unknown sender
    squad: str | None
    sent_at: datetime  # timezone-aware, America/New_York
    text: RedactedText
    pii_outcome: str
    pii_redactions: dict[str, int] = Field(default_factory=dict)
    live_calendar: bool = True  # False: this message may only be previewed, never written to the calendar
    # Set only for the admin's reply in the admin group: {"ref": "7F3A", "option": 2}. Source is then "admin".
    admin_choice: dict | None = None
    # Set for a message in a conversation with the admin that is not a number: {"kind": confirm|command|adhoc, "ref"}.
    admin_turn: dict | None = None
