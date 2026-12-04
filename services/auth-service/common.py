"""Service plumbing shared by convention, not by import.

Every microservice keeps its own copy of this file so that services stay
independently buildable and deployable. ``scripts/sync_common.py`` copies the
canonical version (services/auth-service/common.py) to the other services and
``tests/test_common_copies.py`` fails if the copies drift.

Provides:
* correlation-ID middleware (reads or creates ``X-Correlation-ID``, logs every request)
* JSON structured logging that always carries the service name and correlation ID
* structured JSON error responses for every failure path
* JWT principal extraction and the internal service-to-service token check
* an HTTP helper for synchronous REST calls with timeouts and clear errors
"""
from __future__ import annotations

import contextvars
import hmac
import json
import logging
import os
import sys
import time
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from http import HTTPStatus
from typing import Any

import httpx
from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from jose import JWTError, jwt

SERVICE_NAME = os.getenv("SERVICE_NAME", "service")
JWT_SECRET = os.getenv("JWT_SECRET", "")
JWT_ALGORITHM = "HS256"
INTERNAL_TOKEN = os.getenv("INTERNAL_SERVICE_TOKEN", "")
HTTP_TIMEOUT_SECONDS = float(os.getenv("HTTP_TIMEOUT_SECONDS", "5"))

correlation_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("correlation_id", default="-")


# --------------------------------------------------------------------------- logging
class JsonFormatter(logging.Formatter):
    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "level": record.levelname,
            "service": SERVICE_NAME,
            "correlation_id": correlation_id_var.get(),
            "msg": record.getMessage(),
        }
        fields = getattr(record, "fields", None)
        if fields:
            payload.update(fields)
        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)
        return json.dumps(payload, default=str)


def _configure_logging() -> logging.Logger:
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    logger = logging.getLogger(SERVICE_NAME)
    logger.handlers = [handler]
    logger.setLevel(os.getenv("LOG_LEVEL", "INFO"))
    logger.propagate = False
    # keep uvicorn's own access log quiet; our middleware logs every request with the correlation ID
    logging.getLogger("uvicorn.access").disabled = True
    for noisy in ("httpx", "azure", "aio_pika", "aiormq"):
        logging.getLogger(noisy).setLevel(logging.WARNING)
    return logger


log = _configure_logging()


def log_event(msg: str, level: int = logging.INFO, **fields: Any) -> None:
    log.log(level, msg, extra={"fields": fields})


# --------------------------------------------------------------------------- errors
class ApiError(HTTPException):
    """HTTPException with a stable machine-readable error code."""

    def __init__(self, status_code: int, code: str, message: str, details: Any = None):
        super().__init__(status_code=status_code, detail=message)
        self.code = code
        self.details = details


def error_response(status: int, code: str, message: str, details: Any = None) -> JSONResponse:
    body: dict[str, Any] = {
        "error": {"status": status, "code": code, "message": message},
        "correlation_id": correlation_id_var.get(),
        "service": SERVICE_NAME,
    }
    if details is not None:
        body["error"]["details"] = details
    return JSONResponse(status_code=status, content=body, headers={"X-Correlation-ID": correlation_id_var.get()})


def _status_code_name(status: int) -> str:
    try:
        return HTTPStatus(status).name
    except ValueError:
        return "ERROR"


def install(app: FastAPI) -> None:
    """Attach correlation-ID middleware and structured error handlers to an app."""

    @app.middleware("http")
    async def correlation_middleware(request: Request, call_next):
        cid = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        token = correlation_id_var.set(cid)
        start = time.perf_counter()
        try:
            try:
                response = await call_next(request)
            except Exception:  # noqa: BLE001 - last-resort handler keeps errors structured
                log.exception("unhandled error")
                response = error_response(500, "INTERNAL_ERROR", "Unexpected server error")
            response.headers["X-Correlation-ID"] = cid
            if request.url.path != "/health":
                log_event(
                    "request",
                    method=request.method,
                    path=request.url.path,
                    status=response.status_code,
                    duration_ms=round((time.perf_counter() - start) * 1000, 1),
                )
            return response
        finally:
            correlation_id_var.reset(token)

    @app.exception_handler(HTTPException)
    async def http_exception_handler(_request: Request, exc: HTTPException):
        code = getattr(exc, "code", None) or _status_code_name(exc.status_code)
        return error_response(exc.status_code, code, str(exc.detail), getattr(exc, "details", None))

    @app.exception_handler(RequestValidationError)
    async def validation_handler(_request: Request, exc: RequestValidationError):
        details = [
            {"field": ".".join(str(p) for p in err.get("loc", []) if p != "body"), "message": err.get("msg")}
            for err in exc.errors()
        ]
        return error_response(422, "VALIDATION_ERROR", "Request validation failed", details)


