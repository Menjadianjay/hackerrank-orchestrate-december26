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
    try:
        plan, trace = planner.plan_case(cid)
    except Exception as e:
        from agent import tools, verify
        plan, trace = verify.safe_fallback(tools.load_request(cid) or {}), {"case_id": cid, "error": str(e), "verified": False}
        trace["plan"] = plan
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
    rows = [writer.row_from_plan(c, results[c]) for c in cases]
    out = config.ROOT / ("output_sample.csv" if a.sample else "output.csv")
    writer.write_csv(out, rows)
    print(f"wrote {len(rows)} rows -> {out}")


if __name__ == "__main__":
    main()
