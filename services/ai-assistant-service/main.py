"""ai-assistant-service: chat endpoint, RAG pipeline, prompt management, guardrails and audit log.

Endpoints
  POST /ai/chat                  grounded Q&A over bank documents (routes "my transactions" to the agent)
  POST /ai/explain-transactions  tool-calling agent over the caller's own recent transactions
  POST /ai/ingest                (ADMIN) ingest / re-ingest documents from Azure Blob Storage
  GET  /ai/index/stats           (ADMIN) vector collection statistics
  GET  /ai/audit                 (ADMIN) audit log
  GET  /ai/usage                 (ADMIN) token usage and cost per 1,000 questions
  GET  /ai/escalations           (ADMIN) human escalation queue
  GET  /ai/config                effective (non-secret) configuration and prompt catalogue
  GET  /health
"""
from __future__ import annotations

import json
import logging
import os
import time
from collections import defaultdict, deque
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Query
from fastapi.responses import JSONResponse
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

import common
from agent import FoundryAgentBackend, explain_transactions
from audit import AuditStore
from common import ApiError, Principal, current_user, error_response, log_event, require_admin
from guardrails import DISCLAIMER, ESCALATION_MESSAGE, NOT_FOUND_MESSAGE, check_input, check_output, mask_pii, wants_transaction_explanation
from llm import ContentFilteredError, LLMClient, LLMError, LLMNotConfigured, Usage
from pipeline import RagPipeline
from prompts import PromptRegistry
from rag import Ingestor, VectorStore, count_tokens
from settings import Settings

settings = Settings()
llm = LLMClient(settings)
store = VectorStore(settings)
ingestor = Ingestor(settings, llm, store)
pipeline = RagPipeline(settings, llm, store)
prompts = PromptRegistry(settings.prompts_dir)
audit = AuditStore(os.getenv("DATABASE_URL", "sqlite:///./ai.db"))
foundry = FoundryAgentBackend(settings)
_windows: dict[int, deque] = defaultdict(deque)

CONTENT_FILTER_MESSAGE = ("I can't help with that request because it was flagged by the safety filter. "
                          "Please rephrase your banking question.")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    audit.init()
    for attempt in range(30):
        try:
            store.ensure()
            break
        except Exception as exc:  # noqa: BLE001
            log_event("vector database not ready, retrying", logging.WARNING, attempt=attempt + 1, error=str(exc)[:120])
            time.sleep(2)
    log_event("ai-assistant-service ready", rag_prompt=prompts.get("rag_answer", settings.rag_prompt_version).label,
              explain_prompt=prompts.get("transaction_explainer", settings.explain_prompt_version).label,
              chat_deployment=settings.chat_deployment, embedding_deployment=settings.embedding_deployment,
              agent_backend=settings.agent_backend)
    yield


app = FastAPI(title="ai-assistant-service", version="1.0.0", lifespan=lifespan)
common.install(app)


class ChatRequest(BaseModel):
    question: str = Field(max_length=20000, description="Customer question (limit enforced by guardrails: MAX_INPUT_CHARS)")
    account_id: int | None = Field(default=None, description="Optional account for transaction questions")


class ExplainRequest(BaseModel):
    account_id: int | None = None
    question: str = Field(default="Explain my last three transactions in plain language.", max_length=20000)


class IngestRequest(BaseModel):
    blob_name: str | None = Field(default=None, description="Only (re)ingest this blob")
    force: bool = Field(default=False, description="Re-embed even if the blob is unchanged")


def rate_limit(principal: Principal, endpoint: str, masked: str = "") -> None:
    now = time.monotonic()
    window = _windows[principal.user_id]
    while window and now - window[0] > 60:
        window.popleft()
    if len(window) >= settings.rate_limit_per_minute:
        audit.record(user_id=principal.user_id, endpoint=endpoint, guardrail_outcome="blocked_rate_limit",
                     guardrail_flags=["ai_rate_limit"], masked_question=masked)
        retry = int(60 - (now - window[0])) + 1
        raise ApiError(429, "AI_RATE_LIMITED", f"AI assistant limit of {settings.rate_limit_per_minute} requests per minute reached; retry in {retry}s",
                       {"retry_after_seconds": retry})
    window.append(now)


def envelope(status: str, answer: str, *, sources=None, confidence=None, usage: Usage | None = None, template=None,
             guard=None, extra: dict | None = None) -> dict:
    body = {
        "status": status,
        "answer": answer,
        "sources": sources or [],
        "confidence": confidence,
        "escalation": None,
        "guardrails": guard or {},
        "usage": (usage or Usage()).as_dict(settings),
        "model": {"deployment": settings.chat_deployment, "prompt_template": template.id if template else None,
                  "prompt_version": template.version if template else None},
        "correlation_id": common.correlation_id_var.get(),
        "disclaimer": DISCLAIMER,
    }
    if extra:
        body.update(extra)
    return body


