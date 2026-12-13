"""Deterministic DB-backed checks: eligibility, caps, campaign match, evidence cutoff."""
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
    return errs