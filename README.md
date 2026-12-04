# Retail Bank Microservices with Azure OpenAI

A local Docker Compose prototype for core retail banking and grounded AI assistance.

## Prerequisites

- Docker Desktop
- Azure OpenAI resource with one chat deployment and one embedding deployment
- Azure Blob Storage account and connection string
- Copy `.env.example` to `.env` and set secrets locally

## Azure Setup

1. In Azure OpenAI Studio, deploy a chat model and an embedding model.
2. Set `AZURE_OPENAI_*` values in `.env`.
3. Create the `bank-policies` Blob container or allow the service to use the configured container.
4. Upload the five files in `sample-docs/` through `POST /documents` or the Azure portal.

## Start

```powershell
Copy-Item .env.example .env
# Edit .env with local secrets
docker compose up --build
```

Open the gateway at `http://localhost:8000`. Swagger UI is at `http://localhost:8000/docs`.

## Smoke Flow

```powershell
# Register and login
Invoke-RestMethod -Method Post -Uri http://localhost:8000/auth/register -ContentType application/json -Body '{"email":"customer@example.com","password":"StrongPass123!","role":"CUSTOMER"}'
$login = Invoke-RestMethod -Method Post -Uri http://localhost:8000/auth/login -ContentType application/json -Body '{"email":"customer@example.com","password":"StrongPass123!"}'
$h = @{Authorization="Bearer $($login.access_token)"}

Invoke-RestMethod -Method Post -Uri http://localhost:8000/customers -Headers $h -ContentType application/json -Body '{"full_name":"Sample Customer","kyc_status":"VERIFIED"}'
$account = Invoke-RestMethod -Method Post -Uri http://localhost:8000/accounts -Headers $h -ContentType application/json -Body '{"account_type":"SAVINGS"}'
Invoke-RestMethod -Method Post -Uri http://localhost:8000/transactions/deposit -Headers $h -ContentType application/json -Body (@{account_id=$account.id;amount=5000}|ConvertTo-Json)

Invoke-RestMethod -Method Post -Uri http://localhost:8000/ai/ingest -Headers $h
Invoke-RestMethod -Method Post -Uri http://localhost:8000/ai/chat -Headers $h -ContentType application/json -Body '{"question":"What is the minimum opening balance for a savings account?"}'
Invoke-RestMethod -Method Get -Uri http://localhost:8000/health
```

For ADMIN operations, register a second user with `role: "ADMIN"` and use that login token.

## Local URLs

- Gateway: http://localhost:8000
- RabbitMQ management: http://localhost:15672
- Qdrant: http://localhost:6333/dashboard

## Validation

```powershell
python -m compileall services tests
python -m pytest -q tests/test_project_contract.py
docker compose config --quiet
```

Contract tests verify required services, deliverables, evaluation coverage, prompt grounding and secret placeholders. Live Azure and Docker evidence require local credentials and a running Docker engine.

## Security

Never commit `.env`. The repository contains placeholder values only. Audit logs store masked or derived fields and no raw PII.
