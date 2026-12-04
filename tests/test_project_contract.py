from pathlib import Path
import csv

ROOT = Path(__file__).resolve().parents[1]

def test_required_deliverables_exist():
    required = [
        "docker-compose.yml", ".env.example", "README.md",
        "docs/architecture.md", "docs/01-use-cases.md",
        "docs/02-llm-fundamentals.md", "docs/05-experiments.md",
        "docs/06-governance.md", "postman/bank-capstone.postman_collection.json",
        "prompts/rag_policy_v1.txt", "prompts/transaction_explanation_v1.txt",
        "eval/evaluation.csv",
    ]
    assert all((ROOT / path).is_file() for path in required)

def test_required_services_are_declared():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for service in [
        "api-gateway", "auth-service", "customer-service", "account-service",
        "transaction-service", "notification-service", "document-service",
        "ai-assistant-service", "qdrant", "rabbitmq",
    ]:
        assert f"{service}:" in compose

def test_secrets_not_embedded_in_compose():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    env_example = (ROOT / ".env.example").read_text(encoding="utf-8")
    forbidden = ["sk-", "DefaultEndpointsProtocol=https;"]
    assert not any(value in compose for value in forbidden)
    assert "AZURE_OPENAI_API_KEY" in env_example
    assert "AZURE_STORAGE_CONNECTION_STRING" in env_example

def test_evaluation_set_has_minimum_rows():
    with (ROOT / "eval/evaluation.csv").open(newline="", encoding="utf-8") as file:
        rows = list(csv.DictReader(file))
    assert len(rows) >= 10
    types = {row["type"] for row in rows}
    assert {"answerable", "unanswerable", "out_of_scope", "injection", "pii", "action", "data_access"}.issubset(types)

def test_prompts_are_versioned_and_grounded():
    rag = (ROOT / "prompts/rag_policy_v1.txt").read_text(encoding="utf-8")
    transaction = (ROOT / "prompts/transaction_explanation_v1.txt").read_text(encoding="utf-8")
    assert "Version:" in rag and "only from the provided context" in rag.lower()
    assert "Version:" in transaction and "get_recent_transactions" in transaction

