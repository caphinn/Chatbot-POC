"""Governed API service -- a FastAPI stand-in for the Go backend (port 8081).

  python -m uvicorn gov_service.main:app --port 8081

It only WRAPS `app.governed_api.execute()` (the 7-step pipeline is unchanged). Contract: see schemas.py and
contracts/governed_api.openapi.json (generate with scripts/export_openapi.py).

Authority split in this simulation: this service is the authoritative validator (RBAC, input guard, Pydantic, required
params, temporal normaliser, limit). The chatbot only checks "tool is in the allow-list + keys are known"
(see llm.Call1Result). Whether Go keeps that split is an open question for the Go owner.
"""
from __future__ import annotations

import asyncio
import hmac
import logging
import os
import sys
import time
from contextlib import asynccontextmanager
from dataclasses import asdict

from fastapi import FastAPI, Header
from fastapi.responses import JSONResponse

from app import config, governed_api
from app.governed_api import Forbidden, InvalidParam, MissingParams

from . import audit, faults
from .schemas import (ForbiddenError, InvalidParamError, MissingParamsError, ToolRequest, ToolResponse,
                      UnauthenticatedError, UpstreamError)

if hasattr(sys.stdout, "reconfigure"):
    try:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    except Exception:
        pass
logging.basicConfig(level=logging.INFO, format="%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S",
                    stream=sys.stdout)
logger = logging.getLogger("gov_service")

SERVICE_TOKEN = os.getenv("GOV_SERVICE_TOKEN", config.GOV_SERVICE_TOKEN)
DEBUG = os.getenv("GOV_DEBUG", "0").strip().lower() in ("1", "true", "yes", "on")


@asynccontextmanager
async def lifespan(_: FastAPI):
    if faults.ENABLED:
        logger.warning("[gov_service] GOV_ENABLE_FAULTS=1 -> X-Fault header is honoured (dev only!)")
    yield


app = FastAPI(title="Governed API (stub for the Go backend)", version="0.1.0", lifespan=lifespan)


def _err(status: int, body) -> JSONResponse:
    return JSONResponse(status_code=status, content=body.model_dump())


def _auth_ok(authorization: str | None) -> bool:
    if not authorization or not authorization.startswith("Bearer "):
        return False
    return hmac.compare_digest(authorization[7:], SERVICE_TOKEN)


@app.get("/healthz")
async def healthz():
    try:
        await asyncio.to_thread(lambda: governed_api.get_mongo_db().client.admin.command("ping"))
    except Exception as e:
        return JSONResponse(status_code=503, content={"ok": False, "mongo": repr(e)})
    return {"ok": True, "mongo": "ok"}


@app.post(
    "/internal/v1/tools/{tool_name}",
    response_model=ToolResponse,
    responses={400: {"model": InvalidParamError}, 401: {"model": UnauthenticatedError},
               403: {"model": ForbiddenError}, 422: {"model": MissingParamsError}, 500: {"model": UpstreamError}},
    summary="Run one governed tool",
)
async def run_tool(
    tool_name: str,
    body: ToolRequest,
    authorization: str | None = Header(default=None),
    x_user_id: str | None = Header(default=None),
    x_user_role: str | None = Header(default=None),
    x_request_id: str | None = Header(default=None),
    x_fault: str | None = Header(default=None),
):
    t0 = time.perf_counter()
    status = 500
    try:
        # service-to-service auth (simulated) + identity headers (Go sets them from the user's JWT)
        if not _auth_ok(authorization):
            status = 401
            return _err(401, UnauthenticatedError(message="invalid or missing service token"))
        if not x_user_role:
            status = 401
            return _err(401, UnauthenticatedError(message="missing X-User-Role"))

        fault = faults.parse(x_fault)
        await faults.before(fault)
        if fault.kind == "error500":
            status = 500
            return _err(500, UpstreamError())

        try:
            res = await asyncio.to_thread(governed_api.execute, tool_name, body.parameters, x_user_role)
        except MissingParams as e:
            status = 422
            return _err(422, MissingParamsError(fields=e.fields))
        except InvalidParam as e:
            status = 400
            return _err(400, InvalidParamError(sub=e.code, message=e.message))
        except Forbidden as e:
            status = 403
            return _err(403, ForbiddenError(message=e.message))
        except Exception:                                       # never leak a stack trace to the caller
            logger.exception("[gov_service] unexpected error")
            status = 500
            return _err(500, UpstreamError())

        out = asdict(res)
        if fault.kind == "empty":
            out["empty"] = True
        if not DEBUG:
            out["pipeline"] = None
        status = 200
        return out
    finally:
        audit.write(request_id=x_request_id, user_id=x_user_id, role=x_user_role, tool=tool_name,
                    params=body.parameters, status=status, duration_ms=(time.perf_counter() - t0) * 1000)
