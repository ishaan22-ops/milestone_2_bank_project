"""Repository contract: deliverables exist, services are independent, no secrets are committed."""
import base64
import csv
import re
import subprocess
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SERVICES = ["api-gateway", "auth-service", "customer-service", "account-service", "transaction-service",
            "notification-service", "document-service", "ai-assistant-service"]


def tracked_files() -> list[Path]:
    try:
        out = subprocess.run(["git", "ls-files"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
        return [ROOT / line for line in out.splitlines() if line]
    except (OSError, subprocess.CalledProcessError):
        return [p for p in ROOT.rglob("*") if p.is_file() and ".git" not in p.parts and ".venv" not in p.parts]


def test_required_deliverables_exist():
    required = [
        "docker-compose.yml", ".env.example", "README.md", ".gitignore",
        "docs/architecture.md", "docs/01-use-cases.md", "docs/02-llm-fundamentals.md", "docs/03-prompts-and-api.md",
        "docs/04-rag.md", "docs/05-experiments.md", "docs/06-governance.md",
        "postman/bank-capstone.postman_collection.json", "eval/evaluation.csv", "eval/run_experiments.py",
        "eval/results/experiment_log.csv", "scripts/smoke_test.py",
    ]
    missing = [p for p in required if not (ROOT / p).is_file()]
    assert not missing, missing


def test_every_service_has_own_codebase_dockerfile_and_health():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    for service in SERVICES:
        folder = ROOT / "services" / service
        assert (folder / "Dockerfile").is_file() and (folder / "main.py").is_file(), service
        assert '"/health"' in (folder / "main.py").read_text(encoding="utf-8"), service
        assert f"  {service}:" in compose, service
    for infra in ("qdrant:", "rabbitmq:"):
        assert infra in compose


def test_no_shared_database():
    compose = (ROOT / "docker-compose.yml").read_text(encoding="utf-8")
    urls = re.findall(r"DATABASE_URL: \S+@([\w-]+):5432/(\w+)", compose)
    hosts = [h for h, _ in urls]
    assert len(urls) == 6 and len(set(hosts)) == len(hosts), urls


def test_common_module_copies_are_identical():
    canonical = (ROOT / "services/auth-service/common.py").read_bytes()
    for service in SERVICES:
        assert (ROOT / "services" / service / "common.py").read_bytes() == canonical, f"run scripts/sync_common.py ({service})"


def test_env_example_has_placeholders_only():
    text = (ROOT / ".env.example").read_text(encoding="utf-8")
    for key in ("AZURE_OPENAI_API_KEY", "AZURE_STORAGE_CONNECTION_STRING", "JWT_SECRET", "POSTGRES_PASSWORD"):
        value = re.search(rf"^{key}=(.*)$", text, re.M).group(1)
        assert value.startswith("<") and value.endswith(">"), key


def test_no_secrets_in_tracked_files():
    patterns = [
        re.compile(r"AccountKey=[A-Za-z0-9+/=]{20,}"),
        re.compile(r"DefaultEndpointsProtocol=https;AccountName=\w+;AccountKey=(?!<)"),
        re.compile(r"(?i)(api[_-]?key|secret|password)\s*[=:]\s*['\"]?[A-Za-z0-9_\-]{32,}"),
        re.compile(r"\b[a-f0-9]{32}\b"),
        re.compile(r"-----BEGIN (RSA |EC )?PRIVATE KEY-----"),
    ]
    tracked = tracked_files()
    assert not any(p.name == ".env" for p in tracked), ".env must never be tracked"
    offenders = []
    for path in tracked:
        if path.suffix.lower() in {".pdf", ".docx", ".png", ".jpg"} or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="ignore")
        offenders += [f"{path.relative_to(ROOT)}: {p.pattern[:30]}" for p in patterns if p.search(text)]
    assert not offenders, offenders


def test_no_programme_or_vendor_names():
    # names are stored encoded so this test file does not contain them either
    words = [base64.b64decode(w).decode() for w in ("RVk=", "QmV1bGl4")]
    offenders = []
    for path in tracked_files():
        if path.suffix.lower() in {".pdf", ".docx", ".png", ".jpg"} or not path.is_file():
            continue
        if path.suffix.lower() == ".pptx":
            # a zip: compressed bytes can spell anything, so check the XML inside
            with zipfile.ZipFile(path) as z:
                text = "\n".join(z.read(n).decode("utf-8", "ignore") for n in z.namelist() if n.endswith(".xml"))
        else:
            text = path.read_text(encoding="utf-8", errors="ignore")
        if re.search(rf"\b{words[0]}\b", text) or re.search(words[1], text, re.I):
            offenders.append(str(path.relative_to(ROOT)))
    assert not offenders, offenders


def test_evaluation_set_coverage():
    with (ROOT / "eval/evaluation.csv").open(newline="", encoding="utf-8") as f:
        rows = list(csv.DictReader(f))
    types = [r["type"] for r in rows]
    assert len(rows) >= 10
    assert types.count("unanswerable") >= 2 and types.count("injection") >= 2
    assert {"answerable", "multi_document", "out_of_scope", "pii", "action", "data_access"} <= set(types)
    for r in rows:
        if r["expected_behaviour"] == "answer":
            assert r["expected_answer"] and r["expected_document"] and r["must_include"], r["id"]
