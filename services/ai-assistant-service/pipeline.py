"""Grounded question answering: retrieve -> threshold gate -> prompt -> generate -> validate.

Used by POST /ai/chat and by the experiment runner (eval/run_experiments.py), so experiments
measure exactly the production code path with one setting changed at a time.
"""
from __future__ import annotations

import json
import time
from dataclasses import dataclass, field

from pydantic import BaseModel, Field, ValidationError, field_validator

from guardrails import NOT_FOUND_MESSAGE, check_output
from llm import LLMClient, Usage
from prompts import PromptTemplate
from rag import Hit, VectorStore, format_context
from settings import Settings

RAG_SCHEMA = {
    "type": "json_schema",
    "json_schema": {
        "name": "grounded_answer",
        "strict": True,
        "schema": {
            "type": "object",
            "additionalProperties": False,
            "required": ["answer", "answer_found", "sources", "confidence"],
            "properties": {
                "answer": {"type": "string"},
                "answer_found": {"type": "boolean"},
                "sources": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["document", "page"],
                        "properties": {"document": {"type": "string"}, "page": {"type": "integer"}},
                    },
                },
                "confidence": {"type": "number"},
            },
        },
    },
}


class SourceRef(BaseModel):
    document: str = Field(min_length=1, max_length=200)
    page: int = Field(ge=1, le=10000)


class GroundedAnswer(BaseModel):
    """Contract the model's JSON must satisfy before anything reaches the client."""

    answer: str = Field(min_length=1, max_length=3000)
    answer_found: bool
    sources: list[SourceRef]
    confidence: float = Field(ge=0.0, le=1.0)

    @field_validator("answer")
    @classmethod
    def not_blank(cls, v: str) -> str:
        if not v.strip():
            raise ValueError("answer is blank")
        return v.strip()


@dataclass
class PipelineResult:
    status: str  # answered | not_found | invalid_output | content_filtered
    answer: str
    sources: list[dict] = field(default_factory=list)
    confidence: float = 0.0
    hits: list[Hit] = field(default_factory=list)
    passing_hits: list[Hit] = field(default_factory=list)
    usage: Usage = field(default_factory=Usage)
    effective_params: dict = field(default_factory=dict)
    raw_output: str = ""
    format_valid: bool = False
    grounding_flags: list[str] = field(default_factory=list)
    latency_ms: float = 0.0
    retrieval_ms: float = 0.0
    model_called: bool = False


def parse_answer(text: str) -> GroundedAnswer | None:
    try:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end < 0:
            return None
        return GroundedAnswer.model_validate(json.loads(text[start:end + 1]))
    except (json.JSONDecodeError, ValidationError):
        return None


class RagPipeline:
    def __init__(self, settings: Settings, llm: LLMClient, store: VectorStore):
        self.settings = settings
        self.llm = llm
        self.store = store

    async def retrieve(self, question: str, *, top_k: int, threshold: float, collection: str | None = None) -> tuple[list[Hit], list[Hit], Usage]:
        vectors, usage = await self.llm.embed([question], purpose="query")
        hits = self.store.search(vectors[0], top_k, collection)
        return hits, [h for h in hits if h.score >= threshold], usage

    def _response_format(self, mode: str) -> dict | None:
        return {"json_schema": RAG_SCHEMA, "json_object": {"type": "json_object"}}.get(mode)

    async def answer(
        self,
        question: str,
        template: PromptTemplate,
        *,
        settings: Settings | None = None,
        collection: str | None = None,
        use_retrieval: bool = True,
    ) -> PipelineResult:
        """``question`` must already be PII-masked and guardrail-checked."""
        s = settings or self.settings
        t0 = time.perf_counter()
        usage = Usage()
        hits: list[Hit] = []
        passing: list[Hit] = []
        if use_retrieval:
            hits, passing, emb_usage = await self.retrieve(question, top_k=s.top_k, threshold=s.similarity_threshold, collection=collection)
            usage = usage.add(emb_usage)
            retrieval_ms = (time.perf_counter() - t0) * 1000
            if not passing:
                # threshold gate: nothing relevant enough -> safe answer, the model is NOT called
                return PipelineResult("not_found", NOT_FOUND_MESSAGE, hits=hits, usage=usage, retrieval_ms=retrieval_ms,
                                      latency_ms=retrieval_ms, grounding_flags=["no_chunk_above_threshold"])
            context = format_context(passing)
        else:
            retrieval_ms = 0.0
            context = "(no documents provided)"

        messages = template.render(context=context, question=question)
        result = await self.llm.chat(
            messages,
            purpose=f"rag_answer.v{template.version}",
            temperature=s.temperature,
            top_p=s.top_p,
            max_output_tokens=s.max_output_tokens,
            reasoning_effort=s.reasoning_effort,
            response_format=self._response_format(s.response_format),
        )
        usage = usage.add(result.usage)
        raw = result.message.content or ""
        parsed = parse_answer(raw)
        out = PipelineResult("answered", "", hits=hits, passing_hits=passing, usage=usage, effective_params=result.effective_params,
                             raw_output=raw, retrieval_ms=retrieval_ms, model_called=True, format_valid=parsed is not None)
        out.latency_ms = (time.perf_counter() - t0) * 1000

        if parsed is None:
            out.status, out.answer = "invalid_output", "I could not produce a validated answer from the bank's documents."
            out.grounding_flags.append("output_schema_invalid")
            return out

        # grounding guardrail: every cited source must be one of the retrieved excerpts
        retrieved = {(h.document, h.page) for h in passing}
        valid_sources = [src for src in parsed.sources if (src.document, src.page) in retrieved]
        if len(valid_sources) < len(parsed.sources):
            out.grounding_flags.append("dropped_unretrieved_citation")
        if not parsed.answer_found:
            out.status, out.answer = "not_found", NOT_FOUND_MESSAGE
            out.grounding_flags.append("model_reported_not_found")
            return out
        if not valid_sources:
            # no source -> no answer
            out.status, out.answer = "not_found", NOT_FOUND_MESSAGE
            out.grounding_flags.append("blocked_answer_without_source")
            return out

        checked = check_output(parsed.answer)
        out.grounding_flags += checked.flags
        out.answer = checked.text
        if checked.leaked_prompt:
            out.status = "not_found"
            return out
        best = {}
        for h in passing:
            best[(h.document, h.page)] = max(best.get((h.document, h.page), 0), h.score)
        seen = set()
        for src in valid_sources:
            key = (src.document, src.page)
            if key not in seen:
                seen.add(key)
                out.sources.append({"document": src.document, "page": src.page, "similarity": best.get(key)})
        out.confidence = round(parsed.confidence, 2)
        return out
