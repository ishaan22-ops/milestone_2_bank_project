"""api-gateway: single entry point.

* path-based routing to the owning service
* token validation for every protected route (delegated to auth-service, cached briefly)
* per-user / per-IP rate limiting
* correlation IDs created here and propagated downstream
* /internal/* routes are never exposed
* GET /health aggregates the health of every service
"""
from __future__ import annotations

import asyncio
import hashlib
import logging
import os
import re
import time
from collections import defaultdict, deque
from pathlib import Path

import httpx
from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response

import common
from common import correlation_id_var, error_response, log_event

SERVICES = {
    "auth": os.getenv("AUTH_SERVICE_URL", "http://auth-service:8000"),
    "customer": os.getenv("CUSTOMER_SERVICE_URL", "http://customer-service:8000"),
    "account": os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"),
    "transaction": os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000"),
    "notification": os.getenv("NOTIFICATION_SERVICE_URL", "http://notification-service:8000"),
    "document": os.getenv("DOCUMENT_SERVICE_URL", "http://document-service:8000"),
    "ai": os.getenv("AI_SERVICE_URL", "http://ai-assistant-service:8000"),
}
# first match wins
ROUTES: list[tuple[re.Pattern, str]] = [
    (re.compile(r"^/auth/(register|login|validate|me)$"), "auth"),
    (re.compile(r"^/customers(/.*)?$"), "customer"),
    (re.compile(r"^/accounts/\d+/statement$"), "transaction"),
    (re.compile(r"^/accounts(/.*)?$"), "account"),
    (re.compile(r"^/transactions(/.*)?$"), "transaction"),
    (re.compile(r"^/notifications(/.*)?$"), "notification"),
    (re.compile(r"^/documents(/.*)?$"), "document"),
    (re.compile(r"^/ai(/.*)?$"), "ai"),
]
PUBLIC = {"/auth/register", "/auth/login", "/health", "/", "/ui", "/favicon.ico"}
RATE_LIMIT = int(os.getenv("GATEWAY_RATE_LIMIT_PER_MINUTE", "120"))
UPSTREAM_TIMEOUT = float(os.getenv("GATEWAY_UPSTREAM_TIMEOUT_SECONDS", "60"))
TOKEN_CACHE_SECONDS = 30
FORWARD_HEADERS = {"authorization", "content-type", "accept", "x-correlation-id"}
STATIC = Path(__file__).parent / "static"

app = FastAPI(title="Retail Bank API Gateway", version="1.0.0", docs_url="/gateway-docs")
common.install(app)
client = httpx.AsyncClient(timeout=httpx.Timeout(UPSTREAM_TIMEOUT, connect=5.0))
_token_cache: dict[str, tuple[float, dict]] = {}
_windows: dict[str, deque] = defaultdict(deque)


def rate_limited(key: str) -> bool:
    now = time.monotonic()
    window = _windows[key]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= RATE_LIMIT:
        return True
    window.append(now)
    return False


async def validate_token(authorization: str) -> dict | None:
    digest = hashlib.sha256(authorization.encode()).hexdigest()
    cached = _token_cache.get(digest)
    if cached and cached[0] > time.monotonic():
        return cached[1]
    response = await client.get(f"{SERVICES['auth']}/auth/validate",
                                headers={"Authorization": authorization, "X-Correlation-ID": correlation_id_var.get()}, timeout=5.0)
    if response.status_code != 200:
        return None
    principal = response.json()
    if len(_token_cache) > 5000:
        _token_cache.clear()
    _token_cache[digest] = (time.monotonic() + TOKEN_CACHE_SECONDS, principal)
    return principal


@app.get("/health")
async def health():
    async def probe(name: str, base: str):
        try:
            r = await client.get(f"{base}/health", headers={"X-Correlation-ID": correlation_id_var.get()}, timeout=4.0)
            body = r.json()
            return name, {"status": body.get("status", "unknown"), "checks": body.get("checks", {})}
        except Exception as exc:  # noqa: BLE001
            return name, {"status": "down", "error": type(exc).__name__}

    results = dict(await asyncio.gather(*(probe(n, b) for n, b in SERVICES.items())))
    overall = "ok" if all(r["status"] == "ok" for r in results.values()) else "degraded"
    return {"status": overall, "service": "api-gateway", "services": results}


@app.get("/", include_in_schema=False)
@app.get("/ui", include_in_schema=False)
async def ui():
    return FileResponse(STATIC / "index.html")


@app.api_route("/{path:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
async def proxy(path: str, request: Request):
    url_path = "/" + path
    if url_path.startswith("/internal") or "/internal/" in url_path:
        return error_response(404, "NOT_FOUND", "Unknown route")
    target = next((svc for pattern, svc in ROUTES if pattern.match(url_path)), None)
    if not target:
        return error_response(404, "NOT_FOUND", f"No route for {url_path}")

    client_ip = request.client.host if request.client else "unknown"
    rate_key = f"ip:{client_ip}"
    if url_path not in PUBLIC:
        authorization = request.headers.get("Authorization", "")
        if not authorization.startswith("Bearer "):
            return error_response(401, "MISSING_TOKEN", "Missing bearer token")
        try:
            principal = await validate_token(authorization)
        except httpx.RequestError:
            return error_response(503, "AUTH_UNAVAILABLE", "auth-service is unavailable")
        if principal is None:
            return error_response(401, "INVALID_TOKEN", "Invalid or expired token")
        rate_key = f"user:{principal['user_id']}"
    if rate_limited(rate_key):
        log_event("gateway rate limit hit", logging.WARNING, key=rate_key)
        return error_response(429, "RATE_LIMITED", f"Gateway limit of {RATE_LIMIT} requests per minute exceeded")

    headers = {k: v for k, v in request.headers.items() if k.lower() in FORWARD_HEADERS}
    headers["X-Correlation-ID"] = correlation_id_var.get()
    headers["X-Forwarded-For"] = client_ip
    try:
        upstream = await client.request(request.method, f"{SERVICES[target]}{url_path}", params=request.query_params,
                                        content=await request.body(), headers=headers)
    except httpx.TimeoutException:
        return error_response(504, "UPSTREAM_TIMEOUT", f"{target}-service did not respond in time")
    except httpx.RequestError:
        return error_response(503, "UPSTREAM_UNAVAILABLE", f"{target}-service is unavailable")
    passthrough = {k: v for k, v in upstream.headers.items() if k.lower() in {"content-type", "content-disposition", "retry-after"}}
    return Response(content=upstream.content, status_code=upstream.status_code, headers=passthrough)
