"""Azure OpenAI access layer (chat completions + embeddings).

* deployment, endpoint, key and API version come from environment variables
* every call logs prompt / completion / reasoning / total tokens read from the
  API ``usage`` field, latency and estimated cost
* 429 (rate limit) -> honour Retry-After, else exponential back-off with jitter
* timeouts, connection errors and 5xx -> exponential back-off
* content-filter blocks (prompt or completion) -> ContentFilteredError, handled gracefully upstream
* deployments that reject a sampling parameter (gpt-5 reasoning models only accept the
  default temperature/top_p) -> the parameter is dropped once, remembered and reported as
  "effective params", so the configured value never silently pretends to apply
"""
from __future__ import annotations

import asyncio
import logging
import random
import time
from dataclasses import dataclass, field
from typing import Any

import httpx
import openai
from openai import AsyncAzureOpenAI

from common import log_event
from settings import Settings

SAMPLING_PARAMS = ("temperature", "top_p", "reasoning_effort")


class LLMError(Exception):
    status = 502
    code = "LLM_ERROR"


class LLMNotConfigured(LLMError):
    status = 503
    code = "LLM_NOT_CONFIGURED"


class LLMUnavailable(LLMError):
    """Retries exhausted (rate limit, timeout or server error)."""

    status = 503
    code = "LLM_UNAVAILABLE"

    def __init__(self, message: str, reason: str):
        super().__init__(message)
        self.reason = reason


class ContentFilteredError(LLMError):
    status = 200  # handled as a graceful refusal, not a server failure
    code = "CONTENT_FILTERED"

    def __init__(self, stage: str, categories: list[str]):
        super().__init__(f"content filtered at {stage}: {categories}")
        self.stage = stage
        self.categories = categories


@dataclass
class Usage:
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    total_tokens: int = 0
    embedding_tokens: int = 0
    calls: int = 0

    def add(self, other: "Usage") -> "Usage":
        return Usage(
            self.prompt_tokens + other.prompt_tokens,
            self.completion_tokens + other.completion_tokens,
            self.reasoning_tokens + other.reasoning_tokens,
            self.total_tokens + other.total_tokens,
            self.embedding_tokens + other.embedding_tokens,
            self.calls + other.calls,
        )

    def as_dict(self, settings: Settings) -> dict:
        return {
            "prompt_tokens": self.prompt_tokens,
            "completion_tokens": self.completion_tokens,
            "reasoning_tokens": self.reasoning_tokens,
            "total_tokens": self.total_tokens,
            "embedding_tokens": self.embedding_tokens,
            "model_calls": self.calls,
            "estimated_cost_usd": settings.cost(self.prompt_tokens, self.completion_tokens, self.embedding_tokens),
        }


@dataclass
class ChatResult:
    message: Any
    finish_reason: str
    usage: Usage
    latency_ms: float
    effective_params: dict
    attempts: int
    prompt_filter: list[str] = field(default_factory=list)


def _filtered_categories(results: Any) -> list[str]:
    cats: list[str] = []
    if isinstance(results, dict):
        for name, value in results.items():
            if isinstance(value, dict) and (value.get("filtered") or (name == "jailbreak" and value.get("detected"))):
                cats.append(name)
    return cats


def _error_body(exc: openai.APIStatusError) -> dict:
    body = exc.body if isinstance(exc.body, dict) else {}
    return body.get("error", body) if isinstance(body, dict) else {}


