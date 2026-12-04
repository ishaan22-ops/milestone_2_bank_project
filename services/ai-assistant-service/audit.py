"""Audit store for every AI request (PostgreSQL ai-db, owned by ai-assistant-service).

Stored per request: timestamp, user id, correlation id, endpoint, prompt template + version,
model deployment, token counts, estimated cost, latency, retrieved sources, guardrail outcome
and flags, tool calls, escalation. Free text is stored only after PII masking (and is masked
again here as defence in depth); raw questions are never persisted.
"""
from __future__ import annotations

import logging
import time
import uuid
from datetime import datetime, timezone

from sqlalchemy import JSON, Boolean, DateTime, Float, Integer, String, Text, create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column

import common
from common import log_event
from guardrails import mask_pii


class Base(DeclarativeBase):
    pass


class AuditRecord(Base):
    __tablename__ = "ai_audit_log"
    id: Mapped[int] = mapped_column(primary_key=True)
    timestamp: Mapped[datetime] = mapped_column(DateTime(timezone=True), index=True, default=lambda: datetime.now(timezone.utc))
    user_id: Mapped[int | None] = mapped_column(Integer, index=True, nullable=True)
    correlation_id: Mapped[str] = mapped_column(String(64), index=True)
    endpoint: Mapped[str] = mapped_column(String(40))
    prompt_template: Mapped[str | None] = mapped_column(String(60), nullable=True)
    prompt_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    model_deployment: Mapped[str | None] = mapped_column(String(80), nullable=True)
    agent_backend: Mapped[str | None] = mapped_column(String(20), nullable=True)
    prompt_tokens: Mapped[int] = mapped_column(Integer, default=0)
    completion_tokens: Mapped[int] = mapped_column(Integer, default=0)
    reasoning_tokens: Mapped[int] = mapped_column(Integer, default=0)
    total_tokens: Mapped[int] = mapped_column(Integer, default=0)
    embedding_tokens: Mapped[int] = mapped_column(Integer, default=0)
    estimated_cost_usd: Mapped[float] = mapped_column(Float, default=0.0)
    latency_ms: Mapped[float] = mapped_column(Float, default=0.0)
    retrieved_sources: Mapped[list] = mapped_column(JSON, default=list)
    top_similarity: Mapped[float | None] = mapped_column(Float, nullable=True)
    guardrail_outcome: Mapped[str] = mapped_column(String(40), index=True)
    guardrail_flags: Mapped[list] = mapped_column(JSON, default=list)
    pii_types_masked: Mapped[list] = mapped_column(JSON, default=list)
    tool_calls: Mapped[list] = mapped_column(JSON, default=list)
    confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    escalated: Mapped[bool] = mapped_column(Boolean, default=False)
    masked_question: Mapped[str] = mapped_column(Text, default="")


class Escalation(Base):
    __tablename__ = "escalations"
    id: Mapped[str] = mapped_column(String(12), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=lambda: datetime.now(timezone.utc))
    user_id: Mapped[int] = mapped_column(Integer, index=True)
    correlation_id: Mapped[str] = mapped_column(String(64))
    reason: Mapped[str] = mapped_column(String(40))
    masked_question: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(12), default="OPEN")


