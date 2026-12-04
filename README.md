# Harbourline Bank: retail banking microservices with a grounded AI assistant

A working prototype of a retail bank built as **eight microservices** and a **Generative AI assistant**:
* answers product, fee and policy questions from documents held in **Azure Blob Storage** (RAG with
  **Qdrant**), with citations
* explains a customer's own transactions through **function calling**
* runs every request through PII masking, prompt-injection blocking, scope and action refusals,
  grounding checks, an audit log, rate limits and human escalation

The models are **Azure OpenAI** deployments (`gpt-5-nano`, `text-embedding-3-small`) in an **Azure AI
Foundry** resource. Everything else runs locally with **one `docker compose` command**.

> Harbourline Bank is fictional. All policy figures in `sample-docs/` are invented for this project.

| Document | Contents |
|---|---|
| [docs/architecture.md](docs/architecture.md) | service diagram, data ownership, event flow, AI flow, deployment |
| [docs/01-use-cases.md](docs/01-use-cases.md) | AI use cases, value / data / risk, what AI must not do |
| [docs/02-llm-fundamentals.md](docs/02-llm-fundamentals.md) | tokens, context window, parameters, cost per 1,000 questions, hallucination |
| [docs/03-prompts-and-api.md](docs/03-prompts-and-api.md) | Azure OpenAI integration, versioned prompts, JSON output, tool calling, error handling |
| [docs/04-rag.md](docs/04-rag.md) | Blob → chunk → embed → Qdrant pipeline, retrieval, citations, evidence |
| [docs/05-experiments.md](docs/05-experiments.md) | experiments E1–E6, evaluation set, final configuration |
| [docs/06-governance.md](docs/06-governance.md) | Responsible AI note, guardrails, audit, deployment |
| [docs/demo-script.md](docs/demo-script.md) | the 10-step live demonstration with exact commands |
| [docs/presentation/](docs/presentation/project/deck.json) | source of the 16-slide final presentation (problem, architecture, AI design, experiments, guardrails, demo) |
| [postman/](postman/bank-capstone.postman_collection.json) | 46-request collection covering every core and AI endpoint |

## Architecture at a glance

```
Client (web UI at http://localhost:8000 · Postman · scripts)
   │
api-gateway ── validates JWT with auth-service · per-user rate limit · X-Correlation-ID
   │
   ├── auth-service ─────────── auth-db (PostgreSQL)        ─┐
   ├── customer-service ─────── customer-db                  │ publish user.login
   ├── account-service ──────── account-db (balances)        │
   ├── transaction-service ──── transaction-db (ledger+outbox) ── transfer.completed ─► RabbitMQ ─► notification-service ── notification-db
   ├── document-service ─────── Azure Blob Storage  (container bank-policies)
   └── ai-assistant-service ─── Qdrant (vectors) · ai-db (audit log) · Azure OpenAI (gpt-5-nano, text-embedding-3-small)
```

16 containers: 8 services, 6 PostgreSQL databases (one per owning service, none shared), Qdrant and
RabbitMQ. Python 3.12 + FastAPI throughout.

## 1. Prerequisites

* Docker Desktop (or Docker Engine) with Compose v2.24+ and about 4 GB of free memory
* Python 3.10+ on the host for the seed, smoke-test and evaluation scripts (standard library only)
* An Azure subscription with permission to create an Azure AI Foundry (AI Services) resource and a storage account
* Azure CLI (`az`) for the setup commands below (the Azure portal works too)

## 2. Create the Azure resources

```bash
RG=<resource-group>; LOC=eastus
FOUNDRY=<unique-foundry-name>; STORAGE=<uniquestoragename>

# Azure AI Foundry resource (kind AIServices) + project
az cognitiveservices account create -n $FOUNDRY -g $RG -l $LOC --kind AIServices --sku S0 --custom-domain $FOUNDRY --yes
az rest --method put --url "https://management.azure.com$(az cognitiveservices account show -n $FOUNDRY -g $RG --query id -o tsv)/projects/bank-assistant?api-version=2025-06-01" \
        --body "{\"location\":\"$LOC\",\"identity\":{\"type\":\"SystemAssigned\"},\"properties\":{}}"

# Model deployments: chat + embeddings
az cognitiveservices account deployment create -g $RG -n $FOUNDRY --deployment-name gpt-5-nano \
   --model-name gpt-5-nano --model-version 2025-08-07 --model-format OpenAI --sku-name GlobalStandard --sku-capacity 50
az cognitiveservices account deployment create -g $RG -n $FOUNDRY --deployment-name text-embedding-3-small \
   --model-name text-embedding-3-small --model-version 1 --model-format OpenAI --sku-name Standard --sku-capacity 50

# Blob Storage (document-service creates the bank-policies container on first use, or create it now)
az storage account create -n $STORAGE -g $RG -l $LOC --sku Standard_LRS --kind StorageV2 --min-tls-version TLS1_2 --allow-blob-public-access false
az storage container create -n bank-policies --connection-string "$(az storage account show-connection-string -n $STORAGE -g $RG -o tsv)"

# Values for .env (keep them out of Git)
az cognitiveservices account keys list -n $FOUNDRY -g $RG --query key1 -o tsv          # AZURE_OPENAI_API_KEY
az storage account show-connection-string -n $STORAGE -g $RG -o tsv                    # AZURE_STORAGE_CONNECTION_STRING
```

