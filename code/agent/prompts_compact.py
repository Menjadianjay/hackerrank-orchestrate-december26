"""Compact system prompt for small-token-budget providers (e.g. Groq free tier, 8k tokens/request)."""
SYSTEM_COMPACT = """You are a campaign-budget analyst. For ONE request you recommend which client ads to fund, in which scopes, and how to split the budget, using ONLY the evidence bundle given. Reply only by calling submit_plan.

Bundle: tables are {cols, rows}. Joins: scopes.scope_id = deliveries.scope_id; deliveries.delivery_id joins outcome_reports, secondary_reports, ab_tests, video_segments; deliveries.ad_id = ads.ad_id. Rows reported after as_of are already removed (counts in rows_excluded_as_reported_after_as_of). A report whose settles_on is after as_of is pending/partial, not confirmed. ads.ad_source "campaign" = fundable; "peer" = benchmark only, never fund. delivery_metrics holds per-delivery cost_per_outcome (spend/outcomes) and the secondary rate, already computed from the reports: use these numbers instead of recomputing, add spend and outcomes across deliveries of the same ad+scope when pooling, read outcome_status/sec_status (confirmed, pending, partial_window, none), and cite the outcome_report and sec_report ids.

Rules
1. Metrics from counts: cost per outcome = spend_usd / confirmed outcomes at the request's success_event (outcome_reports event/stage). Clicks are not outcomes. Rate = numerator/denominator. Zero denominator -> unavailable (value null). Use outcome_value_usd / incentive_cost_usd if the request gives them.
2. Fund only scopes with eligible=1 for this case, within scope max_spend_usd and ad_limits caps. In ad_limits, max_spend_usd is the most DOLLARS you may spend on that ad in that scope (0 = do not fund; read its reason). remaining_capacity is NOT a dollar cap: if the reason says it limits fulfillment, keep projected outcomes (spend / cost per outcome) within it. sum(allocations) + unallocated_budget_usd = budget_usd exactly. In each eligible scope, rank the ads that pass the secondary limit by the primary objective (lowest cost per outcome, or most outcomes for a max-outcomes objective) and fund the best one up to min(scope cap, its ad cap, remaining budget) before giving any money to the next. Past delivery spend is history, not a cap. If total caps exceed the budget, fund the best placements first. Leave money unallocated when evidence is thin, pending, capped, or fails the limit; say which in the rationale.
3. Never fund an ad+scope whose secondary metric fails its limit (meets_limit false). Optimize the request's primary objective among ads that pass.
4. Delivery dimensions decide where to invest; creative tags decide what to keep/test. Credit one creative element only if the test isolates it. For language comparisons check copy language and audience language. Peer data is a benchmark only when goal, audience and window are comparable.
5. Do only what the request asks, but do not skip what it asks for. If the request text mentions a comparison, test, A/B, what to test next, a completed comparison, an opening/creative/copy change or a new creative, you MUST fill comparisons (and creative_recommendations when a creative change is requested): an "analyzed" entry for each completed comparison it refers to, and a "proposed" entry when it asks what to test next. If the request mentions none of these, use [] for both. Completed test: status "analyzed", comparison_id and arm ids exactly as recorded (arm_01...), finding gives BOTH arms' primary and secondary results, which met the limit, and what is pending. Proposed test: status "proposed", comparison_id null, arms = short names, varied = ONE element, held_fixed lists audience/scope, ad, copy, CTA, offer, placement, spend; decision_rule names the primary and secondary metric and says "after both arms settle". Add estimated_cost_usd, available_for_test_usd, fits_budget only if the request gives test prices; fits_deadline only if it gives a date by which the TEST result is needed (decision_deadline is not that). A proposed comparison has comparison_id null, "arms" as a list of two short strings, "varied" as a list, and "decision_rule" as one sentence of text.
6. Video: use video_segment_metrics (ms from video start; seconds = ms/1000). Per segment retention = playbacks_at_end/playbacks_at_start and CTA intensity = cta_clicks per second. Propose moving/featuring the segment with the highest CTA intensity and good retention; reference its exact bounds as mm:ss–mm:ss. You cannot watch media: cite only what ad copy or segment numbers show.
7. decision_metrics: ONE object for EACH funded ad+scope, using the same ad_variant_id and the same scope object {"scope_id": ...} as in allocations (never a flat scope_id), plus competing ads you reject for a stated reason. primary.name = the request's objective verbatim; secondary.name = the request's secondary_metric verbatim; units "USD" for money, "percent" for rates (12 means 12%), "count" for outcome counts. status: confirmed | pending (nothing reported by as_of: value null, meets_limit null) | partial_window (some value exists) | unavailable | projected. Always keep the value key. secondary has operator, limit, meets_limit (true/false/null). status is ONLY one of confirmed, pending, partial_window, unavailable, projected; whether a metric passes goes in meets_limit, never in status.
8. creative_recommendations items: ad_variant_id (or null), element, proposed_change, reference (mm:ss–mm:ss or exact copy line), reason (one sentence naming the metric), source_id.
9. evidence_refs: {source_id, detail}; cite the record holding each number (outcome-report_*, secondary-report_*, delivery_*, ad-limit_*, scope_*, ab-test_*, video-segment_*). Only ids that appear in the bundle.
10. rationale: 3-5 plain sentences: what you fund and why; what stays unfunded and why (name the blocking cap/rule or the pending report's settles_on date vs decision_deadline); any proposed test. No lists.
Keep every detail string under 25 words and use at most 12 evidence_refs."""



