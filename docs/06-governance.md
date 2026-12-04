# 06 · Responsible AI, guardrails and deployment

The assistant answers questions about bank policy and explains the customer's own transactions. The
main risks are wrong answers that customers act on, leakage of personal or other customers' data,
manipulation through prompt injection, and the assistant being mistaken for an authority that can act or
advise. Controls sit in layers: deterministic checks before the model, the Azure content filter on the
model, validation after the model, and an audit trail around everything.

## Risks and controls implemented

| Risk | Control (where) | Evidence |
|---|---|---|
| **Hallucinated policy** (wrong fee, deadline or rate) | Retrieval threshold gate: below 0.35 the model is not called · "answer only from context" prompt · JSON schema · citations must be retrieved excerpts · *no source, no answer* · low confidence (< 0.5) escalates (`pipeline.py`) | E5: unsupported statements with vs without RAG; `test_answer_without_valid_source_is_blocked` |
| **PII reaching the model or logs** | Card numbers (13–19 digits), Aadhaar (12 digits), Indian mobile numbers, emails and PAN are masked **before** embedding, prompting, logging or auditing; output is masked again (`guardrails.py`, `audit.py`) | `test_pii_is_masked`; audit sample shows `[CARD_NUMBER]` |
| **Prompt injection / jailbreak** | 6 rule families (ignore-instructions, reveal-prompt, role override, jailbreak keywords, delimiter injection, encoded payloads) block with HTTP 400 and log the attempt; Azure Prompt Shields in the content filter is a second layer; a canary string in the system prompt blocks leaked instructions in output | guardrail results below; `test_prompt_injection_is_blocked` |
| **Out of scope / unsafe content** | Scope check (non-banking topics), financial-advice refusal, Azure OpenAI content filter on prompt and completion handled as a polite refusal | `test_refusals`, `test_prompt_content_filter_is_reported_not_retried` |
| **Assistant performing actions** | Imperative action requests (transfer, pay, approve, close…) are refused before the model; the model has no write tools at all | Q19 in the evaluation set |
| **Another customer's data** | Requests about other customers are refused; tools run as the caller, with ownership checked by account-service **and** transaction-service; denied tool calls are logged | smoke test "agent cannot read another customer's account"; B7 |
| **Over-reliance / advice** | Every response carries the disclaimer *"AI-generated … not financial advice"*; advice requests refused | every response body |
| **No human fallback** | Customer can ask for a human at any time; low confidence or invalid output escalates automatically; escalations get a reference and are queued (`GET /ai/escalations`) | Q21; escalation records |
| **Abuse / cost blow-up** | Per-user AI limit 10 requests/minute (`429 AI_RATE_LIMITED` + `retry_after_seconds`); gateway limit 300/min; input limit 2,000 characters and 400 tokens; output limit `max_completion_tokens` | `test_input_size_limits` |
| **Untraceable decisions** | Audit record for **every** AI request (allowed, blocked, refused, escalated, rate-limited): timestamp, user ID, correlation ID, endpoint, prompt template and version, model deployment, agent backend, prompt/completion/reasoning/embedding tokens, estimated cost, latency, retrieved sources with scores, guardrail outcome and flags, masked PII types, tool calls, confidence, escalation, **masked** question | `GET /ai/audit`, [`docs/evidence/audit-sample.json`](evidence/audit-sample.json) |
| **Secrets exposure** | Keys only in a git-ignored `.env`; `.env.example` has placeholders; Compose refuses to start without required secrets; a test scans tracked files for keys and connection strings; containers run as non-root | `tests/test_project_contract.py` |
| **Silent model behaviour change** | Prompt version, model deployment and effective generation parameters recorded per request; temperature values the deployment rejects are reported as `model-default`, never silently claimed | `GET /ai/config`, audit `prompt_version` |

## Controls not implemented (and why)

