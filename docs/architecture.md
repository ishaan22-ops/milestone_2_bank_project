# Architecture: Harbourline Bank retail platform with an AI assistant

Harbourline Bank is a fictional mid-sized retail bank. This prototype replaces its monolith with eight
microservices and adds a customer-facing AI assistant built on Azure OpenAI (models deployed in an Azure
AI Foundry resource), Azure Blob Storage and a local Qdrant vector database. Everything except the Azure
services runs locally with Docker Compose and starts with one command.

## 1. Service diagram

```mermaid
flowchart TB
    client["Client<br/>web UI at / · Postman · scripts"]
    gw["api-gateway<br/>routing · JWT check · rate limit · correlation ID"]
    client -->|HTTPS/REST| gw

    subgraph core["Core banking"]
        auth["auth-service"] --- authdb[("auth-db<br/>PostgreSQL")]
        cust["customer-service"] --- custdb[("customer-db")]
        acct["account-service"] --- acctdb[("account-db")]
        txn["transaction-service"] --- txndb[("transaction-db<br/>ledger + outbox")]
        notif["notification-service"] --- notifdb[("notification-db")]
    end
    subgraph ai["Generative AI"]
        docsvc["document-service"]
        aisvc["ai-assistant-service"] --- aidb[("ai-db<br/>audit + escalations")]
        aisvc --- qdrant[("Qdrant<br/>vector DB")]
    end
    mq{{"RabbitMQ<br/>topic exchange bank.events"}}

    gw -->|validate JWT| auth
    gw --> cust & acct & txn & notif & docsvc & aisvc
    acct -->|"REST: profile exists?"| cust
    txn -->|"REST: apply posting (idempotent)"| acct
    txn -->|"transfer.completed (outbox relay)"| mq
    auth -->|user.login| mq
    mq --> notif
    docsvc -->|upload / list / delete| blob[("Azure Blob Storage<br/>container bank-policies")]
    aisvc -->|read blobs for ingestion| blob
    aisvc -->|"chat completions + embeddings"| aoai["Azure OpenAI in Azure AI Foundry<br/>gpt-5-nano · text-embedding-3-small"]
    aisvc -.->|"optional: Foundry Agent Service"| aoai
    aisvc -->|"tools, as the caller"| acct & txn
```

| Service | Responsibility | Own data store | Calls |
|---|---|---|---|
| api-gateway | Single entry point: path routing, token validation through auth-service (30 s cache), per-user rate limit, correlation IDs, blocks `/internal/*`, aggregated `/health`, serves the demo UI | none | every service |
| auth-service | Register, login, JWT (HS256, 60 min) issue and validation; roles CUSTOMER and ADMIN; ADMIN cannot self-register (bootstrapped from config) | auth-db (`users`) | RabbitMQ (`user.login`) |
| customer-service | Customer profile, KYC status (PENDING / VERIFIED / REJECTED, ADMIN-managed) | customer-db (`customers`) | none |
| account-service | Open SAVINGS/CURRENT accounts, balances, list/get; **sole owner of balances**; applies atomic idempotent postings | account-db (`accounts`, `postings`) | customer-service |
| transaction-service | Deposit, withdraw, transfer (`requestId`), statement with date filter and running balance | transaction-db (`money_requests`, `ledger_entries`, `outbox`) | account-service, RabbitMQ |
| notification-service | Consumes `transfer.completed` and `user.login`; records in-app notifications for both transfer parties | notification-db (`notifications`) | none |
| document-service | ADMIN upload / list / fetch / delete of policy documents | Azure Blob Storage `bank-policies` | Azure Blob |
| ai-assistant-service | `/ai/chat` (RAG), `/ai/explain-transactions` (tool-calling agent), ingestion, prompt registry, guardrails, audit log, escalations, usage | Qdrant collection `bank_policies` + ai-db (`ai_audit_log`, `escalations`) | Azure OpenAI, Azure Blob, account- and transaction-service |

Every service has its own folder, `requirements.txt`, `Dockerfile` and container. No two services share a
database: each relational store is a separate PostgreSQL 16 container that only its owner can reach.
Small cross-cutting plumbing (correlation IDs, JSON logs, structured errors, JWT parsing) lives in a
`common.py` that each service owns a copy of. `scripts/sync_common.py` keeps the copies identical and
a test enforces it. This keeps services independently buildable, with no shared runtime library.