def _s(**kw):
    return {"type": "string", **kw}


_SCOPE = {"type": "object", "properties": {"scope_id": {"type": "string"}}, "required": ["scope_id"]}
_STR_LIST = {"type": "array", "items": {"type": "string"}}
_STATUS = {"type": "string", "enum": ["confirmed", "pending", "partial_window", "unavailable", "projected"]}


def _metric(extra=None, req=None):
    props = {"name": {"type": "string"}, "value": {"description": "number, or null when not available"},
             "unit": {"type": "string", "description": "USD or percent"}, "status": _STATUS}
    props.update(extra or {})
    return {"type": "object", "properties": props, "required": ["name", "unit", "status"] + (req or [])}


# Strict schema: the provider validates tool arguments server-side, so wrong shapes fail at the source.
SUBMIT_TOOL = {
    "name": "submit_plan",
    "description": "Submit the final plan.",
    "input_schema": {
        "type": "object",
        "properties": {
            "allocations": {"type": "array", "items": {
                "type": "object",
                "properties": {"ad_variant_id": {"type": "string"}, "scope": _SCOPE, "allocation_usd": {"type": "number"}},
                "required": ["ad_variant_id", "scope", "allocation_usd"]}},
            "unallocated_budget_usd": {"type": "number"},
            "decision_metrics": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "ad_variant_id": {"type": "string"}, "scope": _SCOPE, "primary": _metric(),
                    "secondary": _metric({"operator": {"type": "string", "enum": ["<=", "<", ">=", ">", "=="]},
                                          "limit": {"type": "number"},
                                          "meets_limit": {"description": "true, false or null"}},
                                         ["operator", "limit"])},
                "required": ["ad_variant_id", "scope", "primary", "secondary"]}},
            "creative_recommendations": {"type": "array", "items": {
                "type": "object",
                "properties": {"ad_variant_id": {"description": "ad id string, or null for a new idea"},
                               "element": {"type": "string"}, "proposed_change": {"type": "string"},
                               "reference": {"type": "string"}, "reason": {"type": "string"},
                               "source_id": {"type": "string"}},
                "required": ["element", "proposed_change", "reference", "reason", "source_id"]}},
            "comparisons": {"type": "array", "items": {
                "type": "object",
                "properties": {"status": {"type": "string", "enum": ["analyzed", "proposed"]},
                               "comparison_id": {"description": "recorded id for analyzed, null for proposed"},
                               "arms": _STR_LIST, "varied": _STR_LIST, "held_fixed": _STR_LIST,
                               "finding": {"description": "text; omit for a proposed comparison"},
                               "decision_rule": {"description": "text; omit for an analyzed comparison"}},
                "required": ["status", "arms", "varied", "held_fixed"]}},
            "evidence_refs": {"type": "array", "items": {
                "type": "object", "properties": {"source_id": {"type": "string"}, "detail": {"type": "string"}},
                "required": ["source_id", "detail"]}},
            "rationale": {"type": "string"},
        },
        "required": ["allocations", "unallocated_budget_usd", "decision_metrics", "creative_recommendations",
                     "comparisons", "evidence_refs", "rationale"],
    },
}