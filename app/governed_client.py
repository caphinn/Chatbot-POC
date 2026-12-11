"""Chatbot-side client of the Governed API.

GOVERNED_MODE=http       (default) POST {GOVERNED_API_URL}/internal/v1/tools/{tool}  -> gov_service (stands in for Go)
GOVERNED_MODE=inprocess  call `governed_api.execute()` directly (offline_test / smoke_test need no 2nd service)

Both modes return the same dict (the `ToolResult` fields) and raise the same exceptions, so the graph does not care:
  422 MISSING_PARAMS -> MissingParams   400 INVALID_PARAM -> InvalidParam   403 FORBIDDEN -> Forbidden
  timeout / 5xx / 401 / connection refused -> GovernedUnavailable (no retry in the POC)

Identity (role, user id) is forwarded as headers: it comes from the authenticated session (a JWT checked by Go in
production), never from the LLM or the user's message.
"""
from __future__ import annotations

import asyncio
import logging
from dataclasses import asdict

import httpx

from . import config, governed_api
from .governed_api import Forbidden, InvalidParam, MissingParams

logger = logging.getLogger("app.governed_client")

_client: httpx.AsyncClient | None = None


class GovernedUnavailable(Exception):
    """Governed API unreachable / too slow / 5xx / rejected our service token."""


async def open_client() -> None:
    global _client
    if config.GOVERNED_MODE == "http" and _client is None:
        _client = httpx.AsyncClient(
            base_url=config.GOVERNED_API_URL,
            timeout=httpx.Timeout(config.GOVERNED_TIMEOUT_S, connect=config.GOVERNED_CONNECT_TIMEOUT_S),
        )
    logger.info(f"[GovernedClient] mode={config.GOVERNED_MODE}"
                + (f" url={config.GOVERNED_API_URL}" if config.GOVERNED_MODE == "http" else ""))


async def close_client() -> None:
    global _client
    if _client is not None:
        await _client.aclose()
        _client = None


def _headers(role: str, user_id: str, request_id: str, thread_id: str, fault: str | None) -> dict:
    h = {"Authorization": f"Bearer {config.GOV_SERVICE_TOKEN}", "X-Request-Id": request_id, "X-Thread-Id": thread_id,
         "X-User-Id": user_id, "X-User-Role": role}
    if fault and config.POC_ENABLE_FAULTS:
        h["X-Fault"] = fault
    return h


async def call_tool(tool: str, params: dict, *, role: str, user_id: str, request_id: str, thread_id: str,
                    fault: str | None = None) -> dict:
    """-> {tool, params, period, empty, plate_known, data, pipeline?}"""
    if config.GOVERNED_MODE == "inprocess":
        res = await asyncio.to_thread(governed_api.execute, tool, params, role)
        return asdict(res)

    if _client is None:
        raise GovernedUnavailable("governed client is not open (startup not run)")
    try:
        resp = await _client.post(f"/internal/v1/tools/{tool}", json={"parameters": params},
                                  headers=_headers(role, user_id, request_id, thread_id, fault))
    except httpx.TimeoutException as e:
        raise GovernedUnavailable(f"timeout after {config.GOVERNED_TIMEOUT_S}s") from e
    except httpx.HTTPError as e:
        raise GovernedUnavailable(f"transport error: {e!r}") from e

    if resp.status_code == 200:
        return resp.json()
    try:
        body = resp.json()
    except ValueError:
        body = {}
    code = body.get("code")
    if resp.status_code == 422 and code == "MISSING_PARAMS":
        raise MissingParams(tool, body.get("fields", []))
    if resp.status_code == 400 and code == "INVALID_PARAM":
        raise InvalidParam(body.get("message", ""), body.get("sub", "VALIDATION"))
    if resp.status_code == 403 and code == "FORBIDDEN":
        raise Forbidden(body.get("message", ""))
    raise GovernedUnavailable(f"HTTP {resp.status_code} {code or ''}".strip())


async def ping() -> dict:
    """For /healthz. {"ok": bool, "detail": str}"""
    try:
        if config.GOVERNED_MODE == "inprocess":
            await asyncio.to_thread(lambda: governed_api.get_mongo_db().client.admin.command("ping"))
            return {"ok": True, "detail": "inprocess (mongo ping ok)"}
        if _client is None:
            return {"ok": False, "detail": "client not open"}
        r = await _client.get("/healthz")
        return {"ok": r.status_code == 200, "detail": f"HTTP {r.status_code}"}
    except Exception as e:
        return {"ok": False, "detail": repr(e)}
