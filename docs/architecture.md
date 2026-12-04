# Architecture

The system is a set of independently containerised FastAPI services behind one API gateway. Each owns an isolated SQLite store or external backing store. A transfer publishes a durable event to RabbitMQ; notification-service consumes and records it.

## Service Ownership

- auth-service: users and JWT credentials
- customer-service: customer profiles and KYC
- account-service: account records
- transaction-service: balances, transactions and idempotency records
- notification-service: notifications
- document-service: Azure Blob document operations
- ai-assistant-service: vector data and AI audit records
- api-gateway: routing, correlation IDs and upstream proxying

## AI Flow

1. ADMIN uploads or replaces a document through document-service.
2. ai-assistant-service downloads it from Azure Blob Storage.
3. Text is extracted, chunked with overlap, embedded through Azure OpenAI, and stored in Qdrant.
4. Chat requests are masked and checked for injection, scope and rate limits.
5. Questions are embedded and matched against Qdrant; no model call occurs below the retrieval threshold.
6. Grounded answers are returned with citations and usage values.
7. Transaction explanations call the transaction service tool only after JWT ownership validation.

## Transfer Guarantees

A repeated `requestId` is stored in the transaction service and returns the original result. Balances and transaction records commit in one local database transaction. RabbitMQ publication occurs after commit; notification processing is independent of the transfer response.
