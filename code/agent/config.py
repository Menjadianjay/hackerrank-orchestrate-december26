"""Central configuration. Override via environment variables."""
import os
import pathlib

ROOT = pathlib.Path(os.environ.get("REPO_ROOT", pathlib.Path(__file__).resolve().parents[2]))
DATASET = pathlib.Path(os.environ.get("DATASET_DIR", ROOT / "dataset"))
TRACE_DIR = pathlib.Path(os.environ.get("TRACE_DIR", ROOT / "code" / "traces"))
USAGE_LOG = TRACE_DIR / "usage.jsonl"

AGENT_MODEL = os.environ.get("AGENT_MODEL", "gemini-3.8-flash")
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "gemini-3.5-flash-lite")
MAX_TURNS = int(os.environ.get("MAX_TURNS", "24"))
MAX_SUBMIT_ATTEMPTS = 5
WORKERS = int(os.environ.get("WORKERS", "3"))

# USD per 1M tokens (input, output). FILL THESE IN from the official pricing page
# before running; usage_report.md uses them for cost estimates. 0 = unknown.
PRICES = {
    "gemini-3.8-flash": (0.0, 0.0),        # USD per 1M tokens (input, output)
    "gemini-3.5-flash-lite": (0.0, 0.0),
}

def _load_dotenv():
    for d in (ROOT, ROOT / "code"):
        f = d / ".env"
        if not f.is_file():
            continue
        for line in f.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if not line or line.startswith("#") or "=" not in line:
                continue
            k, v = line.split("=", 1)
            k = k.replace("export ", "").strip()
            os.environ.setdefault(k, v.strip().strip('"').strip("'"))


_load_dotenv()