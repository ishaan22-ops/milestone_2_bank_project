"""Collect RAG evidence from a running stack into docs/evidence/.

    python scripts/collect_evidence.py

Writes:
  blob-container.md     GET /documents (what is in the Azure Blob container)
  vector-db-stats.json  GET /ai/index/stats (Qdrant collection, points per document)
  ingestion-log.txt     ingestion log lines from ai-assistant-service (docker compose logs)
"""
from __future__ import annotations

import json
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import ROOT, Client, env  # noqa: E402

OUT = ROOT / "docs" / "evidence"


def main() -> int:
    OUT.mkdir(parents=True, exist_ok=True)
    c = Client("http://localhost:8000")
    s, login, _ = c.request("POST", "/auth/login", {"email": env("BOOTSTRAP_ADMIN_EMAIL"),
                                                     "password": env("BOOTSTRAP_ADMIN_PASSWORD")})
    if s != 200:
        print("admin login failed", s, login)
        return 1
    token = login["access_token"]
    now = datetime.now(timezone.utc).strftime("%Y-%m-%d %H:%M UTC")

    s, docs, cid = c.request("GET", "/documents", token=token)
    items = docs.get("documents", docs) if isinstance(docs, dict) else docs
    lines = ["# Azure Blob container contents", "",
             f"`GET /documents` as ADMIN on {now} (correlation `{cid}`), HTTP {s}.", "",
             "| Blob | Size (bytes) | Content type | Last modified | Uploaded by (user ID) | SHA-256 (first 12) |",
             "|---|---|---|---|---|---|"]
    for d in items:
        lines.append(f"| {d.get('name')} | {d.get('size')} | {d.get('content_type')} | {d.get('last_modified')} "
                     f"| {d.get('uploaded_by') or ''} | {str(d.get('sha256') or '')[:12]} |")
    lines += ["", "Container and storage account as reported by document-service:", "",
              "```json", json.dumps({k: v for k, v in (docs.items() if isinstance(docs, dict) else [])
                                     if k != "documents"}, indent=2), "```", ""]
    (OUT / "blob-container.md").write_text("\n".join(lines), encoding="utf-8")

    s, stats, _ = c.request("GET", "/ai/index/stats", token=token)
    (OUT / "vector-db-stats.json").write_text(json.dumps({"captured_at": now, "http_status": s, **stats}, indent=2),
                                              encoding="utf-8")

    logs = subprocess.run(["docker", "compose", "logs", "--no-color", "--no-log-prefix", "ai-assistant-service"],
                          cwd=ROOT, capture_output=True, text=True, encoding="utf-8", errors="replace").stdout
    keep = [l for l in logs.splitlines()
            if any(k in l for k in ("ingestion", "blob ingested", "blob unchanged", "removed chunks"))]
    (OUT / "ingestion-log.txt").write_text("\n".join(keep[-200:]) + "\n", encoding="utf-8")

    print(f"blob documents: {len(items)}; points: {stats.get('points_count')}; ingestion log lines: {len(keep)}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
