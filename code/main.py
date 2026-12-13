"""Entry point.
  python3 code/main.py                 -> run all requests, write <repo>/output.csv
  python3 code/main.py --sample        -> run sample requests, write <repo>/output_sample.csv
  python3 code/main.py --limit 5       -> first N cases (smoke test)
  python3 code/main.py eval [--sample] -> evaluate traces, write code/evaluation/*.md
"""
import argparse
import csv
import json
import sys
from concurrent.futures import ThreadPoolExecutor
import threading
QUOTA_DEAD = threading.Event()
sys.path.insert(0, __file__.rsplit("/", 1)[0])
from agent import config, planner, writer  # noqa: E402


def read_cases(sample):
    p = config.DATASET / ("sample_marketing_requests.csv" if sample else "marketing_requests.csv")
    with open(p, newline="", encoding="utf-8") as f:
        return [r["case_id"] for r in csv.DictReader(f)]


def run_one(cid):
    tp = config.TRACE_DIR / "cases" / f"{cid}.json"
    if tp.exists():  # resume: reuse finished case traces (delete to force a rerun)
        return cid, json.loads(tp.read_text())["plan"]
    from agent import tools, verify
    if QUOTA_DEAD.is_set():  # daily quota gone: don't waste calls on the remaining cases
        return cid, verify.safe_fallback(tools.load_request(cid) or {})
    try:
        plan, trace = planner.plan_case(cid)
    except Exception as e:
        if "PerDay" in str(e):
            QUOTA_DEAD.set()
            print(f"[{cid}] DAILY QUOTA EXHAUSTED: stopping the run. Rerun after reset or enable billing.", file=sys.stderr)
        else:
            print(f"[{cid}] ERROR: {str(e)[:300]}", file=sys.stderr)
        return cid, verify.safe_fallback(tools.load_request(cid) or {})
    tp.parent.mkdir(parents=True, exist_ok=True)
    tp.write_text(json.dumps(trace, indent=1))
    return cid, plan

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("cmd", nargs="?", default="run", choices=["run", "eval"])
    ap.add_argument("--sample", action="store_true")
    ap.add_argument("--limit", type=int)
    a = ap.parse_args()
    if a.cmd == "eval":
        from evaluator import run_eval
        return run_eval.main(a.sample)
    cases = read_cases(a.sample)[: a.limit]
    with ThreadPoolExecutor(config.WORKERS) as ex:
        results = dict(ex.map(run_one, cases))
    failed = [c for c in cases if not (config.TRACE_DIR / "cases" / f"{c}.json").exists()]
    if failed:
        print(f"WARNING: {len(failed)}/{len(cases)} cases failed and were NOT saved: {failed[:10]}", file=sys.stderr)
        print("Rerun to retry them. Do not submit this file.", file=sys.stderr)
    rows = [writer.row_from_plan(c, results[c]) for c in cases]
    out = config.ROOT / ("output_sample.csv" if a.sample else "output.csv")
    writer.write_csv(out, rows)
    print(f"wrote {len(rows)} rows -> {out}")

if __name__ == "__main__":
    main()