Portal alternative: in **Azure AI Foundry** (ai.azure.com) create a project, then under *Models +
endpoints* deploy `gpt-5-nano` and `text-embedding-3-small`. In a **Storage account**, create the
container `bank-policies`.

**Foundry Agent Service backend for the transaction agent.** Agent Service accepts only Entra ID tokens
and needs the data-plane role **Foundry User** (formerly *Azure AI User*, role ID
`53ca6127-db72-4b80-b1b0-d745d6d5456d`). Assigning a role needs **Owner** or **User Access Administrator**
on the resource; *Contributor* is not enough.

```bash
az ad sp create-for-rbac --name bank-assistant-agent        # note appId, password, tenant -> .env
az role assignment create --assignee <appId> --role 53ca6127-db72-4b80-b1b0-d745d6d5456d    --scope $(az cognitiveservices account show -n $FOUNDRY -g $RG --query id -o tsv)
```

Set `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET` in `.env` and run
`docker compose up -d ai-assistant-service`. With `AGENT_BACKEND=auto`, the service uses Agent Service
when the call succeeds and otherwise runs the same agent (same instructions, same two tools, same
deployment) through chat-completions tool calling. The response field `agent_backend` (`foundry-agent`
or `chat-tools`) and the audit log show which one answered.

> **Current state of this deployment:** the service principal `bank-assistant-agent` exists and its
> credentials are in the local `.env`. The role assignment is still pending, because the account used to
> build the project has only Contributor. Azure currently answers `PermissionDenied: lacks the required
> data action`, so `agent_backend` is `chat-tools`. Once an Owner runs the `az role assignment create` line
> above (assignee `791463b7-96b0-4def-9962-772ee65e8c31`), Agent Service is used with no code change.

## 3. Configure

```powershell
Copy-Item .env.example .env      # Linux/macOS: cp .env.example .env
```

Fill in `AZURE_OPENAI_ENDPOINT` (`https://<foundry>.openai.azure.com/`), `AZURE_OPENAI_API_KEY`,
`AZURE_STORAGE_CONNECTION_STRING`, `AZURE_FOUNDRY_PROJECT_ENDPOINT`, and long random values for
`JWT_SECRET`, `INTERNAL_SERVICE_TOKEN`, `POSTGRES_PASSWORD`, `RABBITMQ_PASSWORD` and
`BOOTSTRAP_ADMIN_PASSWORD`. For example, generate them with
`python -c "import secrets; print(secrets.token_urlsafe(32))"`. `.env` is git-ignored. Compose stops with
a clear message if a required value is missing.

## 4. Start (one command)

```bash
docker compose up --build -d
docker compose ps                       # wait until all 16 containers are "healthy" (about 1-2 minutes)
curl http://localhost:8000/health       # aggregated health of all 8 services
```

| URL | What |
|---|---|
| http://localhost:8000 | demo web UI (sign in, accounts, transfers, AI chat, admin upload/ingest/audit) |
| http://localhost:8000/health | aggregated health |
| http://localhost:6333/dashboard | Qdrant dashboard (collection `bank_policies`) |
| http://localhost:15672 | RabbitMQ console (user `bank`, password `RABBITMQ_PASSWORD`) |

## 5. Load the bank documents into Blob Storage and the vector database

```bash
python scripts/seed_documents.py        # uploads sample-docs/*.pdf|docx|txt via document-service, then POST /ai/ingest
```

`sample-docs/demo-new-policy/fixed-deposit-policy.pdf` is deliberately left out so it can be uploaded
live in the demo (`--with-demo` seeds it too).

## 6. Smoke test

