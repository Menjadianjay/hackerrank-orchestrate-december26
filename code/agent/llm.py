"""Gemini wrapper (google-genai): retries, usage logging, function-calling helpers."""
import json
import os
import threading
import time

from google import genai
from google.genai import errors, types

from . import config

_lock = threading.Lock()
_client = None


def client():
    global _client
    if _client is None:
        key = os.environ.get("GEMINI_API_KEY") or os.environ.get("GOOGLE_API_KEY")
        _client = genai.Client(api_key=key)
    return _client


def declarations(tool_defs):
    return [types.Tool(function_declarations=[
        types.FunctionDeclaration(name=t["name"], description=t["description"],
                                  parameters_json_schema=t["input_schema"]) for t in tool_defs])]


def _log(model, tag, resp):
    u = resp.usage_metadata
    rec = {"tag": tag, "model": model,
           "input_tokens": getattr(u, "prompt_token_count", 0) or 0,
           "output_tokens": (getattr(u, "candidates_token_count", 0) or 0) + (getattr(u, "thoughts_token_count", 0) or 0),
           "cache_read": getattr(u, "cached_content_token_count", 0) or 0, "cache_write": 0}
    config.TRACE_DIR.mkdir(parents=True, exist_ok=True)
    with _lock, open(config.USAGE_LOG, "a", encoding="utf-8") as f:
        f.write(json.dumps(rec) + "\n")


def generate(contents, system, tool_defs=None, model=None, max_tokens=8192, tag=""):
    model = model or config.AGENT_MODEL
    cfg = types.GenerateContentConfig(
        system_instruction=system, max_output_tokens=max_tokens, temperature=0.2,
        tools=declarations(tool_defs) if tool_defs else None,
        automatic_function_calling=types.AutomaticFunctionCallingConfig(disable=True))
    last = None
    for attempt in range(7):
        try:
            resp = client().models.generate_content(model=model, contents=contents, config=cfg)
            _log(model, tag, resp)
            return resp
        except errors.APIError as e:
            last = e
            if getattr(e, "code", 0) in (400, 401, 403, 404):  # non-retryable
                raise
            time.sleep(min(2 ** attempt * 2, 60))
    raise RuntimeError(f"Gemini call failed after retries: {last}")


def generate_text(system, user, model=None, max_tokens=800, tag=""):
    resp = generate([types.Content(role="user", parts=[types.Part.from_text(text=user)])],
                    system, None, model or config.JUDGE_MODEL, max_tokens, tag)
    return resp.text or ""