## 2. Data ownership

| Data | Owner | Others see it through |
|---|---|---|
| Users, password hashes (bcrypt), roles | auth-service | JWT claims (`sub`, `role`, `email`) |
| Customer profile, KYC | customer-service | `GET /internal/customers/by-user/{id}` (account opening) |
| Accounts and balances | account-service | `/internal/accounts/*`, `/internal/postings` |
| Ledger, money requests, outbox | transaction-service | `GET /accounts/{id}/statement` (ownership checked with account-service) |
| Notifications | notification-service | `GET /notifications` (own only; ADMIN may list all) |
| Policy documents | document-service, in Azure Blob | ai-assistant-service reads the container for ingestion |
| Chunks + embeddings | ai-assistant-service (Qdrant) | `/ai/index/stats` (ADMIN) |
| AI audit log, escalations | ai-assistant-service (ai-db) | `/ai/audit`, `/ai/usage`, `/ai/escalations` (ADMIN) |

`/internal/*` endpoints need an `X-Internal-Token` header that only services hold, and the gateway never
routes them. A customer can only ever reach their own data. Ownership is checked in the service that owns
the data (B7: account and statement reads by another customer return 403).

## 3. Inter-service communication

**Synchronous REST.** Every call uses `httpx` with a timeout (`HTTP_TIMEOUT_SECONDS`, default 5 s; the
gateway allows 60 s for AI calls). A timeout becomes `504 UPSTREAM_TIMEOUT`, a refused connection becomes
`503 UPSTREAM_UNAVAILABLE`, and downstream errors keep their status, code and message. Every error body
has the same shape:

```json
{"error": {"status": 403, "code": "FORBIDDEN", "message": "You can only access your own accounts"},
 "correlation_id": "0b6e…", "service": "account-service"}
```

**Correlation IDs.** The gateway accepts `X-Correlation-ID` or creates one, forwards it on every hop
(REST headers and AMQP message `correlation_id`) and returns it to the client. Every service logs one JSON
line per request and event with `service` and `correlation_id`, so one ID follows a transfer through
gateway → transaction-service → account-service → RabbitMQ → notification-service:

```
docker compose logs | findstr <correlation-id>        (Windows)
docker compose logs | grep <correlation-id>           (Linux/macOS)
```

**Health.** Every service exposes `GET /health` with dependency checks (database, broker, Blob, Qdrant,
Azure OpenAI config). Compose health checks drive the startup order, and `GET /health` on the gateway
aggregates all eight services.

## 4. Money movement and event flow

```mermaid
sequenceDiagram
    autonumber
    participant C as Client
    participant G as api-gateway
    participant T as transaction-service
    participant A as account-service
    participant Q as RabbitMQ
    participant N as notification-service
    C->>G: POST /transactions/transfer {requestId, from, to, amount}
    G->>G: validate JWT (auth-service), rate limit, correlation ID
    G->>T: forward
    T->>T: INSERT money_request(requestId) PENDING (replay -> stored result)
    T->>A: POST /internal/postings (request_id)
    A->>A: one DB transaction: lock both rows (SELECT ... FOR UPDATE),<br/>check owner + funds, debit + credit, store posting(request_id)
    A-->>T: balances after
    T->>T: one DB transaction: ledger entries (running balance) +<br/>status COMPLETED + outbox event
    T-->>C: 200 {status: COMPLETED, replayed: false}
    T-)Q: outbox relay publishes transfer.completed (publisher confirms)
    Q-)N: deliver to queue notification-service.events
    N->>N: insert notifications (unique event_id+user_id, idempotent)
```

* **Atomicity (B4).** Both balances change in one ACID transaction inside account-service, the only owner of
  balances. Rows are locked in id order, so two opposite transfers cannot deadlock.
* **Idempotency (B4).** The `requestId` is the primary key in both `money_requests` and `postings`.
  Repeating a request returns the stored result with `"replayed": true` and never debits twice. Reusing a
  `requestId` with a different payload returns 409. If account-service times out, the request stays
  `PENDING` and a retry with the same `requestId` resumes it safely.
