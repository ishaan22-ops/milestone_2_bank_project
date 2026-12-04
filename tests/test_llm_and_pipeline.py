"""Azure OpenAI error handling (429, timeout, content filter, unsupported params) and the
grounded-answer pipeline, using fake clients (no network)."""
import json
from dataclasses import replace
from types import SimpleNamespace

import httpx
import openai
import pytest

from llm import ContentFilteredError, LLMClient, LLMUnavailable
from pipeline import RagPipeline
from prompts import PromptRegistry
from rag import Hit
from settings import Settings

REQ = httpx.Request("POST", "https://example.openai.azure.com/openai/deployments/x/chat/completions")
SETTINGS = replace(Settings(), azure_endpoint="https://example", azure_api_key="k", chat_deployment="gpt-5-nano",
                   embedding_deployment="emb", llm_max_retries=3, similarity_threshold=0.35, top_k=4)


def status_error(cls, status, body=None, headers=None):
    return cls("error", response=httpx.Response(status, request=REQ, headers=headers or {}), body=body)


def completion(content="{}", finish="stop", tool_calls=None):
    usage = SimpleNamespace(prompt_tokens=100, completion_tokens=20, total_tokens=120,
                            completion_tokens_details=SimpleNamespace(reasoning_tokens=0))
    message = SimpleNamespace(content=content, tool_calls=tool_calls)
    return SimpleNamespace(choices=[SimpleNamespace(message=message, finish_reason=finish, model_extra={})], usage=usage)


