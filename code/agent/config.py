"""Central configuration. Override via environment variables."""
import os
import pathlib

ROOT = pathlib.Path(os.environ.get("REPO_ROOT", pathlib.Path(__file__).resolve().parents[2]))
DATASET = pathlib.Path(os.environ.get("DATASET_DIR", ROOT / "dataset"))
TRACE_DIR = pathlib.Path(os.environ.get("TRACE_DIR", ROOT / "code" / "traces"))
USAGE_LOG = TRACE_DIR / "usage.jsonl"

AGENT_MODEL = os.environ.get("AGENT_MODEL", "gemini-2.5-flash")  # set to the newest Gemini model your key can use
JUDGE_MODEL = os.environ.get("JUDGE_MODEL", "gemini-2.5-flash")
MAX_TURNS = int(os.environ.get("MAX_TURNS", "24"))
MAX_SUBMIT_ATTEMPTS = 3
WORKERS = int(os.environ.get("WORKERS", "6"))

# USD per 1M tokens (input, output). FILL THESE IN from the official pricing page
# before running; usage_report.md uses them for cost estimates. 0 = unknown.
PRICES = {
    "gemini-2.5-flash": (0.0, 0.0),  # add every model you use
}
