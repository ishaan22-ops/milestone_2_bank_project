"""Configuration for ai-assistant-service, read once from environment variables.

Every generation, retrieval and governance knob is configurable so experiments
(eval/run_experiments.py) can vary one value at a time with ``dataclasses.replace``.
"""
from __future__ import annotations

import os
from dataclasses import dataclass, field


def _int(name: str, default: int) -> int:
    return int(os.getenv(name, str(default)))


def _float(name: str, default: float) -> float:
    return float(os.getenv(name, str(default)))


def _opt_float(name: str, default: float | None) -> float | None:
    raw = os.getenv(name)
    if raw is None or raw.strip() == "":
        return default
    if raw.strip().lower() in {"none", "default", "off"}:
        return None
    return float(raw)


@dataclass(frozen=True)
class Settings:
    # Azure OpenAI (deployed in an Azure AI Foundry resource)
    azure_endpoint: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_ENDPOINT", ""))
    azure_api_key: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_API_KEY", ""))
    azure_api_version: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_API_VERSION", "2025-04-01-preview"))
    chat_deployment: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_CHAT_DEPLOYMENT", ""))
    embedding_deployment: str = field(default_factory=lambda: os.getenv("AZURE_OPENAI_EMBEDDING_DEPLOYMENT", ""))
    embedding_dimensions: int = field(default_factory=lambda: _int("EMBEDDING_DIMENSIONS", 1536))

    # Azure AI Foundry Agent Service (optional backend for the transaction agent)
    agent_backend: str = field(default_factory=lambda: os.getenv("AGENT_BACKEND", "auto"))  # auto | foundry | chat-tools
    foundry_project_endpoint: str = field(default_factory=lambda: os.getenv("AZURE_FOUNDRY_PROJECT_ENDPOINT", ""))
    foundry_agent_name: str = field(default_factory=lambda: os.getenv("AZURE_FOUNDRY_AGENT_NAME", "bank-transaction-explainer"))

    # Azure Blob Storage (document store)
    blob_connection_string: str = field(default_factory=lambda: os.getenv("AZURE_STORAGE_CONNECTION_STRING", ""))
    blob_container: str = field(default_factory=lambda: os.getenv("AZURE_STORAGE_CONTAINER", "bank-policies"))

    # Vector database
    qdrant_url: str = field(default_factory=lambda: os.getenv("QDRANT_URL", "http://qdrant:6333"))
    collection: str = field(default_factory=lambda: os.getenv("QDRANT_COLLECTION", "bank_policies"))

    # RAG
    chunk_size_tokens: int = field(default_factory=lambda: _int("CHUNK_SIZE_TOKENS", 200))
    chunk_overlap_tokens: int = field(default_factory=lambda: _int("CHUNK_OVERLAP_TOKENS", 30))
    top_k: int = field(default_factory=lambda: _int("TOP_K", 4))
    similarity_threshold: float = field(default_factory=lambda: _float("SIMILARITY_THRESHOLD", 0.35))

    # Generation: policy Q&A (RAG)
    temperature: float | None = field(default_factory=lambda: _opt_float("TEMPERATURE", 0.0))
    top_p: float | None = field(default_factory=lambda: _opt_float("TOP_P", 1.0))
    max_output_tokens: int = field(default_factory=lambda: _int("MAX_OUTPUT_TOKENS", 800))
    reasoning_effort: str = field(default_factory=lambda: os.getenv("REASONING_EFFORT", "minimal"))
    response_format: str = field(default_factory=lambda: os.getenv("RESPONSE_FORMAT", "json_schema"))  # json_schema|json_object|none

    # Generation: transaction explanation (tool calling)
    explain_temperature: float | None = field(default_factory=lambda: _opt_float("EXPLAIN_TEMPERATURE", 0.3))
    explain_max_output_tokens: int = field(default_factory=lambda: _int("EXPLAIN_MAX_OUTPUT_TOKENS", 1200))
    explain_reasoning_effort: str = field(default_factory=lambda: os.getenv("EXPLAIN_REASONING_EFFORT", "low"))

    # Prompt templates
    prompts_dir: str = field(default_factory=lambda: os.getenv("PROMPTS_DIR", "/app/prompts"))
    rag_prompt_version: str = field(default_factory=lambda: os.getenv("RAG_PROMPT_VERSION", "latest"))
    explain_prompt_version: str = field(default_factory=lambda: os.getenv("EXPLAIN_PROMPT_VERSION", "latest"))

    # Input limits and governance
    max_input_chars: int = field(default_factory=lambda: _int("MAX_INPUT_CHARS", 2000))
    max_input_tokens: int = field(default_factory=lambda: _int("MAX_INPUT_TOKENS", 400))
    rate_limit_per_minute: int = field(default_factory=lambda: _int("AI_RATE_LIMIT_PER_MINUTE", 10))
    low_confidence_threshold: float = field(default_factory=lambda: _float("LOW_CONFIDENCE_THRESHOLD", 0.5))

    # Resilience
    llm_timeout_seconds: float = field(default_factory=lambda: _float("LLM_TIMEOUT_SECONDS", 30))
    llm_max_retries: int = field(default_factory=lambda: _int("LLM_MAX_RETRIES", 3))

    # Pricing (USD per 1M tokens) used for cost estimates; see docs/02-llm-fundamentals.md
    price_input_per_1m: float = field(default_factory=lambda: _float("PRICE_INPUT_PER_1M", 0.05))
    price_output_per_1m: float = field(default_factory=lambda: _float("PRICE_OUTPUT_PER_1M", 0.40))
    price_embedding_per_1m: float = field(default_factory=lambda: _float("PRICE_EMBEDDING_PER_1M", 0.02))

    # Other services
    account_service_url: str = field(default_factory=lambda: os.getenv("ACCOUNT_SERVICE_URL", "http://account-service:8000"))
    transaction_service_url: str = field(default_factory=lambda: os.getenv("TRANSACTION_SERVICE_URL", "http://transaction-service:8000"))

    def public_view(self) -> dict:
        """Non-secret effective configuration (exposed on GET /ai/config)."""
        hidden = {"azure_api_key", "blob_connection_string"}
        return {k: v for k, v in self.__dict__.items() if k not in hidden}

    def cost(self, prompt_tokens: int, completion_tokens: int, embedding_tokens: int = 0) -> float:
        return round(
            prompt_tokens * self.price_input_per_1m / 1e6
            + completion_tokens * self.price_output_per_1m / 1e6
            + embedding_tokens * self.price_embedding_per_1m / 1e6,
            8,
        )
