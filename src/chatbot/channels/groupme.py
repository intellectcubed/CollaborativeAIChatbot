"""Posts replies into a GroupMe group through a bot (https://api.groupme.com/v3/bots/post).

A GroupMe bot belongs to one group, so the bot id picks the group. Configure it with environment variables
(on the agent container, through .env):

  GROUPME_BOT_ID    the bot id, for a single group
  GROUPME_BOT_IDS   optional JSON object mapping group id -> bot id, for several groups; wins over GROUPME_BOT_ID

With no bot id for the message's group the channel skips the send (the outbox still records the reply).
Message text and bot ids are never logged, and errors carry only a status code or an exception type.
"""

import json
import logging
import os

import httpx

from chatbot.channels import OutboundMessage, SendResult

log = logging.getLogger("channels")

POST_URL = "https://api.groupme.com/v3/bots/post"
MAX_LEN = 1000  # GroupMe's limit on one message; longer replies are split


def split_text(text: str, limit: int = MAX_LEN) -> list[str]:
    """Break text into pieces of at most `limit` characters, preferring line and word boundaries."""
    text = str(text).strip()
    pieces = []
    while len(text) > limit:
        cut = max(text.rfind("\n", 0, limit), text.rfind(" ", 0, limit))
        if cut <= 0:
            cut = limit
        pieces.append(text[:cut].rstrip())
        text = text[cut:].lstrip()
    if text:
        pieces.append(text)
    return pieces


class GroupMeChannel:
    name = "groupme"

    def __init__(self, bot_ids: dict[str, str] | None = None, default_bot_id: str | None = None,
                 client: httpx.Client | None = None, url: str = POST_URL, timeout: float = 10.0):
        self.bot_ids = dict(bot_ids or {})
        self.default_bot_id = default_bot_id or None
        self.client, self.url, self.timeout = client, url, timeout

    @classmethod
    def from_env(cls) -> "GroupMeChannel":
        bot_ids: dict[str, str] = {}
        raw = os.environ.get("GROUPME_BOT_IDS", "").strip()
        if raw:
            try:
                data = json.loads(raw)
                if isinstance(data, dict):
                    bot_ids = {str(k): str(v) for k, v in data.items() if v}
                else:
                    log.warning("GROUPME_BOT_IDS must be a JSON object: ignored")
            except ValueError:
                log.warning("GROUPME_BOT_IDS is not valid JSON: ignored")
        return cls(bot_ids, os.environ.get("GROUPME_BOT_ID", "").strip() or None)

    def send(self, msg: OutboundMessage) -> SendResult:
        bot_id = self.bot_ids.get(msg.group_id) or self.default_bot_id
        if not bot_id:
            return SendResult("skipped", "no_bot_id")
        pieces = split_text(msg.text)
        if not pieces:
            return SendResult("skipped", "empty")
        try:
            for piece in pieces:
                body = {"bot_id": bot_id, "text": piece}
                if self.client is not None:
                    r = self.client.post(self.url, json=body, timeout=self.timeout)
                else:
                    r = httpx.post(self.url, json=body, timeout=self.timeout)
                if r.status_code >= 300:
                    log.warning("trace=%s groupme post failed: http %s", msg.trace_id, r.status_code)
                    return SendResult("failed", f"http_{r.status_code}")
        except httpx.HTTPError as exc:
            log.warning("trace=%s groupme post failed: %s", msg.trace_id, type(exc).__name__)
            return SendResult("failed", type(exc).__name__)
        return SendResult("sent")
