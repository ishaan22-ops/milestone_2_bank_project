import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
AI_SERVICE = ROOT / "services" / "ai-assistant-service"
sys.path.insert(0, str(AI_SERVICE))
os.environ.setdefault("PROMPTS_DIR", str(ROOT / "prompts"))
os.environ.setdefault("SERVICE_NAME", "tests")
