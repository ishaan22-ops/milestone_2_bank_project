"""Upload the bank policy documents to Azure Blob Storage (through document-service) and run ingestion.

    python scripts/seed_documents.py                 # the five base documents
    python scripts/seed_documents.py --with-demo     # also the fixed-deposit policy used in the live demo
    python scripts/seed_documents.py --force         # re-embed everything even if unchanged

Uses the ADMIN account from .env. Standard library only.
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from smoke_test import ROOT, Client, env  # noqa: E402


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--base", default="http://localhost:8000")
    parser.add_argument("--with-demo", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    c = Client(args.base)
    status, login, _ = c.request("POST", "/auth/login", {"email": env("BOOTSTRAP_ADMIN_EMAIL"), "password": env("BOOTSTRAP_ADMIN_PASSWORD")})
    if status != 200:
        print("admin login failed:", login)
        return 1
    token = login["access_token"]
    files = sorted((ROOT / "sample-docs").glob("*.*"))
    if args.with_demo:
        files += sorted((ROOT / "sample-docs" / "demo-new-policy").glob("*.*"))
    for path in files:
        status, body, _ = c.upload(path, token)
        print(f"upload {path.name}: HTTP {status} {'replaced' if body.get('replaced') else 'new'}" if status == 201 else f"upload {path.name}: {body}")
    status, report, cid = c.request("POST", "/ai/ingest", {"force": args.force}, token=token)
    print(f"\ningestion HTTP {status} (correlation {cid})")
    print(json.dumps({k: report[k] for k in ("summary", "documents", "removed", "chunking", "usage")} if status == 200 else report, indent=2))
    status, stats, _ = c.request("GET", "/ai/index/stats", token=token)
    print("\nvector collection:", json.dumps(stats, indent=2))
    return 0 if status == 200 else 1


if __name__ == "__main__":
    raise SystemExit(main())
