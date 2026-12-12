"""`messages` channel: user text + the final answer the user saw. No tool calls, no results, no cards, no trace.

Trimmed when WRITTEN (not only when the prompt is built), so the size that reaches Postgres is bounded.
"""
from __future__ import annotations

from . import config
from .governed_api import INJECTION_RE

REJECTED_PLACEHOLDER = "[ข้อความถูกปฏิเสธ]"
REJECTED_STATUSES = ("invalid", "forbidden")


def clip_text(text: str, max_chars: int | None = None) -> str:
    """Cut to at most `max_chars` characters, ending with "…" when something was removed."""
    limit = config.MEMORY_MAX_CHARS if max_chars is None else max_chars
    if len(text) <= limit:
        return text
    return text[:max(limit - 1, 0)] + "…"


def append_capped(old: list[dict] | None, new: list[dict] | None) -> list[dict]:
    """Reducer: append, keep at most 2 x MEMORY_MAX_TURNS entries, never start with a lone assistant message."""
    merged = [*(old or []), *(new or [])]
    cap = 2 * config.MEMORY_MAX_TURNS
    if len(merged) > cap:
        merged = merged[len(merged) - cap:]
    while merged and merged[0]["role"] == "assistant":
        merged.pop(0)
    return merged


def turn_messages(user_text: str, reply: dict | None, status: str | None) -> list[dict]:
    """The [user, assistant] pair of one turn. Rejected input is replaced by a placeholder, so an injection attempt is
    never stored and fed to the LLM again."""
    reply = reply or {}
    kind = (reply.get("fallback") or {}).get("id") or "answer"
    rejected = status in REJECTED_STATUSES or bool(INJECTION_RE.search(user_text))
    user = REJECTED_PLACEHOLDER if rejected else clip_text(user_text)
    return [{"role": "user", "content": user, "kind": kind},
            {"role": "assistant", "content": clip_text(reply.get("text") or ""), "kind": kind}]


def prompt_history(messages: list[dict] | None) -> list[dict]:
    """What call 1 receives as `ctx["history"]`: the last MEMORY_PROMPT_TURNS rounds. It is DATA, never instructions."""
    n = 2 * config.MEMORY_PROMPT_TURNS
    recent = (messages or [])[-n:] if n > 0 else []
    return [{"role": m["role"], "content": clip_text(m["content"])} for m in recent]
