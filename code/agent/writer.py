import csv
import json

COLUMNS = ["case_id", "allocations_json", "unallocated_budget_usd", "decision_metrics_json",
           "creative_recommendations_json", "comparisons_json", "evidence_refs_json", "rationale"]


def row_from_plan(case_id, p):
    j = lambda v: json.dumps(v, separators=(",", ":"), ensure_ascii=False)
    un = p["unallocated_budget_usd"]
    un = int(un) if float(un).is_integer() else round(float(un), 2)
    return [case_id, j(p["allocations"]), un, j(p["decision_metrics"]), j(p["creative_recommendations"]),
            j(p["comparisons"]), j(p["evidence_refs"]), " ".join(str(p["rationale"]).split())]


def write_csv(path, rows):
    with open(path, "w", newline="", encoding="utf-8") as f:
        w = csv.writer(f, lineterminator="\n")
        w.writerow(COLUMNS)
        w.writerows(rows)