class LLMClient:
    def __init__(self, settings: Settings, client: Any | None = None):
        self.settings = settings
        self.unsupported: set[str] = set()
        self._sleep = asyncio.sleep
        if client is not None:
            self.client = client
        elif settings.azure_endpoint and settings.azure_api_key:
            self.client = AsyncAzureOpenAI(
                api_key=settings.azure_api_key,
                api_version=settings.azure_api_version,
                azure_endpoint=settings.azure_endpoint,
                timeout=httpx.Timeout(settings.llm_timeout_seconds, connect=5.0),
                max_retries=0,  # retries are handled (and logged) here
            )
        else:
            self.client = None

    @property
    def configured(self) -> bool:
        return self.client is not None and bool(self.settings.chat_deployment)

    # ------------------------------------------------------------------ retry core
    def _backoff(self, attempt: int, exc: Exception | None = None) -> float:
        if isinstance(exc, openai.APIStatusError) and exc.response is not None:
            headers = exc.response.headers
            if headers.get("retry-after-ms"):
                return min(float(headers["retry-after-ms"]) / 1000, 30)
            if headers.get("retry-after", "").isdigit():
                return min(float(headers["retry-after"]), 30)
        return min(0.5 * (2 ** attempt) + random.uniform(0, 0.25), 10)

    async def _with_retries(self, purpose: str, call):
        attempts = 0
        last: Exception | None = None
        while attempts <= self.settings.llm_max_retries:
            attempts += 1
            try:
                return await call(), attempts
            except openai.RateLimitError as exc:
                last, reason = exc, "rate_limited_429"
            except openai.APITimeoutError as exc:
                last, reason = exc, "timeout"
            except openai.APIConnectionError as exc:
                last, reason = exc, "connection_error"
            except openai.InternalServerError as exc:
                last, reason = exc, f"server_error_{exc.status_code}"
            if attempts > self.settings.llm_max_retries:
                break
            delay = self._backoff(attempts - 1, last)
            log_event("llm retry", logging.WARNING, purpose=purpose, reason=reason, attempt=attempts, sleep_s=round(delay, 2))
            await self._sleep(delay)
        log_event("llm retries exhausted", logging.ERROR, purpose=purpose, reason=reason, attempts=attempts)
        raise LLMUnavailable(f"Azure OpenAI unavailable after {attempts} attempts ({reason})", reason)

    # ------------------------------------------------------------------ chat
    async def chat(
        self,
        messages: list[dict],
        *,
        purpose: str,
        temperature: float | None,
        top_p: float | None,
        max_output_tokens: int,
        reasoning_effort: str | None = None,
        tools: list[dict] | None = None,
        tool_choice: str | None = None,
        response_format: dict | None = None,
    ) -> ChatResult:
        if not self.configured:
            raise LLMNotConfigured("Azure OpenAI chat deployment is not configured")
        requested = {"temperature": temperature, "top_p": top_p, "reasoning_effort": reasoning_effort}

        def build() -> dict:
            kwargs: dict[str, Any] = {"model": self.settings.chat_deployment, "messages": messages,
                                      "max_completion_tokens": max_output_tokens}
            for name, value in requested.items():
                if value is not None and name not in self.unsupported:
                    kwargs[name] = value
            if tools:
                kwargs["tools"] = tools
                if tool_choice:
                    kwargs["tool_choice"] = tool_choice
            if response_format:
                kwargs["response_format"] = response_format
            return kwargs

        start = time.perf_counter()
        total_attempts = 0
        for _ in range(len(SAMPLING_PARAMS) + 1):
            kwargs = build()
            try:
                response, attempts = await self._with_retries(purpose, lambda: self.client.chat.completions.create(**kwargs))
                total_attempts += attempts
                break
            except openai.BadRequestError as exc:
                err = _error_body(exc)
                code, param = err.get("code"), err.get("param")
                if code == "content_filter" or "content_filter" in str(exc):
                    inner = (err.get("innererror") or {}).get("content_filter_result") or {}
                    cats = _filtered_categories(inner) or ["policy"]
                    log_event("content filter blocked prompt", logging.WARNING, purpose=purpose, categories=cats)
                    raise ContentFilteredError("prompt", cats) from None
                if code in {"unsupported_value", "unsupported_parameter"} and param in SAMPLING_PARAMS and param not in self.unsupported:
                    self.unsupported.add(param)
                    log_event("deployment rejected parameter; using model default", logging.WARNING,
                              param=param, requested=requested[param], deployment=self.settings.chat_deployment)
                    continue
                log_event("llm bad request", logging.ERROR, purpose=purpose, code=code, param=param)
                raise LLMError(f"Azure OpenAI rejected the request: {err.get('message', str(exc))[:200]}") from None
        else:  # pragma: no cover - defensive
            raise LLMError("Could not build a request the deployment accepts")

        latency = (time.perf_counter() - start) * 1000
        choice = response.choices[0]
        u = response.usage
        details = getattr(u, "completion_tokens_details", None)
        usage = Usage(
            prompt_tokens=getattr(u, "prompt_tokens", 0) or 0,
            completion_tokens=getattr(u, "completion_tokens", 0) or 0,
            reasoning_tokens=(getattr(details, "reasoning_tokens", 0) or 0) if details else 0,
            total_tokens=getattr(u, "total_tokens", 0) or 0,
            calls=1,
        )
        effective = {k: v for k, v in requested.items() if v is not None and k not in self.unsupported}
        for name in self.unsupported:
            if requested.get(name) is not None:
                effective[name] = "model-default"
        effective["max_completion_tokens"] = max_output_tokens
        log_event(
            "llm call",
            purpose=purpose,
            deployment=self.settings.chat_deployment,
            prompt_tokens=usage.prompt_tokens,
            completion_tokens=usage.completion_tokens,
            reasoning_tokens=usage.reasoning_tokens,
            total_tokens=usage.total_tokens,
            estimated_cost_usd=self.settings.cost(usage.prompt_tokens, usage.completion_tokens),
            latency_ms=round(latency, 1),
            attempts=total_attempts,
            finish_reason=choice.finish_reason,
            effective_params=effective,
        )
        if choice.finish_reason == "content_filter":
            cats = _filtered_categories(getattr(choice, "content_filter_results", None) or (choice.model_extra or {}).get("content_filter_results"))
            log_event("content filter blocked completion", logging.WARNING, purpose=purpose, categories=cats)
            raise ContentFilteredError("completion", cats or ["policy"])
        return ChatResult(choice.message, choice.finish_reason, usage, latency, effective, total_attempts)

    # ------------------------------------------------------------------ embeddings
    async def embed(self, texts: list[str], purpose: str = "embedding") -> tuple[list[list[float]], Usage]:
        if self.client is None or not self.settings.embedding_deployment:
            raise LLMNotConfigured("Azure OpenAI embedding deployment is not configured")
        vectors: list[list[float]] = []
        usage = Usage()
        for i in range(0, len(texts), 64):
            batch = texts[i:i + 64]
            start = time.perf_counter()
            response, attempts = await self._with_retries(
                purpose, lambda b=batch: self.client.embeddings.create(model=self.settings.embedding_deployment, input=b))
            vectors.extend(d.embedding for d in sorted(response.data, key=lambda d: d.index))
            tokens = getattr(response.usage, "prompt_tokens", 0) or 0
            usage = usage.add(Usage(embedding_tokens=tokens, total_tokens=tokens, calls=1))
            log_event("embedding call", purpose=purpose, deployment=self.settings.embedding_deployment, inputs=len(batch),
                      embedding_tokens=tokens, attempts=attempts, latency_ms=round((time.perf_counter() - start) * 1000, 1),
                      estimated_cost_usd=self.settings.cost(0, 0, tokens))
        return vectors, usage