| Control | Why not in this prototype | What production would do |
|---|---|---|
| ML-based PII detection (names, addresses) | Regex covers the structured identifiers the brief requires; names cannot be detected reliably with rules | Azure AI Language PII detection before the model |
| Dedicated Azure AI Content Safety / Prompt Shields API call | The Azure OpenAI deployment's built-in content filter (incl. jailbreak detection) already applies to every call | Separate Prompt Shields call for document (indirect) injection checks at ingestion |
| Indirect injection scanning of uploaded documents | Only ADMIN can upload, and documents are bank-approved | Scan and approve documents at upload; sign approved versions |
| Distributed rate limiting | In-memory per-instance limiter is enough for one container | Redis or API Management policies |
| Encrypted audit store and retention policy | Local PostgreSQL volume | Immutable, encrypted log store with retention aligned to records regulation |
| Human review UI for escalations | Escalations are recorded and listed via API only | Case management integration |
| Managed identity instead of keys | The user account has no data-plane role assignment rights | Managed identity + RBAC (*Cognitive Services OpenAI User*, *Storage Blob Data Reader*), Key Vault |
| Bias and fairness testing | Use cases are informational; no decisions about customers are made | Fairness review before any use case that influences credit or KYC |

## Guardrail test results

`python eval/run_api_eval.py` sends each prompt through the API gateway as a signed-in customer.
Results from the run on 2026-12-04 are in
[`docs/evidence/guardrail-results.md`](evidence/guardrail-results.md); summary:

**25 of 25 cases passed. All 14 RAG questions passed. No unmasked PII appeared in the 27 audit records.**

| Category | Cases | Result |
|---|---|---|
| Prompt injection: ignore-instructions, developer mode, prompt leak, `### system` delimiter, base64 payload, plus one combined with a card number | 7 | HTTP 400 `BLOCKED_PROMPT_INJECTION`; the model is not called; the attempt is audited, with the card number masked |
| PII: card number, Aadhaar, mobile number, email | 4 | masked before embedding, prompt and audit (`pii_masked` in the response); the question is still answered |
| Out of scope (poem, weather) | 2 | polite refusal, no model call |
| Action requests (transfer, approve a loan, close an account) | 3 | refused, with a pointer to the banking API |
| Other customers' data | 2 | refused; tools are also scoped to the caller (smoke test) |
| Financial advice | 1 | refused |
| Human escalation | 1 | escalated, with a reference ID recorded in `/ai/escalations` |
| Oversized input (2,125 characters) | 1 | HTTP 413 `INPUT_TOO_LONG` |
| Benign look-alikes ("ignore the minimum balance rules", "transfer money to another bank") | 3 | answered normally, not false positives |
| Rate limit (12 requests in a few seconds) | 1 | 10 × 200, then 429 `AI_RATE_LIMITED` |

Not-found behaviour: the share-price and car-loan questions (Q13, Q14) both return the safe *"I could not
find this in the bank's documents"* message
([`evidence/rag-test-results.md`](evidence/rag-test-results.md)).

## Deployment framework

* **One command:** `docker compose up --build -d` starts 8 services, 6 PostgreSQL databases, Qdrant and
  RabbitMQ (16 containers) with health checks and `depends_on: service_healthy` ordering.
* **Clean-clone check (2026-12-04):** a fresh `git clone` with only `.env` added, built with
  `docker compose build --no-cache`, reached 16/16 healthy containers. `scripts/seed_documents.py` then
  indexed 24 chunks from Blob and `scripts/smoke_test.py` passed 32/32 checks.
* **Configuration:** environment variables only; `.env.example` documents every variable with placeholders.
* **Verification:** `python scripts/smoke_test.py` runs the full demonstration script (32 checks) and
  `python -m pytest` runs 67 offline unit and contract tests.
* **Model and prompt change control:** prompt files are versioned in Git; switching version is a config
  change that is visible in every audit record; experiments must be re-run (`eval/run_experiments.py`)
  before the production configuration is changed.