def escalate(body: dict, principal: Principal, reason: str, masked: str) -> dict:
    ref = audit.escalate(principal.user_id, reason, masked)
    body["escalation"] = {"required": True, "reference": ref, "reason": reason, "message": ESCALATION_MESSAGE.format(ref=ref)}
    return body


def guard_info(decision, outcome: str | None = None, extra_flags: list[str] | None = None) -> dict:
    return {"outcome": outcome or decision.outcome, "pii_masked": decision.pii_types, "flags": decision.flags + (extra_flags or [])}


def pre_checks(principal: Principal, text: str, endpoint: str):
    """Rate limit + input guardrails. Returns the decision, or a ready response for non-allowed input."""
    masked_preview = mask_pii(text[:settings.max_input_chars])[0]
    rate_limit(principal, endpoint, masked_preview)
    decision = check_input(text, max_chars=settings.max_input_chars, max_tokens=settings.max_input_tokens,
                           token_count=count_tokens(text) if len(text) <= settings.max_input_chars else None)
    if decision.decision == "allow":
        return decision, None
    audit.record(user_id=principal.user_id, endpoint=endpoint, guardrail_outcome=decision.outcome, guardrail_flags=decision.flags,
                 pii_types_masked=decision.pii_types, masked_question=decision.masked_text, escalated=decision.decision == "escalate")
    if decision.decision == "block":
        log_event("input blocked", logging.WARNING, outcome=decision.outcome, flags=decision.flags)
        return decision, error_response(decision.http_status, decision.outcome.upper(), decision.message,
                                        {"guardrails": guard_info(decision), "disclaimer": DISCLAIMER})
    if decision.decision == "escalate":
        body = envelope("escalated", "Connecting you with a human banking specialist.", guard=guard_info(decision))
        return decision, JSONResponse(escalate(body, principal, "customer_requested_human", decision.masked_text))
    return decision, JSONResponse(envelope("refused", decision.message, guard=guard_info(decision)))


# ----------------------------------------------------------------------------- endpoints
@app.get("/health")
async def health():
    checks = {"azure_openai_configured": llm.configured, "embedding_configured": bool(settings.embedding_deployment),
              "blob_configured": bool(settings.blob_connection_string), "prompts_loaded": len(prompts.templates) > 0}
    try:
        checks["vector_db"] = True
        chunk_count = await run_in_threadpool(store.count)
    except Exception:  # noqa: BLE001
        checks["vector_db"], chunk_count = False, None
    try:
        await run_in_threadpool(audit.recent, 1)
        checks["audit_db"] = True
    except Exception:  # noqa: BLE001
        checks["audit_db"] = False
    ok = all(checks.values())
    return {"status": "ok" if ok else "degraded", "service": "ai-assistant-service", "checks": checks,
            "indexed_chunks": chunk_count, "agent_backend": settings.agent_backend,
            "foundry_agent": {"configured": bool(settings.foundry_project_endpoint), "last_error": foundry.last_error or None}}


@app.get("/ai/config")
def config(principal: Principal = Depends(current_user)):
    return {"settings": settings.public_view(), "prompts": prompts.catalogue(),
            "active": {"rag": prompts.get("rag_answer", settings.rag_prompt_version).label,
                       "explain": prompts.get("transaction_explainer", settings.explain_prompt_version).label},
            "deployment_rejected_params": sorted(llm.unsupported)}


