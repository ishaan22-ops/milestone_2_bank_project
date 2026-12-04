"""Copy the canonical services/auth-service/common.py into every other service.

Services do not import code from each other; each keeps its own copy so it can be
built and deployed independently. Run after editing the canonical file:
    python scripts/sync_common.py
"""
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "services" / "auth-service" / "common.py"

for service in sorted((ROOT / "services").iterdir()):
    if service.is_dir() and service != SOURCE.parent:
        (service / "common.py").write_bytes(SOURCE.read_bytes())
        print(f"synced {service.name}/common.py")
