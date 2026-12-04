"""Posts to the admin group: the questions for the admin and the results of the admin's choices.

The admin group is a separate GroupMe group with the admin and a bot in it, so nothing here reaches the squad's
chat. The bot posts through GroupMe's bot API, and the admin's replies come back to the webhook as group
messages (see ingest/app.py). Both ids come from the deployment's .env, so dev and prod each have their own:

  GROUPME_ADMIN_BOT_ID    the bot that belongs to the admin group
  GROUPME_ADMIN_GROUP_ID  the admin group's id

With either one missing the channel skips the send, and the outbox still records the message.
"""

import os
from dataclasses import replace

import httpx

from chatbot.channels import OutboundMessage, SendResult
from chatbot.channels.groupme import GroupMeChannel


class GroupMeAdminChannel:
    name = "groupme_admin"

    def __init__(self, bot_id: str | None, group_id: str | None, client: httpx.Client | None = None,
                 url: str | None = None, timeout: float = 10.0):
        self.group_id = group_id or None
        self._inner = GroupMeChannel(bot_ids={group_id: bot_id} if group_id and bot_id else {}, client=client,
                                     **({"url": url} if url else {}), timeout=timeout)

    @classmethod
    def from_env(cls) -> "GroupMeAdminChannel":
        return cls(os.environ.get("GROUPME_ADMIN_BOT_ID", "").strip(), os.environ.get("GROUPME_ADMIN_GROUP_ID", "").strip())

    def send(self, msg: OutboundMessage) -> SendResult:
        if not self.group_id:
            return SendResult("skipped", "no_admin_config")
        # Always the admin group, whatever group the message came from.
        return self._inner.send(replace(msg, group_id=self.group_id))
