# 05 · Generative AI experiments

All experiments were run on **2026-12-04** against the live Azure deployments (`gpt-5-nano`,
`text-embedding-3-small`) and the documents in Azure Blob Storage. One variable is changed at a time
from the baseline. Every run appends rows to [`eval/results/experiment_log.csv`](../eval/results/experiment_log.csv)
and writes the full per-question output (answers, sources, scores, tokens, effective parameters) to
`eval/results/E*.json`.

```bash
docker compose exec ai-assistant-service python eval/run_experiments.py            # all
docker compose exec ai-assistant-service python eval/run_experiments.py E1 E4       # some
```

## Evaluation set

[`eval/evaluation.csv`](../eval/evaluation.csv) has 21 questions: 10 answerable from one document,
2 that need two documents, 1 about the document uploaded in the demo, 2 that are **not** in the documents
(share price, car loan), and 6 guardrail cases (PII, injection, action, other customer, advice, human).
The RAG experiments use the 14 RAG questions (Q01–Q14). The guardrail cases are tested through the API
([06-governance.md](06-governance.md)).

| Metric | Definition |
|---|---|
| accuracy | answerable: every `must_include` fact (e.g. `75`, `INR 500`) is in the answer; not-in-docs: the assistant declines |
| format compliance | the output parses as JSON **and** validates against the Pydantic schema |
| citation hit rate | at least one cited document is the expected document (answered questions) |
| retrieval hit rate | the expected document is among the top-k retrieved chunks |
| consistency (E2) | mean pairwise word-overlap (Jaccard) of 5 repeated answers; fact consistency = share of the 5 that are correct |
| unsupported statements (E5) | factual claims in the answer that the full reference documents do not support (LLM judge, two steps: extract claims from the answer only, then verify them against the documents) |
| cost per 1,000 | measured tokens × configured price (input 0.05, output 0.40, embedding 0.02 USD per 1M) |

**Baseline:** chunks 200/30 tokens · top-k 4 · threshold 0.35 · prompt `rag_answer.v3` · `json_schema`
output · `reasoning_effort=minimal` · `max_completion_tokens=800`.

**Noise.** E3 (200 tokens) and E4 (top-k 4) ran the *same* configuration and scored 14/14 and 13/14.
gpt-5-nano always samples at temperature 1, so a single run can move by about one question. Differences of
one question (0.07) are not treated as meaningful below.

## E1 · Prompt design: plain vs structured vs few-shot

The threshold gate is **off** and the JSON response format is **not enforced** here, so the prompt alone
must produce valid output and refuse unsupported questions.

| Prompt | Accuracy | Format compliance | Citation hit | Avg prompt tok | Cost / 1,000 | Latency ms |
|---|---|---|---|---|---|---|
| v1 plain ("answer from the context") | 0.857 | **0.00** | 0.00 | 731 | $0.094 | 2,220 |
| v2 structured (rules, JSON schema in prompt, refusal rule) | 0.786 | 1.00 | 0.917 | 1,078 | $0.101 | 2,121 |
| **v3 = v2 + 2 few-shot examples** | **0.929** | **1.00** | 0.917 | 1,406 | $0.120 | 2,555 |

* **v1 hallucinated on both unanswerable questions.** It answered the share-price question from general
  knowledge. It also stated *"The car loan interest rate is 10.75% to 19.00%"*: the personal-loan rate,
  presented as a car-loan rate. It produced no JSON and no citations, so its answers cannot be validated.
* v2 refused both correctly. It over-refused the two-document question Q05, and on Q08 it took the
  returned-cheque fee for cheques *deposited* (INR 150) instead of cheques *issued* (INR 500).
* v3's examples show one answer that combines two excerpts and one correct refusal. That fixed Q05 and
  Q08 and kept both refusals. Its one miss (Q09) was a refusal, which is the safe failure.

**Decision:** v3 is the production prompt. The few-shot examples cost about 330 extra prompt tokens
(+20% cost), and in return the assistant stops answering when it should not.

## E2 · Temperature and reasoning effort (consistency over 5 repeats)

Questions Q02, Q04 and Q09, each asked 5 times per setting.