* **Events (B6).** The outbox row commits in the same transaction as the ledger, so an event is never lost
  or published for a transfer that did not happen. A background relay publishes it, so the transfer API
  never waits on the broker or on notification-service. The consumer is idempotent, which is the
  at-least-once contract.
* **Statement (B5).** Ledger entries carry `balance_after`, the running balance, and are returned newest
  first with an optional `from`/`to` date filter.

## 5. AI flow

```mermaid
flowchart LR
    q["POST /ai/chat"] --> rl["per-user AI rate limit<br/>(10/min)"]
    rl --> g1["input guardrails<br/>size · PII mask · injection · escalation ·<br/>other-customer · action · advice · scope"]
    g1 -- blocked/refused/escalated --> audit
    g1 -- "my transactions?" --> agent
    g1 --> emb["embed masked question<br/>text-embedding-3-small"]
    emb --> ret["Qdrant top-k=4 cosine"]
    ret --> gate{"best score ≥ 0.35?"}
    gate -- no --> nf["'I could not find this in the bank's documents'<br/>(model not called)"]
    gate -- yes --> prompt["prompt rag_answer.v3<br/>system + few-shot + context"]
    prompt --> llm["gpt-5-nano chat completions<br/>JSON schema · retries · content filter"]
    llm --> val["validate JSON · citations ⊆ retrieved ·<br/>no source → no answer · output PII/leak check"]
    val --> resp["answer + sources + confidence + usage + disclaimer<br/>(low confidence → escalation)"]
    nf --> audit[("audit log")]
    resp --> audit
    agent["transaction agent<br/>Foundry Agent Service or chat-tools loop"] --> tools["tools as the caller:<br/>list_my_accounts · get_recent_transactions"]
    tools --> agent
    agent --> audit
```

**Ingestion** (`POST /ai/ingest`, ADMIN): list blobs in `bank-policies` → skip blobs whose ETag and
chunking signature are already indexed → download → extract text per page (PDF in layout mode so table
rows stay intact, DOCX hard page breaks, TXT form feeds) → page-bounded token chunks with overlap →
embed in batches → replace the blob's points in Qdrant. Point IDs are `uuid5(blob_path#chunk_index)`, so
re-ingestion never duplicates, and points whose blob was deleted are removed. Each point stores
`document_name, blob_path, page, chunk_id, chunk_index, token_count, upload_date, etag, content_sha256,
ingested_at, text`.

**Transaction agent.** The model chooses tools and `ToolExecutor` runs them as the authenticated customer.
It verifies with account-service that the account belongs to the caller, then calls transaction-service
with the caller's own JWT, so ownership is checked twice. A denied call returns `ACCESS_DENIED` to the
model and is flagged in the audit log. The same agent definition can run in **Azure AI Foundry Agent
Service** (persistent agent, threads and runs, `requires_action` → tool outputs) when the container has
Entra ID credentials with the *Foundry User* (formerly *Azure AI User*) role. Otherwise it runs as a chat-completions tool loop
against the same Foundry model deployment (`AGENT_BACKEND=auto`).

## 6. Deployment view

* `docker compose up --build -d` starts 16 containers: 8 services, 6 PostgreSQL databases, Qdrant and
  RabbitMQ. Every container has a health check, and `depends_on: condition: service_healthy` orders the
  startup (databases and broker → owners → dependants → gateway).
* Only the gateway (8000), the Qdrant dashboard (6333) and the RabbitMQ console (15672) are published.
* Configuration comes only from environment variables (`.env`, git-ignored; `.env.example` holds
  placeholders). Compose fails fast with a clear message if a required secret is missing.
* Containers run as a non-root user. Prompts are mounted read-only into ai-assistant-service, so a new
  prompt version needs no image rebuild.

Azure resources (subscription *Azure subscription 1*, resource group `Sample`, region East US):

| Resource | Name | Purpose |
|---|---|---|
| Azure AI Foundry (AIServices) | `ishaan-bank-foundry`, project `bank-assistant` | deployments `gpt-5-nano` (GlobalStandard) and `text-embedding-3-small` (Standard) |
| Storage account (StorageV2, LRS, no public access, TLS 1.2) | `ishaanbankstorage` | Blob container `bank-policies` |
