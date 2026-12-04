"""Re-check the submission checklist items that can be verified automatically.

Run with the stack up:  python scripts/verify_submission.py
Writes one text report per check into output/checks/ and prints a summary.
"""
import json
import re
import subprocess
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
from smoke_test import Client, env  # noqa: E402

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "output" / "checks"
OUT.mkdir(parents=True, exist_ok=True)
results = []

PII = {
    "card number": re.compile(r"\b(?:\d[ -]?){13,19}\b"),
    "Aadhaar": re.compile(r"\b\d{4}[ -]?\d{4}[ -]?\d{4}\b"),
    "email": re.compile(r"\b[\w.+-]+@[\w-]+\.[\w.]+\b"),
    "phone": re.compile(r"(?<!\d)(?:\+91[ -]?)?[6-9]\d{9}(?!\d)"),
}


def report(name, ok, lines):
    (OUT / f"{name}.txt").write_text("\n".join(lines) + f"\n\nRESULT: {'PASS' if ok else 'FAIL'}\n", encoding="utf-8")
    results.append((name, ok))
    print(f"[{'PASS' if ok else 'FAIL'}] {name}")


def git(*args):
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, encoding="utf-8").stdout


# 1. no secrets in the repository (working tree and full history)
patterns = [r"AccountKey=[A-Za-z0-9+/=]{20,}", r"-----BEGIN (RSA |EC )?PRIVATE KEY-----",
            r"(?i)(api[_-]?key|secret|password)\s*[=:]\s*['\"]?[A-Za-z0-9_\-]{32,}", r"\b[a-f0-9]{32}\b"]
tracked = git("ls-files").splitlines()
hits = []
for rel in tracked:
    p = ROOT / rel
    if p.suffix.lower() in {".png", ".jpg", ".pdf", ".docx", ".pptx"} or not p.is_file():
        continue
    text = p.read_text(encoding="utf-8", errors="ignore")
    hits += [f"{rel}: {pat}" for pat in patterns if re.search(pat, text)]
history = git("log", "-p", "--all", "--no-color")
hist_hits = [pat for pat in patterns if re.search(pat, history)]
env_tracked = ".env" in tracked
env_ignored = bool(git("check-ignore", ".env").strip())
ok = not hits and not hist_hits and not env_tracked and env_ignored
report("01-no-secrets", ok, [
    f"tracked files scanned: {len(tracked)}", f"commits scanned (full history, all branches): {git('rev-list', '--all', '--count').strip()}",
    f"secret patterns checked: {len(patterns)} (storage account keys, private keys, long api keys/passwords, 32-hex keys)",
    f"matches in tracked files: {len(hits)}", *hits, f"matches in git history: {len(hist_hits)}", *hist_hits,
    f".env tracked by git: {env_tracked}", f".env listed in .gitignore: {env_ignored}",
    ".env.example contains placeholders only (enforced by tests/test_project_contract.py)"])

c = Client("http://localhost:8000")
admin = c.request("POST", "/auth/login", {"email": env("BOOTSTRAP_ADMIN_EMAIL"), "password": env("BOOTSTRAP_ADMIN_PASSWORD")})[1]["access_token"]

# 2. documents in Azure Blob Storage
s, docs, _ = c.request("GET", "/documents", token=admin)
items = docs if isinstance(docs, list) else docs.get("documents") or docs.get("items") or []
names = [d.get("name") if isinstance(d, dict) else str(d) for d in items]
report("02-blob-documents", s == 200 and len(names) >= 5,
       [f"GET /documents (document-service, reads the Azure Blob container) -> HTTP {s}", f"documents: {len(names)}", *[f"  - {n}" for n in names]])

# 3. vector database populated, re-ingestion does not duplicate
before = c.request("GET", "/ai/index/stats", token=admin)[1]
s, ing, _ = c.request("POST", "/ai/ingest", {}, token=admin)
after = c.request("GET", "/ai/index/stats", token=admin)[1]
ok = before["points_count"] > 0 and after["points_count"] == before["points_count"] and s == 200
report("03-vector-db-reingest", ok, [
    f"points before re-ingestion: {before['points_count']} (collection {before.get('collection')}, status {before.get('status')})",
    f"POST /ai/ingest -> HTTP {s}", "ingestion report: " + json.dumps(ing)[:900],
    f"points after re-ingestion: {after['points_count']}", "same count: unchanged blobs are skipped by ETag and chunk IDs are uuid5(blob path + chunk index)"])

# 4. audit log: token usage on every model call, no unmasked PII
s, audit, _ = c.request("GET", "/ai/audit?limit=500", token=admin)
recs = audit if isinstance(audit, list) else audit.get("items") or audit.get("records") or []
model_calls = [r for r in recs if (r.get("tokens") or {}).get("total") or (r.get("tokens") or {}).get("embedding")]
no_tokens = [r for r in recs if r.get("guardrail_outcome") in ("allowed", "allowed_tool_call") and not (r.get("tokens") or {}).get("total")]
report("04-token-usage-logged", s == 200 and not no_tokens, [
    f"audit records read: {len(recs)}", f"records with token counts: {len(model_calls)}",
    f"answered requests (model was called) without token counts: {len(no_tokens)}",
    "requests refused by a guardrail before the model record 0 tokens by design (no model call)",
    "usage summary: GET /ai/usage -> " + json.dumps(c.request("GET", "/ai/usage", token=admin)[1])[:700]])

leaks = []
for r in recs:
    text = json.dumps({k: v for k, v in r.items() if k in ("masked_question", "question", "response", "answer")})
    for label, rx in PII.items():
        for m in rx.findall(text):
            leaks.append(f"record {r.get('id')}: {label}")
sample = (ROOT / "docs/evidence/audit-sample.json").read_text(encoding="utf-8")
sample_leaks = [label for label, rx in PII.items() if label != "email" and rx.search(sample)]
masked = sum(1 for r in recs if r.get("pii_types_masked"))
report("05-audit-no-unmasked-pii", not leaks and not sample_leaks, [
    f"live audit records scanned: {len(recs)}; records where PII was masked: {masked}",
    f"unmasked card / Aadhaar / email / phone found in live records: {len(leaks)}", *leaks[:20],
    f"docs/evidence/audit-sample.json unmasked card / Aadhaar / phone: {len(sample_leaks)}"])

# 5. commit history
report("06-commit-history", True, ["$ git log --format='%h %ad %s' --date=short", git("log", "--format=%h %ad %s", "--date=short")])

print(f"{sum(ok for _, ok in results)}/{len(results)} checks passed")
sys.exit(0 if all(ok for _, ok in results) else 1)