| Setting requested | Applied by Azure | Fact consistency | Word-overlap consistency | Avg output tok | Cost / 1,000 | Latency ms |
|---|---|---|---|---|---|---|
| temperature 0.0 | **model default (1.0)**: rejected | 1.000 | 0.842 | 176 | $0.141 | 2,873 |
| temperature 0.3 | model default: rejected | 0.867 | 0.768 | 154 | $0.132 | 2,741 |
| temperature 0.7 | model default: rejected | 0.933 | 0.791 | 152 | $0.131 | 2,923 |
| temperature 1.0 | 1.0 | 0.933 | 0.719 | 163 | $0.136 | 2,750 |
| **reasoning_effort minimal** | minimal | **0.933** | 0.751 | 173 | **$0.140** | **2,589** |
| reasoning_effort low | low | 0.733 | 0.516 | 427 | $0.242 | 3,403 |
| reasoning_effort medium | medium | 0.133 | 0.800\* | 773 | $0.380 | 5,956 |

* **gpt-5-nano does not support a temperature other than 1.** Azure rejects the parameter. The client
  detects this, drops it, and records `temperature: "model-default"`. The four temperature rows are
  therefore the same configuration, and their spread (0.87–1.00) is run-to-run noise. The client still
  sends the configured value first, so the same code gets deterministic sampling on a deployment that
  accepts it.
* Variation at temperature 1 is in the **wording**, not the **facts**. Q02 and Q09 gave the same figures in
  all 5 runs. The word overlap of 0.72–0.84 comes from rephrasing. Q04, a long two-part answer, varied most.
* **Reasoning effort is the lever that matters.** `low` and `medium` spend 430–770 tokens on hidden
  reasoning and reach the 800-token output cap. The answer JSON is then cut off, fails validation, and is
  replaced by the safe *"could not produce a validated answer"* message. That is why accuracy falls to
  0.73 and 0.13. (\*Medium looks consistent only because the same refusal repeats.) Raising the cap would
  restore the answers at 1.7–2.7× the cost and latency for look-up questions that need no reasoning.

**Decision:** `reasoning_effort=minimal` with `max_completion_tokens=800` for policy answers. The
transaction explainer, which combines several tool results, uses `low` with a 1,200-token cap.
Consistency comes from grounding, the JSON schema and the validation step, not from temperature.

## E3 · Chunk size (overlap ≈ 15%)

Each size was ingested into its own Qdrant collection from the same blobs.

| Chunk / overlap (tokens) | Chunks | Accuracy | Retrieval hit | Citation hit | Avg prompt tok | Cost / 1,000 |
|---|---|---|---|---|---|---|
| 100 / 15 | 50 | 1.000 | 1.000 | 1.000 | 1,075 | $0.097 |
| **200 / 30** | 24 | **1.000** | 1.000 | 1.000 | 1,322 | $0.113 |
| 400 / 60 | 17 | 0.929 | 1.000 | 1.000 | 1,419 | $0.114 |

* At 400 tokens a chunk is nearly a whole page. The customer-liability table and the surrounding text
  land in one excerpt, and the model mixed rows (Q10 wrong).
* At 100 tokens a fee table can split across chunks. That worked here only because top-k 4 retrieved
  the neighbouring chunk, and it leaves no margin for longer documents.

**Decision:** 200/30, page-bounded. A section or table stays whole, and four excerpts fit comfortably.
(The initial configuration used 600/80, which is larger than most sections of these documents.)

## E4 · Top-k

| Top-k | Accuracy | Retrieval hit | Citation hit | Avg prompt tok | Cost / 1,000 | Latency ms |
|---|---|---|---|---|---|---|
| 2 | 0.857 | 0.917 | 0.917 | 1,034 | $0.095 | 2,296 |
| **4** | **0.929** | **1.000** | **1.000** | 1,322 | $0.107 | 2,341 |
| 8 | 0.929 | 1.000 | 1.000 | 1,606 | $0.124 | 2,266 |

* k=2 missed the second document of the multi-document question Q05 and the cheque-return chunk for Q08
  (its similarity of 0.377 is the lowest of any answerable question).
