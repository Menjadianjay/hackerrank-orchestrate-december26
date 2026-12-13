"""Whole-agent evaluator. For every case it checks:
  Evidence : brief + request + scope/report tables were queried; report queries are date-bounded by as_of; citations grounded.
  Reasoning: LLM judge checks metrics/claims/test design against retrieved evidence (trace-based, not the answer key).
  Decision : deterministic budget / eligibility-grounding / secondary-limit checks (agent.verify) + sample answer-key overlap.
Writes code/evaluation/evaluation.md and usage_report.md."""
import csv
import json
import pathlib
import re
import sys
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from agent import config, dbcheck, llm, tools, verify  # noqa: E402
sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))
from agent import config, llm, tools, verify  # noqa: E402

OUT = config.ROOT / "code" / "evaluation"
REPORT_DBS = ("delivery_report", "outcome_reports", "secondary_reports", "ab_tests", "video_segment_metrics")

JUDGE_SYS = """You audit a marketing-budget agent's plan for ONE case. You see the request, the agent's tool calls
(with result previews) and its final plan. Judge ONLY from that evidence.
Score each as pass/partial/fail:
 evidence: did it retrieve the brief and records for the right scope, and only use data available at as_of?
 reasoning: are metrics computed from counts (not clicks)? do creative claims and A/B findings follow from retrieved data? if a test is proposed, are arms/fixed/decision_rule sensible and cost/timing handled when the request gives them?
 decision: does the plan follow the client's objective, eligibility, budget and secondary limit; is unsupported spend left unallocated?
Reply with JSON only: {"evidence":"..","reasoning":"..","decision":"..","verdict":"pass|partial|fail","reason":"<=2 sentences","issues":["..."]}"""


def sql_checks(trace, req):
    issues = []
    queried = {s["args"].get("db", "") for s in trace.get("steps", []) if s["tool"] == "query_db"}
    tools_used = {s["tool"] for s in trace.get("steps", [])}
    if not tools_used & {"get_brief", "get_case_bundle"}:
        issues.append("brief never retrieved")
    as_of = next((v for k, v in req.items() if "as_of" in k.lower()), None)
    for s in trace.get("steps", []):
        if s["tool"] != "query_db" or s["args"].get("db") not in REPORT_DBS:
            continue
        sql = s["args"].get("sql", "")
        if as_of and as_of not in sql and not re.search(r"(?i)as_of|<=|<", sql):
            issues.append(f"report query on {s['args']['db']} has no visible as_of bound")
            break
    if "get_case_bundle" not in tools_used and not queried & {"case_scopes"}:
        issues.append("case_scopes (eligibility/caps) never queried")
    return issues


def judge(case_id, req, trace):
    steps = [{"tool": s["tool"], "args": s["args"], "result": s["result_preview"]} for s in trace.get("steps", [])][:30]
    payload = json.dumps({"request": req, "steps": steps, "plan": trace.get("plan")})[:60000]
    try:
        txt = llm.generate_text(JUDGE_SYS, payload, model=config.JUDGE_MODEL, max_tokens=900, tag=f"judge:{case_id}")
        m = re.search(r"\{.*\}", txt, re.S)
        if not m:
            return {"verdict": "partial", "reason": "judge returned no JSON", "issues": []}
        return json.loads(m.group(0))
    except Exception as e:
        return {"verdict": "partial", "reason": f"judge unavailable: {e}", "issues": []}


def answer_key(sample):
    p = config.DATASET / "sample_output.csv"
    if not sample or not p.exists():
        return {}
    out = {}
    with open(p, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            try:
                out[r["case_id"]] = {a["ad_variant_id"] for a in json.loads(r["allocations_json"])}
            except Exception:
                pass
    return out


def eval_case(args):
    cid, key = args
    tp = config.TRACE_DIR / "cases" / f"{cid}.json"
    if not tp.exists():
        return cid, {"verdict": "fail", "reason": "no trace for case", "issues": ["missing trace"]}
    trace = json.loads(tp.read_text())
    req = tools.load_request(cid) or {}
    plan = trace.get("plan", {})
    det = verify.verify(plan, req, trace.get("seen_text", "")) + dbcheck.check(plan, req) + sql_checks(trace, req)
    if not trace.get("verified", False):
        det.append("agent fell back to safe empty plan")
    j = judge(cid, req, trace)
    issues = det + j.get("issues", [])
    verdict = j.get("verdict", "partial")
    if any("budget" in i or "secondary limit" in i or "never retrieved" in i or "exceeds" in i or "after as_of" in i or "not eligible" in i or "does not belong" in i for i in det):       
        verdict = "fail"
    elif det and verdict == "pass":
        verdict = "partial"
    note = ""
    if cid in key:
        got = {a["ad_variant_id"] for a in plan.get("allocations", [])}
        exp = key[cid]
        jac = len(got & exp) / len(got | exp) if got | exp else 1.0
        note = f" Sample answer-key ad overlap (Jaccard): {jac:.2f}."
    return cid, {"verdict": verdict, "reason": j.get("reason", "") + note, "issues": issues, "judge": j}


def usage_report(n_cases):
    per = defaultdict(lambda: [0, 0, 0])
    if config.USAGE_LOG.exists():
        for line in config.USAGE_LOG.read_text().splitlines():
            r = json.loads(line)
            p = per[r["model"]]
            p[0] += 1
            p[1] += r["input_tokens"] + r["cache_read"] + r["cache_write"]
            p[2] += r["output_tokens"]
    lines = ["# Token usage and cost", "", f"Requests in run: {n_cases}", "",
             "| Provider | Model | Calls | Input tokens | Output tokens | Est. cost USD |", "|---|---|---|---|---|---|"]
    tc = ti = to = tn = 0
    for m, (n, i, o) in per.items():
        pi, po = config.PRICES.get(m, (0, 0))
        c = i / 1e6 * pi + o / 1e6 * po
        lines.append(f"| Google | {m} | {n} | {i} | {o} | {c:.4f} |")
        tc += c; ti += i; to += o; tn += n
    lines += ["", f"Total calls {tn}; total tokens {ti + to}; avg tokens/request {(ti + to) / max(n_cases, 1):.0f}; "
              f"est. total cost ${tc:.4f}; est. cost/request ${tc / max(n_cases, 1):.4f}.",
              "", "Costs use config.PRICES (USD per 1M tokens); zero means prices were not configured."]
    return "\n".join(lines)


def main(sample=False):
    p = config.DATASET / ("sample_marketing_requests.csv" if sample else "marketing_requests.csv")
    with open(p, newline="", encoding="utf-8") as f:
        cases = [r["case_id"] for r in csv.DictReader(f)]
    key = answer_key(sample)
    with ThreadPoolExecutor(config.WORKERS) as ex:
        res = dict(ex.map(eval_case, [(c, key) for c in cases]))
    OUT.mkdir(parents=True, exist_ok=True)
    cnt = defaultdict(int)
    body = []
    for c in cases:
        r = res[c]
        cnt[r["verdict"]] += 1
        body.append(f"### {c}: {r['verdict'].upper()}\n{r['reason']}\n" +
                    ("".join(f"- {i}\n" for i in r["issues"]) if r["issues"] else ""))
    (OUT / "evaluation.md").write_text(
        f"# Evaluation\n\nCases: {len(cases)} | pass {cnt['pass']} | partial {cnt['partial']} | fail {cnt['fail']}\n\n" + "\n".join(body))
    (OUT / "usage_report.md").write_text(usage_report(len(cases)))
    print(dict(cnt))
