# 02 · LLM fundamentals applied to the assistant

## Model and deployments

| Purpose | Azure OpenAI deployment | Notes |
|---|---|---|
| Answers, transaction explanations, tool calling | `gpt-5-nano` (GlobalStandard, 50K TPM) | reasoning model; 400K-token context window, up to 128K output tokens |
| Embeddings for RAG | `text-embedding-3-small` (Standard) | 1,536 dimensions, 8,191-token input limit |

Both deployments live in the Azure AI Foundry resource and are called from ai-assistant-service only
(`llm.py`). No other model provider is used.

## Key concepts and how they show up here

**Tokens.** Models read and bill text as tokens: sub-word pieces, about ¾ of an English word on
average. Numbers such as `INR 25,000` or an account number split into several tokens. The service
counts tokens in three places: `tiktoken` (`cl100k_base`) when chunking documents and enforcing the
input limit, and the `usage` block of every Azure OpenAI response for billing and audit. Every chat call
logs `prompt_tokens`, `completion_tokens` (which includes hidden `reasoning_tokens`), `total_tokens`,
`embedding_tokens`, latency and the estimated cost. The same numbers go into the audit record and are
summed by `GET /ai/usage`.

**Context window.** This is the maximum number of tokens (prompt + output) in one call. gpt-5-nano
allows 400K, but a larger prompt costs more, is slower, and spreads the model's attention thinner. The
assistant therefore uses a **deliberate budget** far below the limit:

| Part of the prompt | Tokens (typical) | Control |
|---|---|---|
| System instructions + rules (`rag_answer.v3`) | ~430 | versioned prompt file |
| Two few-shot examples | ~330 | prompt v3 only |
| Retrieved excerpts (top-k 4 × ≤ 200) | ~650 (max 800) | `TOP_K`, `CHUNK_SIZE_TOKENS` |
| Customer question | ≤ 400 (2,000 characters) | `MAX_INPUT_TOKENS`, `MAX_INPUT_CHARS` |
| Output incl. reasoning | ≤ 800 | `MAX_OUTPUT_TOKENS` → `max_completion_tokens` |

Measured average prompt: **1,322 tokens** (E4, top-k 4). The worst case stays under 2,500 tokens.

**Hallucination.** The model produces fluent text that is not supported by any source. A banking
assistant must not invent a fee, a deadline or an interest rate. E1 shows the risk on this corpus: with
the plain prompt, the model told a customer that the *car* loan rate is "10.75% to 19.00%". That is the
personal-loan rate, and the bank has no car-loan product in its documents. Without documents at all (E5),
the model answers from general knowledge, and those answers are wrong for this bank.

**Grounding.** Grounding means the answer must come only from retrieved bank documents. It is enforced
in layers rather than trusted to the prompt alone:
1. a similarity threshold gate, so the model is not called when nothing relevant was retrieved;
2. "answer only from the excerpts" plus `answer_found=false` in the prompt;
3. a JSON schema with mandatory `citations`;
4. a server check that each cited `(document, page)` was actually retrieved, under the rule
   *no source, no answer*;
5. a low-confidence escalation.

## Parameters and why they were chosen

| Parameter | Value (RAG / explainer) | Reason |
|---|---|---|
| `temperature` | 0.0 / 0.3 requested, **model default (1) applied** | gpt-5-nano is a reasoning model and accepts only its default temperature. The client tries the configured value; when Azure rejects it, the client stops sending it and records `"temperature": "model-default"` in `effective_params` and the audit log. It never claims a value that was not applied. Determinism comes from grounding, the JSON schema and `reasoning_effort` instead (E2). |
| `top_p` | 1.0 | not tuned; with a fixed sampling temperature, narrowing top-p did not help in E2 |
| `reasoning_effort` | `minimal` / `low` | E2: `minimal` gave the same accuracy and consistency as `low`/`medium` for look-up questions, with fewer output tokens and lower latency; the explainer uses `low` because it combines several transactions |
| `max_completion_tokens` | 800 / 1,200 | answers are short (avg ~100 tokens). Reasoning tokens count against this cap, so it is set with headroom; a truncated answer fails JSON validation and is escalated rather than shown |
| `response_format` | strict `json_schema` | 100% format compliance in E1/E4; parsed and validated with Pydantic |
| Input limit | 2,000 characters **and** 400 tokens | blocks prompt-stuffing and cost abuse; a real banking question is under 100 tokens |
| Retries / timeout | 3 retries, 30 s timeout | 429 waits for `retry-after`; timeouts and 5xx back off exponentially; a content-filter result is never retried |

## Cost per 1,000 questions

Prices configured in `.env` (USD per 1M tokens, Azure Global Standard list price at the time of writing;
check the Azure pricing page before relying on them): input **0.05**, output **0.40**, embeddings **0.02**.

```
cost per question = prompt_tokens × 0.05/1M + completion_tokens × 0.40/1M + embedding_tokens × 0.02/1M
```

Measured with the production configuration (E4, top-k 4, prompt v3, 14 questions):

| | Tokens per question | Cost per question (USD) |
|---|---|---|
| Prompt | 1,321.7 | 0.0000661 |
| Completion (incl. reasoning) | 100.2 | 0.0000401 |
| Query embedding | ~14 | 0.0000003 |
| **Total** | **~1,436** | **≈ 0.000106** |

**≈ USD 0.11 per 1,000 RAG questions.** A transaction explanation (two model calls plus tool results)
costs about 3–4× as much; see `GET /ai/usage` for live figures by endpoint. Ingesting the whole corpus
(24 chunks, ≈ 3,500 tokens) costs less than USD 0.0001. Questions stopped by the guardrails or the
threshold gate cost nothing, because the chat model is not called.

The main cost levers are the prompt size (the few-shot examples add ~330 prompt tokens, ≈ +20% cost: E1) and top-k
(top-k 8 costs +16% over top-k 4 with no accuracy gain: E4).
