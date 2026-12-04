# Submission output: Harbourline Bank capstone

Everything needed to check the submission, in one folder. Each checklist item links to its evidence.
The reports in `checks/` were produced on 2026-12-04 by `scripts/verify_submission.py` and the clean-clone
run, against the live system and the live Azure resources.

## Submission checklist

| # | Item | Status | Evidence in this folder |
|---|------|--------|-------------------------|
| 1 | Repository link with commit history | ✅ | Repository: https://github.com/ishaan22-ops/milestone_2_bank_project · history: [checks/06-commit-history.txt](checks/06-commit-history.txt) |
| 2 | README tested on a clean clone | ✅ | [checks/07-clean-clone.txt](checks/07-clean-clone.txt): fresh `git clone`, only `.env` added, `docker compose build --no-cache`, 16/16 healthy, seed, smoke test |
| 3 | `docker compose up` starts every service | ✅ | [screenshots/platforms/03-docker-compose-ps.png](screenshots/platforms/03-docker-compose-ps.png) (16 containers healthy), [04-gateway-health.png](screenshots/platforms/04-gateway-health.png), [demo/01-all-services-healthy.png](screenshots/demo/01-all-services-healthy.png) |
| 4 | All core banking acceptance checks pass (B1 to B7) | ✅ | [screenshots/platforms/19-smoke-test-32-of-32.png](screenshots/platforms/19-smoke-test-32-of-32.png), [evidence/smoke-run.json](evidence/smoke-run.json), demo screenshots 02–05 |
| 5 | Five or more documents in Azure Blob Storage | ✅ (6) | [checks/02-blob-documents.txt](checks/02-blob-documents.txt), [screenshots/platforms/01-azure-blob-storage.png](screenshots/platforms/01-azure-blob-storage.png), [evidence/blob-container.md](evidence/blob-container.md) |
| 6 | Vector database populated; re-ingestion does not duplicate chunks | ✅ (24 → 24) | [checks/03-vector-db-reingest.txt](checks/03-vector-db-reingest.txt), [screenshots/platforms/16-qdrant-collections.png](screenshots/platforms/16-qdrant-collections.png), [17-qdrant-bank-policies-points.png](screenshots/platforms/17-qdrant-bank-policies-points.png), [evidence/vector-db-stats.json](evidence/vector-db-stats.json), [evidence/ingestion-log.txt](evidence/ingestion-log.txt) |
| 7 | Cited answers and "not found" behaviour demonstrated | ✅ (14/14) | [screenshots/demo/09-cited-answer-new-document.png](screenshots/demo/09-cited-answer-new-document.png), [demo/10-not-found.png](screenshots/demo/10-not-found.png), [ui/4-assistant.png](screenshots/ui/4-assistant.png), [evidence/rag-test-results.md](evidence/rag-test-results.md) |
| 8 | Token usage logged for every AI call | ✅ | [checks/04-token-usage-logged.txt](checks/04-token-usage-logged.txt) (0 model calls without token counts), [screenshots/platforms/24-token-usage.png](screenshots/platforms/24-token-usage.png), [evidence/usage-summary.json](evidence/usage-summary.json) |
| 9 | PII masking and injection blocking demonstrated | ✅ (25/25) | [screenshots/demo/12-pii-injection-blocked.png](screenshots/demo/12-pii-injection-blocked.png), [evidence/guardrail-results.md](evidence/guardrail-results.md), [screenshots/platforms/23-guardrail-results.png](screenshots/platforms/23-guardrail-results.png) |
| 10 | Audit log sample included, with no unmasked PII | ✅ | [evidence/audit-sample.json](evidence/audit-sample.json), [checks/05-audit-no-unmasked-pii.txt](checks/05-audit-no-unmasked-pii.txt) (102 live records, 0 unmasked), [demo/13-audit-log-masked.png](screenshots/demo/13-audit-log-masked.png), [platforms/25-audit-record.png](screenshots/platforms/25-audit-record.png) |
| 11 | Experiment log with E1 to E5 and a final configuration | ✅ (E1–E6) | [evidence/experiment_log.csv](evidence/experiment_log.csv), `evidence/E1…E6_*.json`, final configuration in [docs/05-experiments.md](docs/05-experiments.md#final-configuration-and-why), [platforms/21-experiment-log.png](screenshots/platforms/21-experiment-log.png) |
| 12 | No secrets in the repository (checked) | ✅ | [checks/01-no-secrets.txt](checks/01-no-secrets.txt): every tracked file and the full git history scanned, `.env` git-ignored and never committed |
| 13 | Architecture document, governance note and Postman collection | ✅ | [docs/architecture.md](docs/architecture.md), [docs/06-governance.md](docs/06-governance.md), [postman/bank-capstone.postman_collection.json](postman/bank-capstone.postman_collection.json) ([screenshot](screenshots/platforms/26-postman-collection.png)) |

## Folder contents

| Folder | What is in it |
|--------|---------------|
| `checks/` | Fresh verification reports, one per automated checklist item |
| `screenshots/ui/` | The web UI: sign-in, registration, customer dashboard, assistant, admin view, error state, mobile |
| `screenshots/demo/` | The 10-step demo run through the web UI, one screenshot per step |
| `screenshots/platforms/` | Azure Blob Storage and AI Foundry, Docker Compose, gateway health, Swagger for all 7 services, RabbitMQ, Qdrant, pytest, smoke test, ingestion log, experiment log, RAG and guardrail reports, token usage, audit record, Postman |
| `screenshots/qdrant/` | Qdrant dashboard, earlier capture |
| `evidence/` | Raw evidence files: smoke run, RAG and guardrail results, audit sample, usage, ingestion log, vector stats, experiment log and per-experiment results |
| `docs/` | Architecture, documents 01–06 and the demo script |
| `postman/` | Postman collection |
| `presentation/` | Final deck as PowerPoint and PDF (32 slides with speaker notes) |

The Azure screenshots are Azure CLI reads of the live resources (`az storage blob list`,
`az cognitiveservices account deployment list`), not portal captures.

## Re-running the checks

```bash
docker compose up --build -d
python scripts/smoke_test.py          # B1–B7 and the AI flows, 32 checks
python scripts/verify_submission.py   # rewrites output/checks/01–06
python -m pytest                      # 67 unit and contract tests
```