@app.post("/ai/chat")
async def chat(payload: ChatRequest, principal: Principal = Depends(current_user)):
    start = time.perf_counter()
    decision, early = pre_checks(principal, payload.question, "chat")
    if early:
        return early
    question = decision.masked_text  # the model and the logs only ever see masked text

    if wants_transaction_explanation(question):
        return await _explain(principal, question, payload.account_id, decision, start, endpoint="chat->explain")

    template = prompts.get("rag_answer", settings.rag_prompt_version)
    try:
        result = await pipeline.answer(question, template)
    except ContentFilteredError as exc:
        audit.record(user_id=principal.user_id, endpoint="chat", prompt_template=template.id, prompt_version=template.version,
                     model_deployment=settings.chat_deployment, guardrail_outcome=f"content_filtered_{exc.stage}",
                     guardrail_flags=decision.flags + [f"azure_filter:{c}" for c in exc.categories], pii_types_masked=decision.pii_types,
                     masked_question=question, latency_ms=round((time.perf_counter() - start) * 1000, 1))
        return envelope("refused", CONTENT_FILTER_MESSAGE, template=template,
                        guard=guard_info(decision, f"content_filtered_{exc.stage}", [f"azure_filter:{c}" for c in exc.categories]))
    except LLMError as exc:
        audit.record(user_id=principal.user_id, endpoint="chat", prompt_template=template.id, prompt_version=template.version,
                     model_deployment=settings.chat_deployment, guardrail_outcome="error_llm_unavailable", guardrail_flags=decision.flags,
                     pii_types_masked=decision.pii_types, masked_question=question)
        raise ApiError(exc.status, exc.code, str(exc)) from None

    outcome = {"answered": "allowed", "not_found": "not_found", "invalid_output": "blocked_invalid_output"}.get(result.status, result.status)
    if result.status == "not_found" and "blocked_answer_without_source" in result.grounding_flags:
        outcome = "blocked_ungrounded_answer"
    body = envelope(result.status, result.answer, sources=result.sources, confidence=result.confidence if result.model_called else 0.0,
                    usage=result.usage, template=template, guard=guard_info(decision, outcome, result.grounding_flags),
                    extra={"retrieval": {"top_k": settings.top_k, "threshold": settings.similarity_threshold,
                                         "top_similarity": result.hits[0].score if result.hits else None,
                                         "chunks_used": len(result.passing_hits)},
                           "generation": result.effective_params})
    low_conf = result.status == "answered" and result.confidence < settings.low_confidence_threshold
    if low_conf or result.status == "invalid_output":
        escalate(body, principal, "low_confidence" if low_conf else "invalid_model_output", question)
    audit.record(user_id=principal.user_id, endpoint="chat", prompt_template=template.id, prompt_version=template.version,
                 model_deployment=settings.chat_deployment if result.model_called else None,
                 prompt_tokens=result.usage.prompt_tokens, completion_tokens=result.usage.completion_tokens,
                 reasoning_tokens=result.usage.reasoning_tokens, total_tokens=result.usage.total_tokens,
                 embedding_tokens=result.usage.embedding_tokens, estimated_cost_usd=body["usage"]["estimated_cost_usd"],
                 latency_ms=round((time.perf_counter() - start) * 1000, 1),
                 retrieved_sources=[{"document": h.document, "page": h.page, "score": h.score} for h in result.hits],
                 top_similarity=result.hits[0].score if result.hits else None, guardrail_outcome=outcome,
                 guardrail_flags=decision.flags + result.grounding_flags, pii_types_masked=decision.pii_types,
                 confidence=result.confidence if result.model_called else None, escalated=bool(body["escalation"]),
                 masked_question=question)
    return body


@app.post("/ai/explain-transactions")
async def explain(payload: ExplainRequest, principal: Principal = Depends(current_user)):
    start = time.perf_counter()
    decision, early = pre_checks(principal, payload.question, "explain")
    if early:
        return early
    return await _explain(principal, decision.masked_text, payload.account_id, decision, start, endpoint="explain")


