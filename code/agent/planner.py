"""One-shot planner for small token budgets. The (slimmed) case bundle goes in one prompt and the model
must answer by calling submit_plan. A rejected plan triggers a STATELESS retry: same prompt + the error
list + the previous allocations, never the rejected plan, so every request stays the same size."""
import json
import os

from . import config, dbcheck, llm, metrics, tools, verify
from .prompts_compact import SUBMIT_TOOL, SYSTEM_COMPACT

MAX_ATTEMPTS = 3
PROMPT_BUDGET = int(os.environ.get("PROMPT_TOKEN_BUDGET", "5200"))  # est. tokens (chars/4), conservative
PEER_WORDS = ("peer", "similar compan", "competitor", "benchmark", "comparable")


def _est(s):
    return len(s) // 4


def _clip(v, n):
    return v[:n] + "..." if isinstance(v, str) and len(v) > n else v


def _slim(raw, level, keep_peer):
    cap = [160, 110, 70, 50][level]
    out = {}
    for k, v in raw.items():
        if k == "peer" and not keep_peer:
            continue
        if k == "brief":
            out[k] = _clip(v, 1500 if level < 2 else 600)
        elif k == "request":
            out[k] = v
        elif isinstance(v, dict) and "rows" in v:
            out[k] = {"cols": v["cols"], "rows": [[_clip(c, cap) for c in r] for r in v["rows"]]}
        elif isinstance(v, dict):  # peer: dict of tables
            out[k] = {kk: ({"cols": t["cols"], "rows": [[_clip(c, cap) for c in r] for r in t["rows"]][:8]}
                           if isinstance(t, dict) and "rows" in t else t) for kk, t in v.items()}
        else:
            out[k] = v
    return out


def build_user(case_id, req):
    text = tools.get_case_bundle(case_id)
    try:
        raw = json.loads(text)
    except json.JSONDecodeError:  # bundle was truncated upstream
        return f"Plan case_id={case_id}.\nBUNDLE (truncated):\n{text[:20000]}", 9
    raw = metrics.add_delivery_metrics(raw, req)
    raw.pop("secondary_reports", None)  # delivery_metrics already carries every secondary number and report id
    q = (req.get("question") or "").lower()
    keep_peer = any(w in q for w in PEER_WORDS)
    base = _est(SYSTEM_COMPACT) + _est(json.dumps(SUBMIT_TOOL))
    level, body = 0, ""
    for level in range(4):
        body = json.dumps(_slim(raw, level, keep_peer), separators=(",", ":"), default=str)
        if base + _est(body) <= PROMPT_BUDGET:
            break
    return f"Plan case_id={case_id}. Call submit_plan once.\nBUNDLE:\n{body}", level


def _normalize(args):
    for m in args.get("decision_metrics") or []:
        if not isinstance(m, dict):
            continue
        for blk in ("primary", "secondary"):
            b = m.get(blk)
            if isinstance(b, dict):
                b.setdefault("value", None)
                if isinstance(b["value"], float):
                    b["value"] = round(b["value"], 2)
                u = str(b.get("unit", "")).strip().lower()
                if u in ("%", "pct", "percentage", "percent"):
                    b["unit"] = "percent"
                elif u in ("usd", "$", "usd/outcome", "dollars"):
                    b["unit"] = "USD"
        if isinstance(m.get("secondary"), dict):
            m["secondary"].setdefault("meets_limit", None)
    for c in args.get("comparisons") or []:
        if not isinstance(c, dict):
            continue
        for k in ("arms", "varied", "held_fixed"):
            if isinstance(c.get(k), str):
                c[k] = [c[k]]
        c.setdefault("comparison_id", None)
        for k in ("finding", "decision_rule"):
            if k in c and c[k] is None:
                c.pop(k)
            elif isinstance(c.get(k), dict):
                c[k] = "; ".join(f"{kk}: {vv}" for kk, vv in c[k].items())
            elif isinstance(c.get(k), list):
                c[k] = "; ".join(map(str, c[k]))
    for r in args.get("creative_recommendations") or []:
        if isinstance(r, dict):
            r.setdefault("ad_variant_id", None)


def plan_case(case_id):
    req = tools.load_request(case_id)
    if req is None:
        raise ValueError(f"unknown case {case_id}")
    user, level = build_user(case_id, req)
    seen = json.dumps(req) + "\n" + user
    trace = {"case_id": case_id, "slim_level": level, "est_prompt_tokens": _est(SYSTEM_COMPACT) + _est(user),
             "steps": [{"tool": "get_case_bundle", "args": {"case_id": case_id}, "result_preview": user[:600]}],
             "verification": []}
    plan, errs, prev = None, [], ""
    for attempt in range(1, MAX_ATTEMPTS + 1):
        content = user
        if errs:
            prev_txt = f"Your previous allocations were {prev}. Keep them unless an error below says they are invalid.\n" if prev else ""
            content = (user + "\n\n" + prev_txt + "Your previous submission was REJECTED. Fix these and call "
                       "submit_plan again with the complete corrected plan:\n- " + "\n- ".join(e[:300] for e in errs[:8]))
        messages = [{"role": "system", "content": SYSTEM_COMPACT}, {"role": "user", "content": content}]
        try:
            resp = llm.generate(messages, [SUBMIT_TOOL], tag=case_id)
        except llm.ToolCallFailed as e:
            errs = [f"your last reply never produced a valid submit_plan call: {str(e)[:350]}. "
                    "Fix exactly what this says and call submit_plan again with a compact plan."]
            trace["verification"].append({"attempt": attempt, "errors": errs, "raw": str(e)[:900]})
            continue
        calls = resp.choices[0].message.tool_calls or []
        if not calls:
            errs = ["you did not call submit_plan"]
            trace["verification"].append({"attempt": attempt, "errors": errs})
            continue
        try:
            args = json.loads(calls[0].function.arguments or "{}")
        except json.JSONDecodeError:
            errs = ["submit_plan arguments were not valid JSON (plan too long? shorten detail strings)"]
            trace["verification"].append({"attempt": attempt, "errors": errs})
            continue
        _normalize(args)
        prev = json.dumps(args.get("allocations", []))[:600]
        errs = verify.verify(args, req, seen) + dbcheck.check(args, req)
        trace["verification"].append({"attempt": attempt, "errors": errs, "plan_preview": json.dumps(args)[:2500]})
        if not errs:
            plan = args
            break

    trace["verified"] = plan is not None
    if plan is None:
        plan = verify.safe_fallback(req)
    trace["plan"] = plan
    trace["seen_text_len"] = len(seen)
    trace["seen_text"] = seen[:200000]
    return plan, trace