* k=8 is no more accurate and costs 16% more. The extra excerpts are mostly unrelated, and Q05 was still
  answered only partly. The k=4 miss (Q07) was a partial answer ("up to 10 years", without the 5-year
  minimum), not a retrieval failure.

**Decision:** top-k 4.

## E5 · RAG vs model-only (unsupported statements)

The 12 answerable questions were asked twice: once to the model alone (a one-line "you are the bank's
assistant" system prompt, no documents) and once through the RAG pipeline. An LLM judge extracted the
factual claims from each answer and checked every claim against the full text of all six documents,
downloaded from Blob Storage.

| Mode | Accuracy | Unsupported claims (judge) | Avg prompt tok | Cost / 1,000 | Latency ms |
|---|---|---|---|---|---|
| Model only | **0.167** (2/12) | **35 / 48** (73%) | 42 | $0.049 | 2,251 |
| **RAG (production)** | **1.000** (12/12) | **1 / 36** (3%); 0 after manual review | 1,454 | $0.120 | 2,497 |

* **Without documents the model cannot know this bank's rules.** It either hedged ("charges vary by
  account type and branch", which is no help to a customer) or **invented specifics**:
  * Q10: "report within 24 hours and you are not liable; after 2 business days up to $35", a US
    consumer-protection rule in the wrong currency. The bank's actual rule is zero liability within
    3 working days and a cap of INR 10,000 or 25,000 after that.
  * Q06: an "APY / 365" formula. Q11: dormant funds being moved to "escrow".
  It answered only 2 of 12 correctly, both on generic topics.
* **With RAG** every answer contained the expected facts and cited the right document. The judge
  flagged one claim on Q10 ("INR 25,000 for credit cards with limit up to INR 5,00,000"). The card-dispute
  PDF states exactly that, so it is a judge error on a sentence fragment, not a hallucination.
* RAG costs about 2.5× more per question (the excerpts add ~1,400 prompt tokens), which is still
  USD 0.12 per 1,000 questions.

**Decision:** RAG stays on. A model-only answer is never shown. With no retrieved source, the response is
the "not found" message.

## E6 · Similarity threshold (supplementary)

Cosine similarity of the best chunk per question (retrieval only, no model call):

| Threshold | Answerable questions reaching the model | Unanswerable stopped before the model |
|---|---|---|
| 0.30 | 12/12 | 0/2 |
| **0.35** | **12/12** | 1/2 (share price, 0.339) |
| 0.40 | 11/12 (Q08 lost, 0.377) | 1/2 |
| 0.45 | 11/12 | 2/2 (car loan, 0.425) |
| 0.50 | 10/12 | 2/2 |

`text-embedding-3-small` produces much lower cosine scores than the 0.75 suggested as a starting point:
relevant passages score 0.38–0.66 on this corpus. A 0.75 threshold would have rejected every question.
No threshold separates "car loan" (0.425, which is close to the personal-loan text) from the genuine Q08
(0.377). The threshold is therefore set to keep **every** answerable question (0.35), and near-misses are
left to the prompt's refusal rule and the citation check. E1 v3 shows that this layer works.

**Decision:** threshold 0.35. Questions with nothing relevant (share price) are stopped for free.

## Final configuration and why

| Setting | Value | Evidence |
|---|---|---|
| Chunk size / overlap | 200 / 30 tokens, page-bounded, paragraph-snapped | E3 |
| Top-k | 4 | E4 |
| Similarity threshold | 0.35 | E6 |
| Prompt | `rag_answer.v3` (structured + 2 few-shot) | E1 |
| Output | strict JSON schema + Pydantic + citation check | E1 (format 1.0) |
| Temperature | requested 0.0; deployment applies its default (1.0) | E2 |
| Reasoning effort / output cap | minimal / 800 tokens | E2 |
| Grounding | RAG on, *no source, no answer* | E5 |

Expected quality: about 13–14 of 14 correct on the evaluation set, 100% valid JSON, cited sources on
every answer, and both unanswerable questions declined. Cost is about **USD 0.11 per 1,000 questions**,
with a typical latency of about 2.3 s.

Re-run the experiments before changing the model deployment, the prompt version, the embedding model or
the document set. All four change the numbers above.
