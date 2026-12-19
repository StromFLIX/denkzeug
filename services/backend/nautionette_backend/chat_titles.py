"""Tool-free, provisional titles with one context-based refinement per chat."""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from typing import Any

from . import system_generation
from .agent import summarise_for_title
from .background import spawn
from .backup_write_fence import background_writer
from .clients import gateway
from .db import db
from .events import bus
from .system_agent_definitions import CHAT_TITLE_AGENT_ID

log = logging.getLogger("nautionette")


def clean_title(text: str) -> str:
    if not isinstance(text, str):
        return ""
    title = re.sub(r"^title\s*:\s*", "", text.strip(), flags=re.I)
    title = " ".join(title.strip(" \"'`#*“”").split()).rstrip(".!?")
    words = title.split()[:6]
    while words and len(" ".join(words)) > 48:
        words.pop()
    return " ".join(words)


def title_messages(chat_id: str) -> list[dict[str, Any]]:
    """Exclude tools, queued input, failures and workflow/system notifications."""
    return [
        message
        for message in db.list_messages(chat_id)
        if message["role"] in {"user", "assistant"}
        and not any(message["meta"].get(key) for key in ("queued", "error", "interrupted", "run"))
        and (message["content"].strip() or message["meta"].get("attachments"))
    ]


def title_context(messages: list[dict[str, Any]]) -> str:
    """Bound the prompt without allowing a long opening to crowd out later corrections."""
    selected = messages if len(messages) <= 8 else messages[:2] + messages[-6:]
    context = []
    for message in selected:
        text = message["content"] or "[File attachment]"
        if len(text) > 1400:
            text = text[:1000] + "\n[…]\n" + text[-400:]
        context.append({"role": message["role"], "content": text})
    return json.dumps(context, ensure_ascii=False)


def schedule_initial_title(
    chat_id: str, message_id: str, text: str, model: str, *, preview: str | None = None
) -> None:
    """Show a fallback on first admission, then generate a title off the turn's hot path."""
    preview = preview if preview is not None else summarise_for_title(text)
    changed = db.execute(
        "UPDATE chats SET title = ? WHERE id = ? AND title_state = 'provisional' "
        "AND title IN ('New chat', '') AND NOT EXISTS (SELECT 1 FROM messages WHERE chat_id = ? AND id != ?)",
        (preview, chat_id, chat_id, message_id),
    ).rowcount
    if changed:
        spawn(
            rewrite_chat_title(chat_id, text[:12000], model, preview),
            name=f"chat-title-{chat_id}",
            backup_work=True,
        )


@background_writer
async def rewrite_chat_title(
    chat_id: str, text: str, model: str, expected_title: str, *, refine: bool = False, explicit: bool = False
) -> bool:
    """Reserve a revision so newer requests and manual renames always win.

    Automatic failures are best effort; explicit regeneration reports failures to its caller.
    A completed refinement (including explicit regeneration) is never repeated automatically.
    """
    chat = db.get_chat(chat_id)
    if not chat or chat["title"] != expected_title:
        return False
    if not explicit and chat["title_state"] != "provisional":
        return False
    revision = chat["title_revision"] + 1
    state = "refined" if refine or explicit else "provisional"
    claimed = db.execute(
        "UPDATE chats SET title_revision = ?, title_state = ? WHERE id = ? AND title_revision = ?",
        (revision, state, chat_id, chat["title_revision"]),
    ).rowcount
    if not claimed:
        return False
    succeeded = False
    try:
        async with asyncio.timeout(30):
            profile = system_generation.for_task(CHAT_TITLE_AGENT_ID, model)
            candidates = await profile.candidates(discover_inherited_model=False)
            generated = ""
            for index, (candidate_model, candidate_api, effort) in enumerate(candidates):
                try:
                    args = (candidate_model, profile.instructions, text)
                    if effort is not None:
                        generated = await gateway.chat_title(
                            *args, api=candidate_api, reasoning_effort=effort
                        )
                    elif candidate_api:
                        generated = await gateway.chat_title(*args, api=candidate_api)
                    else:
                        generated = await gateway.chat_title(*args)
                    break
                except Exception:  # noqa: BLE001 - try remaining tier fallbacks
                    if index + 1 == len(candidates):
                        raise
        title = clean_title(generated)
        if not title:
            raise ValueError("The model returned an empty title")
        changed = db.execute(
            "UPDATE chats SET title = ?, updated_at = ? WHERE id = ? AND title_revision = ?",
            (title, time.time(), chat_id, revision),
        ).rowcount
        succeeded = True
        if changed:
            bus.publish("chat.updated", {"chat_id": chat_id})
        return bool(changed)
    except Exception:  # noqa: BLE001 - automatic title failures must never fail a chat turn
        # Do not put the request, provider response, or credentials in the log.
        log.warning("Could not generate title for chat %s; keeping its title", chat_id)
        if explicit:
            raise
        return False
    finally:
        if not succeeded:
            db.execute(
                "UPDATE chats SET title_state = ? WHERE id = ? AND title_revision = ?",
                (chat["title_state"], chat_id, revision),
            )


@background_writer
async def refine_chat_title(chat_id: str, model: str) -> None:
    """Refine once after three successful replies, without delaying the answer."""
    chat = db.get_chat(chat_id)
    if not chat or chat["title_state"] != "provisional":
        return
    messages = title_messages(chat_id)
    if sum(message["role"] == "assistant" for message in messages) < 3:
        return
    await rewrite_chat_title(chat_id, title_context(messages), model, chat["title"], refine=True)