# --------------------------------------------------------------------------- auth
@dataclass(frozen=True)
class Principal:
    user_id: int
    role: str
    email: str
    token: str

    @property
    def is_admin(self) -> bool:
        return self.role == "ADMIN"


def decode_token(token: str) -> dict[str, Any]:
    if not JWT_SECRET:
        raise ApiError(500, "MISCONFIGURED", "JWT_SECRET is not configured")
    try:
        return jwt.decode(token, JWT_SECRET, algorithms=[JWT_ALGORITHM])
    except JWTError as exc:
        raise ApiError(401, "INVALID_TOKEN", "Invalid or expired token") from exc


def current_user(request: Request) -> Principal:
    """FastAPI dependency: the authenticated caller, from the bearer JWT."""
    header = request.headers.get("Authorization", "")
    if not header.startswith("Bearer "):
        raise ApiError(401, "MISSING_TOKEN", "Missing bearer token")
    claims = decode_token(header[7:])
    try:
        return Principal(int(claims["sub"]), str(claims["role"]), str(claims.get("email", "")), header[7:])
    except (KeyError, ValueError) as exc:
        raise ApiError(401, "INVALID_TOKEN", "Token is missing required claims") from exc


def require_admin(principal: Principal) -> Principal:
    if not principal.is_admin:
        raise ApiError(403, "FORBIDDEN", "ADMIN role required")
    return principal


def require_internal(request: Request) -> None:
    """FastAPI dependency for /internal routes: only other services hold the token."""
    supplied = request.headers.get("X-Internal-Token", "")
    if not INTERNAL_TOKEN or not hmac.compare_digest(supplied, INTERNAL_TOKEN):
        raise ApiError(403, "FORBIDDEN", "Internal endpoint")


# --------------------------------------------------------------------------- service calls
async def call_service(
    method: str,
    url: str,
    *,
    json_body: Any = None,
    params: dict[str, Any] | None = None,
    bearer: str | None = None,
    internal: bool = False,
    timeout: float | None = None,
) -> httpx.Response:
    """Synchronous REST call to another service with timeout and propagated correlation ID.

    Network failures become structured 503/504 errors instead of stack traces.
    """
    headers = {"X-Correlation-ID": correlation_id_var.get()}
    if internal:
        headers["X-Internal-Token"] = INTERNAL_TOKEN
    if bearer:
        headers["Authorization"] = f"Bearer {bearer}"
    target = url.split("/")[2] if "://" in url else url
    limit = timeout or HTTP_TIMEOUT_SECONDS
    try:
        async with httpx.AsyncClient(timeout=limit) as client:
            return await client.request(method, url, json=json_body, params=params, headers=headers)
    except httpx.TimeoutException as exc:
        log_event("upstream timeout", logging.WARNING, target=target, timeout_s=limit)
        raise ApiError(504, "UPSTREAM_TIMEOUT", f"{target} did not respond within {limit}s") from exc
    except httpx.RequestError as exc:
        log_event("upstream unavailable", logging.WARNING, target=target, error=str(exc))
        raise ApiError(503, "UPSTREAM_UNAVAILABLE", f"{target} is unavailable") from exc


def raise_for_upstream(response: httpx.Response) -> None:
    """Re-raise a downstream structured error with its original status, code and message."""
    if response.status_code < 400:
        return
    try:
        err = response.json().get("error", {})
        raise ApiError(response.status_code, err.get("code", "UPSTREAM_ERROR"), err.get("message", response.text), err.get("details"))
    except (ValueError, AttributeError):
        raise ApiError(response.status_code, "UPSTREAM_ERROR", response.text[:300]) from None
