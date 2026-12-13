"""Tool-using planning loop for one case (Gemini function calling). Returns (plan, trace)."""
import json
from typing import cast
from google.genai import types
from .prompts import SUBMIT_TOOL, SYSTEM
from . import config, dbcheck, llm, tools, verify

def _text(t):
    return types.Part.from_text(text=t)


def plan_case(case_id):
    req = tools.load_request(case_id)
    if req is None:
        raise ValueError(f"unknown case {case_id}")
    all_tools = tools.TOOL_DEFS + [SUBMIT_TOOL]
    contents = [types.Content(role="user", parts=[_text(f"Plan case_id={case_id}. Request row:\n{json.dumps(req)}")])]
    seen = json.dumps(req)  # everything retrieved: used for grounding checks
    trace = {"case_id": case_id, "steps": [], "verification": []}
    plan, attempts = None, 0

    for _ in range(config.MAX_TURNS):
        resp = llm.generate(contents, SYSTEM, all_tools, tag=case_id)
        if not resp.candidates or not resp.candidates[0].content:
            contents.append(types.Content(role="user", parts=[_text("Empty reply. Use tools, then call submit_plan.")]))
            continue
        contents.append(resp.candidates[0].content)  # keep as-is (preserves thought signatures)
        calls = resp.function_calls or []
        if not calls:
            contents.append(types.Content(role="user", parts=[_text("Use tools, then call submit_plan.")]))
            continue
        parts, images, done = [], [], False
        for c in calls:
            name = c.name or ""
            args = json.loads(json.dumps(dict(c.args or {}), default=list))
            for m in args.get("decision_metrics") or []:
                if not isinstance(m, dict):
                    continue
                for blk in ("primary", "secondary"):
                    if isinstance(m.get(blk), dict):
                        m[blk].setdefault("value", None)
                        if isinstance(m[blk]["value"], float):
                            m[blk]["value"] = round(m[blk]["value"], 2)
            if name == "submit_plan":
                attempts += 1
                errs = verify.verify(args, req, seen) + dbcheck.check(args, req)
                trace["verification"].append({"attempt": attempts, "errors": errs})
                if not errs:
                    plan, done, out = args, True, {"result": "accepted"}
                elif attempts >= config.MAX_SUBMIT_ATTEMPTS:
                    plan, done, out = None, True, {"error": "rejected; giving up"}
                else:
                    out = {"error": "Fix these and resubmit: " + "; ".join(errs)}
                parts.append(types.Part.from_function_response(name=name, response=out))
                continue
            try:
                content, text = tools.dispatch(name, args)
            except Exception as e:
                content, text = f"tool error: {e}", ""
            seen += "\n" + text
            trace["steps"].append({"tool": name, "args": args, "result_preview": str(text)[:600]})
            if isinstance(content, list):  # media blocks
                note = []
                for b in content:
                    if b["type"] == "text":
                        note.append(b["text"])
                    else:
                        images.append(types.Part.from_bytes(data=cast(bytes, b["data"]), mime_type=str(b["mime"])))
                content = " ".join(note) or "image(s) attached next"
            parts.append(types.Part.from_function_response(name=name, response={"result": content}))
        contents.append(types.Content(role="user", parts=parts + images))
        if done:
            break

    trace["verified"] = plan is not None
    if plan is None:
        plan = verify.safe_fallback(req)
    trace["plan"] = plan
    trace["seen_text_len"] = len(seen)
    trace["seen_text"] = seen[:200000]
    return plan, trace
