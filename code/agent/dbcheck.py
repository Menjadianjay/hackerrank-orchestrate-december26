"""Deterministic DB-backed checks: eligibility, caps, campaign match, evidence cutoff, completeness."""
import re

from . import tools

ID_COLS = [("ab_tests", "comparison_id"), ("outcome_reports", "report_id"),
           ("secondary_reports", "report_id"), ("video_segment_metrics", "segment_report_id"),
           ("ad_limits", "limit_id")]
NO = {"0", "false", "no", "n", "f"}


def _rows(db, sql, params=()):
    con = tools._connect(db)
    try:
        return con.execute(sql, params).fetchall()
    finally:
        con.close()


def _num(x):
    try:
        return float(x)
    except (TypeError, ValueError):
        return None


def check(plan, req):
    errs = []
    as_of, case, camp = (req.get("as_of") or "")[:10], req.get("case_id"), req.get("campaign_id")
    if not as_of:
        return errs
    scopes = {r[0]: (r[1], _num(r[2])) for r in _rows(
        "case_scopes", "select scope_id, eligible, max_spend_usd from case_scopes where case_id=?", (case,))}
    per_scope = {}
    for a in plan.get("allocations", []):
        ad, sid = a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id")
        amt = _num(a.get("allocation_usd")) or 0
        if sid not in scopes:
            errs.append(f"scope {sid} does not belong to {case}")
            continue
        if scopes[sid][0] is not None and str(scopes[sid][0]).strip().lower() in NO:
            errs.append(f"scope {sid} is not eligible")
        per_scope[sid] = per_scope.get(sid, 0) + amt
        ad_rows = _rows("ads", "select campaign_id, ad_source from ads where ad_id=?", (ad,))
        if not ad_rows:
            errs.append(f"ad {ad} is not in the ad catalog")
        else:
            if camp and ad_rows[0][0] != camp:
                errs.append(f"ad {ad} belongs to {ad_rows[0][0]}, not {camp}")
            src = str(ad_rows[0][1] or "").lower()
            if "peer" in src or "compet" in src:
                errs.append(f"ad {ad} is a peer/competitor ad and cannot be funded")
        lim = _rows("ad_limits",
                    "select max_spend_usd from ad_limits where scope_id=? and ad_id=? "
                    "and (effective_on is null or substr(effective_on,1,10)<=?) "
                    "and (reported_on is null or substr(reported_on,1,10)<=?) "
                    "order by effective_on desc limit 1", (sid, ad, as_of, as_of))
        ad_cap = _num(lim[0][0]) if lim else None
        if ad_cap is not None and amt > ad_cap + 0.01:
            errs.append(f"{ad} in {sid}: {amt} exceeds ad limit {ad_cap}")
    for sid, tot in per_scope.items():
        cap = scopes[sid][1]
        if cap is not None and tot > cap + 0.01:
            errs.append(f"scope {sid}: total {tot} exceeds scope cap {cap}")
    ids = {r.get("source_id") for r in plan.get("evidence_refs", [])}
    ids |= {c.get("comparison_id") for c in plan.get("comparisons", []) if c.get("comparison_id")}
    for sid in filter(None, ids):
        for db, col in ID_COLS:
            for (rep,) in _rows(db, f"select reported_on from {db} where {col}=?", (sid,)):
                if rep and str(rep)[:10] > as_of:
                    errs.append(f"{sid} was reported on {rep}, after as_of {as_of}")
    for c in plan.get("comparisons", []):
        if c.get("status") == "analyzed" and c.get("comparison_id"):
            rec = {r[0] for r in _rows("ab_tests", "select distinct arm_id from ab_tests where comparison_id=?",
                                       (c["comparison_id"],))}
            bad = [a for a in c.get("arms", []) if a not in rec]
            if rec and bad:
                errs.append(f"comparison {c['comparison_id']}: arms must be the recorded arm ids {sorted(rec)}, got {bad}")
    errs += _coverage_errors(plan, req, scopes, per_scope, as_of)
    errs += _rank_errors(plan, req, scopes, as_of)
    return errs



ASKS_COMPARISON = re.compile(r"compar|a/b|ab[- ]test", re.I)
ASKS_PROPOSED_TEST = re.compile(r"propos\w*[^.?!]{0,60}\btest|what (we |to |should )?(we )?test|next test|follow-up test|test next|design a test|test to run", re.I)


