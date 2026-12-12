# Are the Campaigns Working? - agent + evaluator

## Setup
```bash
pip install -r code/requirements.txt          # Python 3.10+; ffmpeg on PATH for video frames
export GEMINI_API_KEY=...                   # never commit keys
# optional: AGENT_MODEL, JUDGE_MODEL, WORKERS; fill PRICES in code/agent/config.py for cost estimates
```
## Reproduce
```bash
python3 code/main.py --sample      # 37 sample cases -> output_sample.csv
python3 code/main.py eval --sample # evaluator (adds answer-key overlap on samples)
python3 code/main.py               # all 500 -> output.csv (resumes from code/traces/cases)
python3 code/main.py eval          # -> code/evaluation/evaluation.md, usage_report.md
```
Delete `code/traces` before the final run so the usage report covers one clean full run.

## Design
- **Agent**: Gemini function-calling loop (google-genai) (`agent/planner.py`). Tools: schema discovery, request, brief, read-only SQL over the
  SQLite files, image/video-frame viewer. No case-specific logic; table/column names are discovered at runtime.
- **Verifier** (`agent/verify.py`): deterministic *rejection* only (budget reconciliation, secondary-limit
  consistency, JSON contract, every cited id must have been retrieved). Failures go back to the model (max 3 tries),
  else a safe no-spend plan is written.
- **Comparisons**: completed A/B tests are retrieved from `ab_tests` and reported with both arms; otherwise the
  model proposes a test with arms / varied / held_fixed / decision_rule and cost/timing when specified.
- **Evaluator** (`evaluator/run_eval.py`): trace checks (brief + scopes retrieved, report queries date-bounded),
  deterministic decision checks, LLM judge over evidence/reasoning/decision, answer-key overlap on samples.
- **Nondeterminism**: LLM sampling varies between runs; traces are saved per case for audit.
