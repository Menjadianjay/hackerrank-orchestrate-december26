"""OpenAI-compatible wrapper for small-quota providers (Groq): pacing against tokens-per-minute,
fast failure on daily/oversize limits, retries on per-minute limits, usage logging."""
import collections
import json
import os
import threading
import time
from typing import Any

from openai import APIConnectionError, APIStatusError, BadRequestError, OpenAI, RateLimitError

from . import config

_lock = threading.Lock()
_client = None
_win = collections.deque()  # (timestamp, estimated tokens) in the last 60 s


class ToolCallFailed(Exception):
    """Malformed / truncated / schema-invalid tool call (common on open models)."""


def client():
    global _client
    if _client is None:
        _client = OpenAI(base_url=os.environ.get("LLM_BASE_URL", "https://api.groq.com/openai/v1"),
                         api_key=os.environ.get("LLM_API_KEY") or os.environ.get("GROQ_API_KEY"), max_retries=0)
    return _client


def to_openai_tools(tool_defs):
    return [{"type": "function", "function": {"name": t["name"], "description": t["description"],
                                              "parameters": t["input_schema"]}} for t in tool_defs]


def _pace(est):
    """Block until `est` tokens fit in the sliding 60 s window (TPM_LIMIT, default 8000)."""
    limit = int(os.environ.get("TPM_LIMIT", "8000"))
    while True:
        with _lock:
            now = time.time()
            while _win and now - _win[0][0] > 60:
                _win.popleft()
            if not _win or sum(t for _, t in _win) + est <= limit:
                _win.append((now, est))
                return
            wait = 60 - (now - _win[0][0]) + 0.5
        time.sleep(max(wait, 1))


def _log(model, tag, resp):
    u = resp.usage
    rec = {"tag": tag, "model": model, "input_tokens": getattr(u, "prompt_tokens", 0) or 0,
           "output_tokens": getattr(u, "completion_tokens", 0) or 0, "cache_read": 0, "cache_write": 0}
    config.TRACE_DIR.mkdir(parents=True, exist_ok=True)
    with _lock, open(config.USAGE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def generate(messages, tool_defs=None, model=None, max_tokens=3500, tag=""):
    model = model or config.AGENT_MODEL
    kw: dict[str, Any] = dict(model=model, messages=messages, max_tokens=max_tokens, temperature=0.2)
    if tool_defs:
        kw["tools"] = to_openai_tools(tool_defs)
        kw["tool_choice"] = "required"
    if "gpt-oss" in model:
        kw["extra_body"] = {"reasoning_effort": os.environ.get("REASONING_EFFORT", "low")}
    est = sum(len(str(m.get("content", ""))) for m in messages) // 4 + (len(json.dumps(kw.get("tools", []))) // 4) + max_tokens
    last = None
    for attempt in range(6):
        _pace(est)
        try:
            resp = client().chat.completions.create(**kw)  # type: ignore
            _log(model, tag, resp)
            return resp
        except BadRequestError as e:
            s = str(e)
            sl = s.lower()
            if ("tool_use_failed" in sl or "failed_generation" in sl or "failed to parse tool call" in sl
                    or "tool call validation failed" in sl or "tool choice is required" in sl
                    or "did not call a tool" in sl):
                raise ToolCallFailed(s[:900])
            raise
        except RateLimitError as e:
            msg = str(e).lower()
            if "per day" in msg or "(rpd)" in msg or "(tpd)" in msg:
                raise RuntimeError(f"PerDay quota exhausted: {str(e)[:300]}")
            last = e
            wait = 20.0
            try:
                wait = float(e.response.headers.get("retry-after", 20))
            except Exception:
                pass
            time.sleep(min(wait + 1, 90))
        except (APIConnectionError, APIStatusError) as e:
            if isinstance(e, APIStatusError) and e.status_code in (401, 403, 404, 413):
                raise
            last = e
            time.sleep(min(2 ** attempt * 2, 60))
    raise RuntimeError(f"LLM call failed after retries: {last}")


def generate_text(system, user, model=None, max_tokens=800, tag=""):
    resp = generate([{"role": "system", "content": system}, {"role": "user", "content": user}],
                    None, model or config.JUDGE_MODEL, max_tokens, tag)
    return resp.choices[0].message.content or ""