def _coverage_errors(plan, req, scopes, per_scope, as_of):
    """Completeness checks: asked-for comparisons must be present, and unspent budget must be justified
    by a real block (cap, failed limit, pending) rather than unused headroom on a passing ad."""
    errs = []
    q = str(req.get("question") or "")
    comps = plan.get("comparisons", [])
    sids = list(scopes)
    if sids and ASKS_COMPARISON.search(q) and not any(c.get("status") == "analyzed" for c in comps):
        marks = ",".join("?" * len(sids))
        dids = [r[0] for r in _rows("delivery_report", f"select delivery_id from delivery_report where scope_id in ({marks}) "
                                                        f"and substr(delivery_date,1,10)<=?", (*sids, as_of))]
        n = []
        if dids:
            dm = ",".join("?" * len(dids))
            n = _rows("ab_tests", f"select count(*) from ab_tests where delivery_id in ({dm}) "
                                  f"and substr(reported_on,1,10)<=?", (*dids, as_of))
        if n and n[0][0]:
            errs.append("the request refers to a completed comparison and one exists in the bundle: add an 'analyzed' "
                        "comparison (recorded comparison_id and arm ids, finding for both arms)")
    if ASKS_PROPOSED_TEST.search(q) and not any(c.get("status") == "proposed" for c in comps):
        errs.append("the request asks what to test next: add a 'proposed' comparison (arms, one varied element, "
                    "held_fixed, decision_rule)")
    if req.get("outcome_value_usd") or req.get("incentive_cost_usd"):
        return errs  # value/incentive objectives can justify leaving money unspent; skip the headroom check
    un = plan.get("unallocated_budget_usd")
    if not isinstance(un, (int, float)) or un <= 1:
        return errs
    alloc = {}
    for a in plan.get("allocations", []):
        k = (a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id"))
        alloc[k] = alloc.get(k, 0) + (_num(a.get("allocation_usd")) or 0)
    for m in plan.get("decision_metrics", []):
        pri, sec = m.get("primary") or {}, m.get("secondary") or {}
        ad, sid = m.get("ad_variant_id"), (m.get("scope") or {}).get("scope_id")
        if sid not in scopes or pri.get("status") != "confirmed" or sec.get("meets_limit") is not True:
            continue
        if scopes[sid][0] is not None and str(scopes[sid][0]).strip().lower() in NO:
            continue
        lim = _rows("ad_limits",
                    "select max_spend_usd from ad_limits where scope_id=? and ad_id=? "
                    "and (effective_on is null or substr(effective_on,1,10)<=?) "
                    "and (reported_on is null or substr(reported_on,1,10)<=?) "
                    "order by effective_on desc limit 1", (sid, ad, as_of, as_of))
        ad_cap = _num(lim[0][0]) if lim else None
        scope_cap = scopes[sid][1]
        room = [un]
        if scope_cap is not None:
            room.append(scope_cap - per_scope.get(sid, 0))
        if ad_cap is not None:
            room.append(ad_cap - alloc.get((ad, sid), 0))
        head = min(room)
        if head > 1:
            errs.append(f"{ad} in {sid} passes both metrics and can take ${head:.0f} more under its caps, yet "
                        f"${un:.0f} is unallocated: fund it up to its cap, or put the blocking reason in the rationale")
    return errs


def _rank_errors(plan, req, scopes, as_of):
    """Within a scope, money should go to the better passing ad first (by the model's own reported values)."""
    obj = str(req.get("objective") or "").lower()
    if not obj:
        return []
    lower_better = not ("max" in obj and "cost" not in obj)
    alloc, rows = {}, {}
    for a in plan.get("allocations", []):
        k = (a.get("ad_variant_id"), (a.get("scope") or {}).get("scope_id"))
        alloc[k] = alloc.get(k, 0) + (_num(a.get("allocation_usd")) or 0)
    for m in plan.get("decision_metrics", []):
        pri, sec = m.get("primary") or {}, m.get("secondary") or {}
        k = (m.get("ad_variant_id"), (m.get("scope") or {}).get("scope_id"))
        v = _num(pri.get("value"))
        if k[1] in scopes and pri.get("status") == "confirmed" and sec.get("meets_limit") is True and v is not None:
            rows[k] = v
    errs = []
    for (ad_w, sid), v_w in rows.items():
        if alloc.get((ad_w, sid), 0) <= 0:
            continue
        for (ad_b, sid_b), v_b in rows.items():
            if sid_b != sid or ad_b == ad_w or v_b == v_w:
                continue
            if (v_b < v_w) if lower_better else (v_b > v_w):
                lim = _rows("ad_limits", "select max_spend_usd from ad_limits where scope_id=? and ad_id=? "
                            "and (effective_on is null or substr(effective_on,1,10)<=?) "
                            "and (reported_on is null or substr(reported_on,1,10)<=?) "
                            "order by effective_on desc limit 1", (sid, ad_b, as_of, as_of))
                cap = _num(lim[0][0]) if lim else None
                room = (cap - alloc.get((ad_b, sid), 0)) if cap is not None else 1e9
                if room > 1:
                    errs.append(f"in {sid}, {ad_b} ranks better than {ad_w} on the primary metric and has room under its "
                                f"caps, but {ad_w} gets money: fund {ad_b} first (up to its cap), then {ad_w}")
    return errs