class AuditStore:
    def __init__(self, database_url: str):
        self.engine = create_engine(database_url, pool_pre_ping=True)

    def init(self, retries: int = 30) -> None:
        for attempt in range(retries):
            try:
                Base.metadata.create_all(self.engine)
                return
            except OperationalError:
                log_event("audit database not ready, retrying", logging.WARNING, attempt=attempt + 1)
                time.sleep(2)
        raise RuntimeError("audit database unavailable")

    def record(self, **fields) -> int | None:
        """Persist one audit record. Never raises: auditing failure is logged loudly instead."""
        fields.setdefault("correlation_id", common.correlation_id_var.get())
        fields["masked_question"] = mask_pii(fields.get("masked_question", ""))[0][:1000]
        try:
            with Session(self.engine) as db:
                row = AuditRecord(**fields)
                db.add(row)
                db.commit()
                record_id = row.id
        except Exception as exc:  # noqa: BLE001
            log_event("AUDIT WRITE FAILED", logging.ERROR, error=str(exc)[:300])
            return None
        log_event("audit", audit_id=record_id, **{k: v for k, v in fields.items() if k != "masked_question"})
        return record_id

    def escalate(self, user_id: int, reason: str, masked_question: str) -> str:
        ref = "ESC-" + uuid.uuid4().hex[:8].upper()
        with Session(self.engine) as db:
            db.add(Escalation(id=ref, user_id=user_id, correlation_id=common.correlation_id_var.get(), reason=reason,
                              masked_question=mask_pii(masked_question)[0][:1000]))
            db.commit()
        log_event("escalated to human", logging.WARNING, escalation_id=ref, reason=reason, user_id=user_id)
        return ref

    def recent(self, limit: int = 50, outcome: str | None = None, correlation_id: str | None = None) -> list[dict]:
        with Session(self.engine) as db:
            query = select(AuditRecord)
            if outcome:
                query = query.where(AuditRecord.guardrail_outcome == outcome)
            if correlation_id:
                query = query.where(AuditRecord.correlation_id == correlation_id)
            rows = db.scalars(query.order_by(AuditRecord.id.desc()).limit(limit)).all()
            return [self._row(r) for r in rows]

    def escalations(self, limit: int = 50) -> list[dict]:
        with Session(self.engine) as db:
            rows = db.scalars(select(Escalation).order_by(Escalation.created_at.desc()).limit(limit)).all()
            return [{"id": r.id, "created_at": r.created_at.isoformat(), "user_id": r.user_id, "correlation_id": r.correlation_id,
                     "reason": r.reason, "masked_question": r.masked_question, "status": r.status} for r in rows]

    def usage_summary(self) -> dict:
        with Session(self.engine) as db:
            agg = db.execute(select(
                func.count(AuditRecord.id), func.sum(AuditRecord.prompt_tokens), func.sum(AuditRecord.completion_tokens),
                func.sum(AuditRecord.reasoning_tokens), func.sum(AuditRecord.total_tokens), func.sum(AuditRecord.embedding_tokens),
                func.sum(AuditRecord.estimated_cost_usd), func.avg(AuditRecord.latency_ms),
            ).where(AuditRecord.total_tokens > 0)).one()
            total_requests = db.scalar(select(func.count(AuditRecord.id))) or 0
            by_endpoint = db.execute(select(AuditRecord.endpoint, func.count(AuditRecord.id), func.avg(AuditRecord.total_tokens),
                                            func.avg(AuditRecord.estimated_cost_usd))
                                     .where(AuditRecord.total_tokens > 0).group_by(AuditRecord.endpoint)).all()
            outcomes = db.execute(select(AuditRecord.guardrail_outcome, func.count(AuditRecord.id)).group_by(AuditRecord.guardrail_outcome)).all()
        calls, p, c, r, t, e, cost, latency = agg
        calls = calls or 0
        avg_cost = (cost or 0) / calls if calls else 0
        return {
            "requests_total": total_requests,
            "requests_that_called_the_model": calls,
            "tokens": {"prompt": p or 0, "completion": c or 0, "reasoning": r or 0, "total": t or 0, "embedding": e or 0},
            "avg_tokens_per_model_request": round((t or 0) / calls, 1) if calls else 0,
            "estimated_cost_usd_total": round(cost or 0, 6),
            "estimated_cost_usd_per_1000_questions": round(avg_cost * 1000, 4),
            "avg_latency_ms": round(latency or 0, 1),
            "by_endpoint": [{"endpoint": ep, "requests": n, "avg_total_tokens": round(at or 0, 1),
                             "cost_per_1000_usd": round((ac or 0) * 1000, 4)} for ep, n, at, ac in by_endpoint],
            "guardrail_outcomes": {o: n for o, n in outcomes},
        }

    @staticmethod
    def _row(r: AuditRecord) -> dict:
        return {
            "id": r.id, "timestamp": r.timestamp.isoformat(), "user_id": r.user_id, "correlation_id": r.correlation_id,
            "endpoint": r.endpoint, "prompt_template": r.prompt_template, "prompt_version": r.prompt_version,
            "model_deployment": r.model_deployment, "agent_backend": r.agent_backend,
            "tokens": {"prompt": r.prompt_tokens, "completion": r.completion_tokens, "reasoning": r.reasoning_tokens,
                       "total": r.total_tokens, "embedding": r.embedding_tokens},
            "estimated_cost_usd": r.estimated_cost_usd, "latency_ms": r.latency_ms, "retrieved_sources": r.retrieved_sources,
            "top_similarity": r.top_similarity, "guardrail_outcome": r.guardrail_outcome, "guardrail_flags": r.guardrail_flags,
            "pii_types_masked": r.pii_types_masked, "tool_calls": r.tool_calls, "confidence": r.confidence,
            "escalated": r.escalated, "masked_question": r.masked_question,
        }

