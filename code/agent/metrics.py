"""Precomputed per-delivery metrics, derived only from rows already in the case bundle (cutoff applied).
Retrieval-side arithmetic: the model chooses and explains, it does not do the division."""


def _dicts(t):
    if not isinstance(t, dict) or "cols" not in t:
        return []
    return [dict(zip(t["cols"], r)) for r in t.get("rows", [])]


def _latest(rows):
    return max(rows, key=lambda r: str(r.get("reported_on") or "")) if rows else None


def _status(settles_on, as_of, complete):
    if not settles_on or str(settles_on)[:10] <= as_of:
        return "confirmed"
    return "partial_window" if complete else "pending"


def add_delivery_metrics(raw, req):
    as_of = str(raw.get("as_of") or req.get("as_of") or "")[:10]
    success = str(req.get("success_event") or "")
    sec_metric = str(req.get("secondary_metric") or "")
    outs, secs = {}, {}
    for r in _dicts(raw.get("outcome_reports")):
        if str(r.get("stage")) == "outcome":
            outs.setdefault(r["delivery_id"], []).append(r)
    for r in _dicts(raw.get("secondary_reports")):
        secs.setdefault(r["delivery_id"], []).append(r)
    rows = []
    for d in _dicts(raw.get("deliveries")):
        did = d["delivery_id"]
        cand = outs.get(did, [])
        exact = [r for r in cand if str(r.get("event")) == success]
        o = _latest(exact or cand)
        scand = secs.get(did, [])
        s = _latest([r for r in scand if str(r.get("metric")) == sec_metric] or scand)
        spend = d.get("spend_usd")
        n_out = o.get("count") if o else None
        cpo = round(spend / n_out, 2) if (o and spend is not None and n_out) else None
        num, den = (s.get("numerator"), s.get("denominator")) if s else (None, None)
        rate = round(100 * num / den, 2) if (s and num is not None and den) else None
        rows.append([did, d.get("ad_id"), d.get("scope_id"), spend, n_out,
                     _status(o.get("settles_on"), as_of, n_out is not None) if o else "none",
                     o.get("report_id") if o else None, cpo,
                     s.get("metric") if s else None, num, den, rate,
                     (_status(s.get("settles_on"), as_of, rate is not None) if s else "none"),
                     s.get("report_id") if s else None])
    cols = ["delivery_id", "ad_id", "scope_id", "spend_usd", "outcomes", "outcome_status", "outcome_report",
            "cost_per_outcome", "sec_metric", "sec_num", "sec_den", "sec_rate_pct", "sec_status", "sec_report"]
    out = {}
    for k, v in raw.items():
        out[k] = v
        if k == "deliveries":
            out["delivery_metrics"] = {"cols": cols, "rows": rows}
    return out