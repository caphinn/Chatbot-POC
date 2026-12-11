"""Request / response / error models of the Governed API (they generate contracts/governed_api.openapi.json)."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, Field


class ToolRequest(BaseModel):
    parameters: dict[str, Any] = Field(default_factory=dict, description="Parameters chosen by the LLM (validated here, authoritatively).")


class ToolResponse(BaseModel):
    tool: str
    params: dict[str, Any] = Field(description="Normalised, validated parameters actually used.")
    period: dict[str, Any] | None = None
    empty: bool
    plate_known: bool | None = None
    data: dict[str, Any]
    pipeline: list[str] | None = Field(default=None, description="Pipeline trace; only when GOV_DEBUG=1.")


class MissingParamsError(BaseModel):
    code: Literal["MISSING_PARAMS"] = "MISSING_PARAMS"
    fields: list[str]


class InvalidParamError(BaseModel):
    code: Literal["INVALID_PARAM"] = "INVALID_PARAM"
    sub: Literal["INJECTION", "TIME", "VALIDATION", "UNKNOWN_TOOL", "SINGLE_DAY_ONLY"] | str
    message: str


class ForbiddenError(BaseModel):
    code: Literal["FORBIDDEN"] = "FORBIDDEN"
    message: str


class UnauthenticatedError(BaseModel):
    code: Literal["UNAUTHENTICATED"] = "UNAUTHENTICATED"
    message: str


class UpstreamError(BaseModel):
    code: Literal["UPSTREAM_ERROR"] = "UPSTREAM_ERROR"
    message: str = "internal error"
