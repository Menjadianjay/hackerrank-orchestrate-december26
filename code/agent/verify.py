"""Deterministic verification of a plan against the output contract (output_json.md) and request.
It never makes decisions; it only rejects plans that break hard rules, so the model can repair them."""

STATUSES = {"confirmed", "pending", "unavailable", "partial_window", "projected"}
OPS = {"<=", "<", ">=", ">", "=="}
FIELDS = ["allocations", "unallocated_budget_usd", "decision_metrics", "creative_recommendations",
          "comparisons", "evidence_refs", "rationale"]


def find_budget(req):
    """Budget column name is not fixed by the spec; pick the budget-like numeric column."""
    prefs = [k for k in req if "budget" in k.lower() and "unalloc" not in k.lower()]
    prefs.sort(key=lambda k: ("remaining" not in k.lower(), len(k)))
    for k in prefs:
        try:
            return float(str(req[k]).replace("$", "").replace(",", ""))
        except ValueError:
            continue
    return None


def verify(plan, req, seen_text):
    errs = []
    for f in FIELDS:
        if f not in plan:
            errs.append(f"missing field {f}")
    if errs:
        return errs
    for f in ("allocations", "decision_metrics", "creative_recommendations", "comparisons", "evidence_refs"):
        if not isinstance(plan[f], list) or any(not isinstance(x, dict) for x in plan[f]):
            errs.append(f"{f} must be an array of objects")
    if errs:
        return errs

    budget = find_budget(req)
    total = 0.0
    for a in plan["allocations"]:
        if not a.get("ad_variant_id") or not isinstance(a.get("scope"), dict) or "scope_id" not in a["scope"]:
            errs.append(f"allocation needs ad_variant_id and scope.scope_id: {a}")
            continue
        amt = a.get("allocation_usd")
        if not isinstance(amt, (int, float)) or amt < 0:
            errs.append(f"bad allocation_usd: {a}")
            continue
        total += amt
        for ident in (a["ad_variant_id"], a["scope"]["scope_id"]):
            if str(ident) not in seen_text:
                errs.append(f"{ident} was never retrieved for this case (ungrounded allocation)")
    un = plan["unallocated_budget_usd"]
    if not isinstance(un, (int, float)) or un < 0:
        errs.append("unallocated_budget_usd must be a number >= 0")
    elif budget is not None and abs(total + un - budget) > 0.01:
        errs.append(f"allocations ({total}) + unallocated ({un}) != request budget ({budget})")

    funded = {(a["ad_variant_id"], a["scope"]["scope_id"]) for a in plan["allocations"]
              if isinstance(a.get("scope"), dict) and isinstance(a.get("allocation_usd"), (int, float))
              and a.get("allocation_usd", 0) > 0 and a.get("ad_variant_id") and "scope_id" in a["scope"]}
    judged = set()
    for m in plan["decision_metrics"]:
        sec, pri = m.get("secondary") or {}, m.get("primary") or {}
        key = (m.get("ad_variant_id"), (m.get("scope") or {}).get("scope_id"))
        judged.add(key)
        for blk, nm in ((pri, "primary"), (sec, "secondary")):
            if blk.get("status") not in STATUSES:
                errs.append(f"{nm} status invalid for {key}: {blk.get('status')} (use confirmed, pending, partial_window, unavailable or projected)")
            if "value" not in blk:
                errs.append(f"{nm}.value missing for {key}; use null when pending or unavailable")
            if blk.get("unit") == "pct":
                errs.append(f"{nm}.unit must be 'percent', not 'pct', for {key}")
            st, val = blk.get("status"), blk.get("value")
            if st in ("pending", "unavailable") and val is not None:
                errs.append(f"{nm} is {st} for {key}: value must be null")
            if st == "partial_window" and val is None:
                errs.append(f"{nm} is partial_window with no value for {key}: use pending with value null if nothing is reported yet")
        if sec.get("operator") not in OPS:
            errs.append(f"secondary.operator invalid for {key}")
        if "meets_limit" not in sec or sec["meets_limit"] not in (True, False, None):
            errs.append(f"secondary.meets_limit must be true/false/null for {key}")
        v, lim, op = sec.get("value"), sec.get("limit"), sec.get("operator")
        if isinstance(v, (int, float)) and isinstance(lim, (int, float)) and op in OPS and sec.get("meets_limit") is not None:
            ok = {"<=": v <= lim, "<": v < lim, ">=": v >= lim, ">": v > lim, "==": v == lim}[op]
            if ok != sec["meets_limit"]:
                errs.append(f"meets_limit inconsistent with value/limit for {key}")
        if key in funded and sec.get("meets_limit") is False:
            errs.append(f"funded placement {key} fails the secondary limit")
    for k in funded - judged:
        errs.append('funded placement %s in %s has no decision_metrics entry: add an object with "ad_variant_id": "%s", '
                    '"scope": {"scope_id": "%s"}, "primary": {...}, "secondary": {...}' % (k[0], k[1], k[0], k[1]))

    for c in plan["comparisons"]:
        if c.get("status") not in ("analyzed", "proposed"):
            errs.append("comparison status must be analyzed or proposed")
        for lst in ("arms", "varied", "held_fixed"):
            v = c.get(lst)
            if not isinstance(v, list) or not all(isinstance(x, str) for x in v):
                errs.append(f"comparison.{lst} must be a list of strings (got {str(v)[:80]}; comparison status={c.get('status')})")
        if c.get("status") == "analyzed" and not c.get("comparison_id"):
            errs.append("analyzed comparison needs the recorded comparison_id")
        if c.get("status") == "analyzed" and str(c.get("comparison_id")) not in seen_text:
            errs.append(f"comparison {c.get('comparison_id')} never retrieved")
        if c.get("status") == "analyzed" and len(str(c.get("finding", "")).strip()) < 40:
            errs.append("analyzed comparison needs a finding covering both arms' primary and secondary results")
        if c.get("status") == "proposed" and c.get("comparison_id") is not None:
            errs.append("proposed comparison must have comparison_id null (it is a future test, not a recorded one)")
        if c.get("status") == "proposed" and not str(c.get("decision_rule") or "").strip():
            errs.append("proposed comparison needs a decision_rule: one sentence naming the primary and secondary metric")
    for r in plan["creative_recommendations"]:
        for k in ("element", "proposed_change", "reference", "reason", "source_id"):
            if not r.get(k):
                errs.append(f"creative recommendation missing {k}: {str(r)[:80]}")
        if r.get("source_id") and str(r["source_id"]) not in seen_text:
            errs.append(f"creative source_id {r['source_id']} was never retrieved")
    for r in plan["evidence_refs"]:
        if not r.get("source_id") or not r.get("detail"):
            errs.append(f"evidence ref needs source_id and detail: {r}")
        elif str(r["source_id"]) not in seen_text:
            errs.append(f"cited source {r['source_id']} was never retrieved (fabricated citation)")
    if not str(plan["rationale"]).strip():
        errs.append("rationale is empty")
    return errs


def safe_fallback(req):
    """Used only if the model cannot produce a valid plan: fund nothing, explain."""
    b = find_budget(req) or 0
    return {"allocations": [], "unallocated_budget_usd": b, "decision_metrics": [],
            "creative_recommendations": [], "comparisons": [], "evidence_refs": [],
            "rationale": "No plan could be verified against the evidence and limits, so no spend is allocated."}