async def _explain(principal: Principal, question: str, account_id: int | None, decision, start: float, endpoint: str):
    template = prompts.get("transaction_explainer", settings.explain_prompt_version)
    try:
        result = await explain_transactions(llm, foundry, settings, template, principal, question, account_id)
    except ContentFilteredError as exc:
        audit.record(user_id=principal.user_id, endpoint=endpoint, prompt_template=template.id, prompt_version=template.version,
                     model_deployment=settings.chat_deployment, guardrail_outcome=f"content_filtered_{exc.stage}",
                     guardrail_flags=decision.flags, pii_types_masked=decision.pii_types, masked_question=question)
        return envelope("refused", CONTENT_FILTER_MESSAGE, template=template, guard=guard_info(decision, f"content_filtered_{exc.stage}"))
    except LLMError as exc:
        audit.record(user_id=principal.user_id, endpoint=endpoint, prompt_template=template.id, prompt_version=template.version,
                     model_deployment=settings.chat_deployment, guardrail_outcome="error_llm_unavailable", guardrail_flags=decision.flags,
                     pii_types_masked=decision.pii_types, masked_question=question)
        raise ApiError(exc.status, exc.code, str(exc)) from None

    try:
        data = json.loads(result.text[result.text.find("{"): result.text.rfind("}") + 1])
        answer, confidence = str(data["answer"]), float(data.get("confidence", 0.0))
        referenced = [str(x) for x in data.get("transactions_referenced", [])]
        format_valid = bool(answer.strip())
    except (ValueError, KeyError, TypeError):
        answer, confidence, referenced, format_valid = result.text.strip(), 0.0, [], False
    checked = check_output(answer)
    flags = decision.flags + checked.flags + (["tool_access_denied"] * min(result.denied_tool_calls, 1))
    if not format_valid:
        flags.append("output_schema_invalid")
    data_used = any(t["tool"] == "get_recent_transactions" and t["status"] == "ok" for t in result.tool_trace)
    outcome = "allowed_tool_call" if data_used else ("refused_tool_access_denied" if result.denied_tool_calls else "allowed_no_data")
    body = envelope("answered" if data_used else "no_data", checked.text or NOT_FOUND_MESSAGE, confidence=round(confidence, 2),
                    usage=result.usage, template=template, guard=guard_info(decision, outcome, flags),
                    extra={"tool_calls": result.tool_trace, "transactions_referenced": referenced, "agent_backend": result.backend,
                           "generation": result.effective_params})
    if data_used and confidence < settings.low_confidence_threshold:
        escalate(body, principal, "low_confidence", question)
    audit.record(user_id=principal.user_id, endpoint=endpoint, prompt_template=template.id, prompt_version=template.version,
                 model_deployment=settings.chat_deployment, agent_backend=result.backend,
                 prompt_tokens=result.usage.prompt_tokens, completion_tokens=result.usage.completion_tokens,
                 reasoning_tokens=result.usage.reasoning_tokens, total_tokens=result.usage.total_tokens,
                 estimated_cost_usd=body["usage"]["estimated_cost_usd"], latency_ms=round((time.perf_counter() - start) * 1000, 1),
                 guardrail_outcome=outcome, guardrail_flags=flags, pii_types_masked=decision.pii_types, tool_calls=result.tool_trace,
                 confidence=confidence, escalated=bool(body["escalation"]), masked_question=question)
    return body


@app.post("/ai/ingest")
async def ingest(payload: IngestRequest | None = None, principal: Principal = Depends(current_user)):
    require_admin(principal)
    payload = payload or IngestRequest()
    try:
        report = await ingestor.run(blob_name=payload.blob_name, force=payload.force)
    except LLMNotConfigured as exc:
        raise ApiError(503, exc.code, str(exc)) from None
    except LLMError as exc:
        raise ApiError(exc.status, exc.code, str(exc)) from None
    except RuntimeError as exc:
        raise ApiError(503, "BLOB_NOT_CONFIGURED", str(exc)) from None
    audit.record(user_id=principal.user_id, endpoint="ingest", model_deployment=settings.embedding_deployment,
                 embedding_tokens=report.usage.get("embedding_tokens", 0), total_tokens=report.usage.get("embedding_tokens", 0),
                 estimated_cost_usd=report.usage.get("estimated_cost_usd", 0), latency_ms=report.duration_ms,
                 guardrail_outcome="admin_ingestion", guardrail_flags=[f"{d['document']}:{d['status']}" for d in report.documents])
    return {"summary": report.summary(), "documents": report.documents, "removed": report.removed, "container": report.container,
            "collection": report.collection, "duration_ms": report.duration_ms, "usage": report.usage,
            "chunking": {"size_tokens": settings.chunk_size_tokens, "overlap_tokens": settings.chunk_overlap_tokens, "tokenizer": "cl100k_base"}}


@app.get("/ai/index/stats")
def index_stats(principal: Principal = Depends(current_user)):
    require_admin(principal)
    store.ensure()
    per_doc = store.indexed_blob_paths(settings.collection)
    info = store.client.get_collection(settings.collection)
    return {"collection": settings.collection, "points_count": store.count(), "status": str(info.status),
            "vector_size": settings.embedding_dimensions, "distance": "cosine",
            "documents": [{"blob_path": k, "chunks": v} for k, v in sorted(per_doc.items())]}


@app.get("/ai/audit")
def get_audit(principal: Principal = Depends(current_user), limit: int = Query(50, ge=1, le=500),
              outcome: str | None = None, correlation_id: str | None = None):
    require_admin(principal)
    return audit.recent(limit, outcome, correlation_id)


@app.get("/ai/usage")
def usage(principal: Principal = Depends(current_user)):
    require_admin(principal)
    summary = audit.usage_summary()
    summary["pricing_usd_per_1m_tokens"] = {"input": settings.price_input_per_1m, "output": settings.price_output_per_1m,
                                            "embedding": settings.price_embedding_per_1m}
    return summary


@app.get("/ai/escalations")
def escalations(principal: Principal = Depends(current_user), limit: int = Query(50, ge=1, le=500)):
    require_admin(principal)
    return audit.escalations(limit)

