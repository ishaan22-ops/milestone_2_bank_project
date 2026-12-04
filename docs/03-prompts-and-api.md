# Prompt Engineering and Azure OpenAI APIs

Two prompt assets are committed under `prompts/` with explicit versions.

- `rag_policy_v1.txt` is grounded in retrieved chunks and requires structured JSON output.
- `transaction_explanation_v1.txt` defines the `get_recent_transactions(account_id)` tool use case.

The chat and embedding deployments are selected only through environment variables. Calls use Azure OpenAI chat completions and embeddings APIs. Retry with exponential back-off covers 429 and transient failures. Timeouts prevent unbounded waits, and content-filter responses are converted to a safe 400 response.

Structured RAG output is parsed and validated before return. Required fields are `answer`, `sources` and `confidence`. Source metadata is replaced with verified retrieved documents rather than model-provided citations.