class FakeCompletions:
    def __init__(self, outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    async def create(self, **kwargs):
        self.calls.append(kwargs)
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


class FakeEmbeddings:
    async def create(self, model, input):  # noqa: A002 - SDK signature
        return SimpleNamespace(data=[SimpleNamespace(index=i, embedding=[0.1, 0.2]) for i in range(len(input))],
                               usage=SimpleNamespace(prompt_tokens=7))


def make_llm(outcomes):
    completions = FakeCompletions(outcomes)
    client = SimpleNamespace(chat=SimpleNamespace(completions=completions), embeddings=FakeEmbeddings())
    llm = LLMClient(SETTINGS, client=client)
    sleeps = []

    async def fake_sleep(seconds):
        sleeps.append(seconds)

    llm._sleep = fake_sleep
    return llm, completions, sleeps


async def chat(llm, **kw):
    params = {"purpose": "test", "temperature": 0.0, "top_p": 1.0, "max_output_tokens": 100, "reasoning_effort": "minimal"}
    params.update(kw)
    return await llm.chat([{"role": "user", "content": "hi"}], **params)


async def test_rate_limit_is_retried_with_retry_after():
    llm, completions, sleeps = make_llm([
        status_error(openai.RateLimitError, 429, headers={"retry-after": "2"}),
        status_error(openai.RateLimitError, 429),
        completion('{"ok": true}'),
    ])
    result = await chat(llm)
    assert result.attempts == 3 and len(completions.calls) == 3
    assert sleeps[0] == 2.0 and 0 < sleeps[1] < 2
    assert result.usage.total_tokens == 120


async def test_timeout_exhausts_retries_with_backoff():
    llm, completions, sleeps = make_llm([openai.APITimeoutError(request=REQ)] * 4)
    with pytest.raises(LLMUnavailable) as err:
        await chat(llm)
    assert err.value.reason == "timeout" and len(completions.calls) == 4
    assert sleeps == sorted(sleeps) and len(sleeps) == 3  # exponential back-off


async def test_server_error_then_success():
    llm, _, _ = make_llm([status_error(openai.InternalServerError, 503), completion("{}")])
    assert (await chat(llm)).attempts == 2


async def test_prompt_content_filter_is_reported_not_retried():
    body = {"error": {"code": "content_filter", "message": "filtered",
                      "innererror": {"content_filter_result": {"violence": {"filtered": True, "severity": "high"},
                                                               "jailbreak": {"filtered": True, "detected": True}}}}}
    llm, completions, _ = make_llm([status_error(openai.BadRequestError, 400, body=body)])
    with pytest.raises(ContentFilteredError) as err:
        await chat(llm)
    assert err.value.stage == "prompt" and set(err.value.categories) == {"violence", "jailbreak"}
    assert len(completions.calls) == 1


async def test_completion_content_filter():
    llm, _, _ = make_llm([completion("", finish="content_filter")])
    with pytest.raises(ContentFilteredError) as err:
        await chat(llm)
    assert err.value.stage == "completion"


async def test_unsupported_temperature_is_dropped_and_reported():
    body = {"error": {"code": "unsupported_value", "param": "temperature", "message": "Only the default (1) value is supported."}}
    llm, completions, _ = make_llm([status_error(openai.BadRequestError, 400, body=body), completion("{}"), completion("{}")])
    result = await chat(llm)
    assert "temperature" in completions.calls[0] and "temperature" not in completions.calls[1]
    assert result.effective_params["temperature"] == "model-default"
    await chat(llm)  # remembered: no second rejected call
    assert "temperature" not in completions.calls[2] and len(completions.calls) == 3
    assert completions.calls[1]["max_completion_tokens"] == 100


# ----------------------------------------------------------------------------- pipeline
class FakeStore:
    def __init__(self, hits):
        self.hits = hits

    def search(self, vector, top_k, collection=None):
        return self.hits[:top_k]


HITS = [Hit(0.61, "fees-and-charges-schedule.pdf", 1, "fees#0", "A cross-currency markup of 3.5% applies.", "bank-policies/fees"),
        Hit(0.30, "privacy-policy.txt", 2, "privacy#3", "We never sell personal data.", "bank-policies/privacy")]
TEMPLATE = PromptRegistry(__import__("os").environ["PROMPTS_DIR"]).get("rag_answer", 3)


def answer_json(**kw):
    data = {"answer": "A 3.5% markup plus GST applies.", "answer_found": True,
            "sources": [{"document": "fees-and-charges-schedule.pdf", "page": 1}], "confidence": 0.9}
    data.update(kw)
    return json.dumps(data)


async def test_no_chunk_above_threshold_returns_not_found_without_calling_model():
    llm, completions, _ = make_llm([])
    result = await RagPipeline(SETTINGS, llm, FakeStore([HITS[1]])).answer("share price?", TEMPLATE)
    assert result.status == "not_found" and not result.model_called and completions.calls == []
    assert "could not find this in the bank's documents" in result.answer.lower()


async def test_grounded_answer_with_validated_sources():
    llm, completions, _ = make_llm([completion(answer_json())])
    result = await RagPipeline(SETTINGS, llm, FakeStore(HITS)).answer("overseas fee?", TEMPLATE)
    assert result.status == "answered" and result.format_valid
    assert result.sources == [{"document": "fees-and-charges-schedule.pdf", "page": 1, "similarity": 0.61}]
    assert completions.calls[0]["response_format"]["type"] == "json_schema"
    assert "privacy-policy.txt" not in completions.calls[0]["messages"][-1]["content"]  # below-threshold chunk excluded


async def test_answer_without_valid_source_is_blocked():
    llm, _, _ = make_llm([completion(answer_json(sources=[{"document": "invented.pdf", "page": 9}]))])
    result = await RagPipeline(SETTINGS, llm, FakeStore(HITS)).answer("overseas fee?", TEMPLATE)
    assert result.status == "not_found" and "blocked_answer_without_source" in result.grounding_flags


async def test_invalid_json_is_not_returned():
    llm, _, _ = make_llm([completion("Sure! The fee is 3.5%.")])
    result = await RagPipeline(SETTINGS, llm, FakeStore(HITS)).answer("overseas fee?", TEMPLATE)
    assert result.status == "invalid_output" and not result.format_valid and "3.5" not in result.answer


async def test_model_reported_not_found():
    llm, _, _ = make_llm([completion(answer_json(answer_found=False, sources=[], confidence=0.0))])
    result = await RagPipeline(SETTINGS, llm, FakeStore(HITS)).answer("car loan rate?", TEMPLATE)
    assert result.status == "not_found"
