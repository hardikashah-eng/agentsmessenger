"""Request validation errors as JSON, also when the bad input was Infinity or NaN.

FastAPI parses request bodies with json.loads, which accepts the Infinity and NaN literals. Fields that
refuse them (an envelope's cost or budget, an agent's prices) answer 422, but FastAPI's own 422 handler
echoes the input back, and the JSON response refuses to write non-finite numbers, so the client got a
500 instead of the reason. This handler spells those values as strings.
"""

from __future__ import annotations

import math
from typing import Any

from fastapi import FastAPI, Request
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse


def json_safe(v: Any) -> Any:
    """v with every Infinity and NaN, at any depth, replaced by the string JSON5 would use for it."""
    if isinstance(v, float) and not math.isfinite(v):
        if math.isnan(v):
            return "NaN"
        return "Infinity" if v > 0 else "-Infinity"
    if isinstance(v, dict):
        return {k: json_safe(x) for k, x in v.items()}
    if isinstance(v, (list, tuple)):
        return [json_safe(x) for x in v]
    return v


def mount_validation_errors(app: FastAPI) -> None:
    """Answer invalid requests the way FastAPI does (422 with a detail list), with non-finite inputs spelled out."""

    @app.exception_handler(RequestValidationError)
    async def _invalid(_: Request, e: RequestValidationError) -> JSONResponse:
        return JSONResponse({"detail": jsonable_encoder(json_safe(e.errors()))}, status_code=422)
