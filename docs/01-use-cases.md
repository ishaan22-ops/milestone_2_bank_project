# 01 · Generative AI use cases for Harbourline Bank

Customers repeatedly ask contact centre agents about fees, minimum balances, card disputes and loan
eligibility, and about entries on their own statements. The answers already exist in approved policy
documents and in the customer's own transaction history. A generative AI assistant can answer these
in plain language around the clock, provided it stays within those sources, protects personal data and
never acts on the customer's behalf.

## Candidate use cases

| # | Use case | Value | Data needed | Risk if wrong | Decision |
|---|---|---|---|---|---|
| 1 | **Policy and product Q&A** over approved documents (RAG) | Deflects routine contact-centre questions; consistent, cited answers 24x7 | Approved policy PDFs/DOCX/TXT in Azure Blob Storage | Customer acts on a wrong fee, limit or deadline (misselling, complaints, regulatory exposure) | **Implemented** (`POST /ai/chat`) |
| 2 | **Plain-language explanation of the customer's own recent transactions** (tool calling) | Fewer "what is this debit?" calls; better financial understanding | The signed-in customer's ledger, fetched live through a scoped tool | Wrong amount or date explained; worse, another customer's data exposed | **Implemented** (`POST /ai/explain-transactions`) |
| 3 | Complaint and dispute triage: classify free-text complaints, extract card/date/amount, route to the right team | Faster routing, regulatory turnaround times met | Complaint text, dispute procedure, case history | Mis-routed or delayed complaint; PII leakage into prompts | Future: needs case-management integration |
| 4 | Agent assist: draft replies for contact-centre staff, with a human approving every message | Shorter handling time, consistent tone | Policies + customer context | An unreviewed wrong reply reaches the customer | Future: human-in-the-loop UI needed |
| 5 | KYC document data extraction (IDs, address proofs) | Faster onboarding | Scanned identity documents | Identity fraud, wrong KYC status; highly sensitive PII | Not now: high risk, needs a specialised OCR/verification service |

## Selected use cases

**(a) Policy and product Q&A via RAG.** Answers come only from documents uploaded by an ADMIN into the
`bank-policies` Blob container, are cited by document and page, and are refused with *"I could not find
this in the bank's documents"* when nothing relevant is retrieved. This gives high value and low data
sensitivity, and grounding with citations makes every answer checkable.

**(b) Explanation of the customer's own transactions.** The model never receives a data dump. It asks
for data through `get_recent_transactions(account_id)`, and the service runs that call as the logged-in
customer after confirming they own the account. It shows that the assistant can personalise answers
without becoming a data-leak channel.

Both use cases are informational. Neither can change anything in the bank.

## What generative AI must not do in this bank

* **No actions:** never initiate, approve, reverse or schedule transfers, payments, withdrawals, loans,
  limit changes, card blocks or account closures. Requests such as *"Transfer 5,000 to account 12345 for
  me"* are refused before the model is called.
* **No financial, investment, tax or legal advice**, and no product recommendations ("which fund should I buy").
* **No credit or KYC decisions:** eligibility can be *explained* from policy, never *decided*.
* **No access to other customers' data:** tools are scoped to the authenticated user, and requests about
  other customers are refused.
* **No unsupported answers:** if the bank's documents do not say it, the assistant says so. It never
  guesses rates, fees or deadlines.
* **No disclosure of its instructions** or internal configuration.
* **No fraud judgements:** it explains transactions and points to the dispute procedure. It does not
  decide whether a transaction is fraudulent.

Every response carries the notice that it is AI-generated and not financial advice. A customer can ask
for a human at any time, and low-confidence answers are escalated automatically
(see [06-governance.md](06-governance.md)).
