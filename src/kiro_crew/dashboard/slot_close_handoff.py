# SPDX-License-Identifier: Apache-2.0
"""What a chat's close leaves to do for the turn it cancelled and the queue behind it."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from kiro_crew.dashboard.state import DashboardState, _ChatSlot

logger = logging.getLogger(__name__)


def _hand_off_cards_when_the_turn_ends(
    state: DashboardState, closed: "_ChatSlot", task: asyncio.Task
) -> None:
    """Hand *closed*'s merge cards to an open twin again once its turn *task* ends.

    The close waits for the cancelled turn only so long, and a turn that outlives
    the wait can put a card it took back on the popped slot when it ends
    (``_restore_consumed_merge_contexts``). Nothing visits a popped slot again, so
    that card would wait for a hydration an open twin never gets. Nothing is done
    when the turn already ended, or when a failed archive save put the slot back
    in the table, where its own next turn takes the card.
    """
    if task.done():
        return
    from kiro_crew.dashboard.chat_runner import hand_merge_cards_to_open_twin

    def after_the_turn(_finished: asyncio.Task) -> None:
        if state._slots.get(closed.key) is closed:
            return
        follow_up = asyncio.create_task(hand_merge_cards_to_open_twin(state, closed))
        state._background_tasks.add(follow_up)
        follow_up.add_done_callback(state._background_tasks.discard)

    task.add_done_callback(after_the_turn)


def _reopen_after_failed_close(state: DashboardState, slot: "_ChatSlot") -> None:
    """Lift the close fence from *slot*, which stays open, and let its queue run again.

    A turn that ended while the fence was up started nothing from the queue
    (``_start_next_queued_turn``). The chat is still open, so nothing else would
    start those messages before the next send. The drain runs once that turn has
    fully ended; a turn still at work sees the lifted fence and drains by itself.
    A sub-agent summary held back by the fence is asked for again the same way.
    """
    slot.cancel_close()
    if slot.is_closing:
        return
    from kiro_crew.dashboard.chat_runner import _arm_synthesis_recheck, _drain_parked_queues

    if slot._pending_synthesis:
        _arm_synthesis_recheck(state, slot)
    if not slot._queue:
        return

    ending = slot.task

    async def drain_once_the_turn_ended() -> None:
        if ending is not None and not ending.done():
            await asyncio.wait({ending})
        if state._slots.get(slot.key) is slot:
            await _drain_parked_queues(state, [slot.key])

    follow_up = asyncio.create_task(drain_once_the_turn_ended())
    state._background_tasks.add(follow_up)
    follow_up.add_done_callback(state._background_tasks.discard)


def _program_message(item: dict) -> tuple[str, str] | None:
    """The sender and the plain text of a queued cron, webhook or app message, else ``None``.

    The queued text wears the frame the agent reads. An entry a person edited may have
    lost it; its whole text is kept then.
    """
    from kiro_crew import webhook_connections
    from kiro_crew.dashboard import chat_utils_injected_rows as rows
    from kiro_crew.dashboard.chat_utils import CRON_NOTIFICATION_KIND, MCP_APP_MESSAGE_KIND
    from kiro_crew.dashboard.state import CRON_NOTIFY_END, CRON_NOTIFY_PREFIX

    kind, text, meta = item.get("kind"), item["content"], item.get("meta") or {}
    sender: str | None
    if kind == CRON_NOTIFICATION_KIND:
        prefix, end, sender = CRON_NOTIFY_PREFIX, CRON_NOTIFY_END, ""
    elif kind == rows.WEBHOOK_MESSAGE_KIND:
        prefix, end = webhook_connections.MESSAGE_PREFIX, webhook_connections.MESSAGE_END
        sender = meta.get("webhookLabel")
    elif kind == MCP_APP_MESSAGE_KIND:
        prefix, end, sender = rows.APP_MESSAGE_PREFIX, rows.APP_MESSAGE_END, meta.get("appLabel")
    else:
        return None
    opener, _, body = text.partition("\n")
    if opener.startswith(prefix):
        sender = opener.removeprefix(prefix).removeprefix('"').removesuffix('"]')
        if kind == rows.WEBHOOK_MESSAGE_KIND:
            # The header tells the agent how to read the message; a blank line ends it.
            body = body.partition("\n\n")[2]
        text = body.removesuffix(end).strip()
    return sender or "A message", text


async def _notify_unsaved_messages(state: DashboardState, closed: "_ChatSlot") -> None:
    """Ring the bell with each message a program sent *closed* that nothing else keeps.

    The saved queue holds the words of a person, a Bot or a heartbeat
    (``_is_durable_queue_entry``). A cron result, a webhook message or an app's
    message still in the queue is in no file, and its sender was told it is queued.
    The other queued kinds are the gateway's own: a sub-agent's report stays owed to
    the chat, and the rest speak of the turn or the run that ended.

    Called by the close that took *closed* out of the table, as its last step on every
    exit: archived, or handed over to a chat recreated under the same key. A failed
    close that put the slot back leaves its queue live, and a permanent delete disposed
    of the messages too, so both ring nothing. Never raises: the close is over.
    """
    from kiro_crew.dashboard.chat_utils import CRON_NOTIFICATION_KIND, slot_history_key
    from kiro_crew.dashboard.slot_persistence.write_guards import session_deletion_confirmed
    from kiro_crew.notifications.bus import payload_from_legacy

    if state._slots.get(closed.key) is closed:
        return
    try:
        found = [(item.get("kind"), _program_message(item)) for item in closed._queue]
        messages = [(kind, message) for kind, message in found if message is not None]
        if not messages or await asyncio.to_thread(session_deletion_confirmed, state, closed):
            return
        for kind, (sender, text) in messages:
            note = payload_from_legacy(
                "cron" if kind == CRON_NOTIFICATION_KIND else "agent",
                f"{sender}: the chat was closed before this was read",
                text,
                {"slot": closed.key, "history_key": slot_history_key(closed)},
                # It runs only if the person asks for it again.
                waits_on_person=True,
            )
            # From the chat itself: its key may already name another chat.
            note.restricted = closed.is_restricted
            state.notification_bus.push(note)
    except Exception:
        logger.error(
            "Slot %s closed with program messages that did not reach the bell",
            closed.key,
            exc_info=True,
        )
