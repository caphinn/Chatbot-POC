"""LLM call counter + ceiling (G2).

The graph has no cycles, so "<= 2 LLM calls per turn" is true by structure -- but nobody counted or enforced it.
Here the counting lives at the LLM client layer, not in the graph: graph nodes can only reach an LLM through
`LLMGuard`, and every call must first `TurnBudget.take()` a slot. A 3rd call raises `LLMBudgetExceeded`.

Failure rules (no retries, so a failure can never push a turn past the ceiling):
  call 1 bad JSON / error / timeout -> the node falls to the FB-02 path
  call 2 error / timeout / mid-stream failure -> the node uses `templates.template_text` (card already sent)
"""
from __future__ import annotations

import asyncio
import logging
from typing import AsyncIterator

from langchain_core.runnables import RunnableConfig

from . import config
from .llm import LLMCallError, LLMClient, LLMTimeout, validate_call1

logger = logging.getLogger("app.llm_guard")


class LLMBudgetExceeded(Exception):
    """A node tried to make more LLM calls than the per-turn budget allows (a bug if it ever happens)."""


class TurnBudget:
    """One per turn."""

    def __init__(self, max_calls: int = config.LLM_CALL_BUDGET):
        self.max, self.used, self.log = max_calls, 0, []

    def take(self, label: str) -> None:
        """Call BEFORE every LLM call."""
        if self.used >= self.max:
            logger.error(f"[LLMGuard] budget exceeded: '{label}' would be call #{self.used + 1} (max {self.max}); log={self.log}")
            raise LLMBudgetExceeded(label)
        self.used += 1
        self.log.append(label)


def get_budget(config_: RunnableConfig) -> TurnBudget:
    """Fetch this turn's budget from the LangGraph run config (`config["configurable"]["budget"]`)."""
    budget = (config_.get("configurable") or {}).get("budget")
    if budget is None:
        raise RuntimeError("TurnBudget missing from config['configurable'] -- chat_stream() must provide it")
    return budget


class LLMGuard:
    """Wraps an LLMClient: the only object graph nodes use to reach an LLM."""

    def __init__(self, llm: LLMClient):
        self.llm = llm

    @property
    def name(self) -> str:
        return self.llm.name

    async def call1(self, budget: TurnBudget, text: str, ctx: dict) -> dict:
        budget.take("call1")
        try:
            raw = await asyncio.wait_for(self.llm.extract_intent(text, ctx), config.LLM_CALL1_TIMEOUT_S)
        except asyncio.TimeoutError as e:
            raise LLMTimeout(f"call1 exceeded {config.LLM_CALL1_TIMEOUT_S}s") from e
        except LLMCallError:
            raise
        except Exception as e:                                   # provider-specific errors -> one error type
            raise LLMCallError(f"call1 failed: {e!r}") from e
        return validate_call1(raw)                               # raises LLMBadOutput

    async def call2_stream(self, budget: TurnBudget, tool: str, params: dict, period: dict | None, data: dict,
                           ctx: dict | None = None) -> AsyncIterator[str]:
        budget.take("call2")
        it = self.llm.synthesize_stream(tool, params, period, data, ctx).__aiter__()
        try:
            while True:
                try:
                    chunk = await asyncio.wait_for(it.__anext__(), config.LLM_CALL2_TIMEOUT_S)
                except StopAsyncIteration:
                    return
                except asyncio.TimeoutError as e:
                    raise LLMTimeout(f"call2 stalled > {config.LLM_CALL2_TIMEOUT_S}s") from e
                except LLMCallError:
                    raise
                except Exception as e:
                    raise LLMCallError(f"call2 failed: {e!r}") from e
                yield chunk
        finally:
            aclose = getattr(it, "aclose", None)
            if aclose:
                await aclose()