```bash
python scripts/smoke_test.py                       # 32 checks: B1-B7, Blob upload, ingestion, RAG, tool call, guardrails, audit
python scripts/smoke_test.py --skip-ai             # core banking only
python scripts/smoke_test.py --evidence docs/evidence/smoke-run.json
```

On Windows, `scripts\smoke_test.ps1` wraps the same script.

## 7. Tests, evaluation and experiments

```bash
pip install -r tests/requirements.txt && python -m pytest          # offline unit + contract tests
python eval/run_api_eval.py                                         # RAG test set + guardrail suite via the API -> docs/evidence/
docker compose exec ai-assistant-service python eval/run_experiments.py         # E1-E6 -> eval/results/
python scripts/build_postman.py                                     # regenerate the Postman collection
```

## 8. Using the API

All requests go through the gateway on port 8000 and need `Authorization: Bearer <token>`, except
register, login and health. Errors are structured JSON:
`{"error": {"status", "code", "message"}, "correlation_id", "service"}`.

| Service | Endpoints |
|---|---|
| auth | `POST /auth/register`, `POST /auth/login`, `GET /auth/me` |
| customer | `POST /customers`, `GET/PUT /customers/me`, `GET /customers` (ADMIN), `PATCH /customers/{id}/kyc` (ADMIN) |
| account | `POST /accounts`, `GET /accounts`, `GET /accounts/{id}` |
| transaction | `POST /transactions/deposit`, `/withdraw`, `/transfer` (`requestId`), `GET /transactions/{requestId}`, `GET /accounts/{id}/statement?from=&to=` |
| notification | `GET /notifications` |
| document (ADMIN) | `POST /documents` (multipart `file`), `GET /documents`, `GET /documents/{name}[?download=true]`, `DELETE /documents/{name}` |
| ai-assistant | `POST /ai/chat`, `POST /ai/explain-transactions`, `POST /ai/ingest` (ADMIN), `GET /ai/index/stats` (ADMIN), `GET /ai/audit` (ADMIN), `GET /ai/usage` (ADMIN), `GET /ai/escalations` (ADMIN), `GET /ai/config` |
| all | `GET /health` |

The ADMIN account is created at start-up from `BOOTSTRAP_ADMIN_EMAIL` / `BOOTSTRAP_ADMIN_PASSWORD`.
Self-registration always creates a CUSTOMER.

## 9. Evidence for the submission

**Start with [`output/`](output/README.md):** the submission checklist with every item ticked and linked
to its evidence, fresh verification reports (`output/checks/`), all screenshots (web UI, demo run,
Azure, Docker, Swagger, RabbitMQ, Qdrant, test runs) and the final presentation as PPTX and PDF.

All evidence is in [`docs/evidence/`](docs/evidence/): smoke run, RAG test results, guardrail results,
audit sample, usage and cost, ingestion log, vector DB stats, a blob listing taken straight from Azure,
Qdrant dashboard screenshots (`screenshots/`), and 14 screenshots of the 10-step demo run through
the web UI (`screenshots/demo/`). Regenerate it with `python scripts/smoke_test.py
--evidence docs/evidence/smoke-run.json`, `python eval/run_api_eval.py` and
`python scripts/collect_evidence.py`.

One item needs a signed-in browser and so cannot be scripted: a screenshot of **Azure portal → Storage
account → Containers → `bank-policies`** (choose authentication method *Access key*). Save it as
`docs/evidence/screenshots/azure-blob-container.png`.

## Troubleshooting

* `required variable ... is missing a value`: fill in `.env` (see step 3).
* AI endpoints return `503 LLM_NOT_CONFIGURED`: `AZURE_OPENAI_*` values are missing in `.env`.
* `AI_RATE_LIMITED`: the assistant allows 10 requests per user per minute (`AI_RATE_LIMIT_PER_MINUTE`).
* Follow one request across services: `docker compose logs | grep <X-Correlation-ID>`.
* Start from scratch: `docker compose down -v` removes all local data (Blob documents stay in Azure).

## Repository layout

```
docker-compose.yml  .env.example  README.md
services/<8 services>/   main.py · common.py · Dockerfile · requirements.txt
prompts/                 versioned prompt templates (rag_answer.v1-v3, transaction_explainer.v1)
sample-docs/             the bank's policy documents (+ demo-new-policy/)
eval/                    evaluation.csv · run_experiments.py · run_api_eval.py · results/
docs/                    01-06, architecture, demo script, evidence/
postman/                 Postman collection
scripts/                 smoke_test.py · seed_documents.py · generate_sample_docs.py · build_postman.py · sync_common.py
tests/                   offline unit and contract tests
```
