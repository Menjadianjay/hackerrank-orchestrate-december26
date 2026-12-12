"""Read-only retrieval tools. Table/column names are discovered at runtime via get_schema."""
import base64
import csv
import functools
import json
import re
import sqlite3
import subprocess

from . import config

D = config.DATASET


@functools.lru_cache(maxsize=None)
def _requests():
    out = {}
    for name in ("marketing_requests.csv", "sample_marketing_requests.csv"):
        p = D / name
        if p.exists():
            with open(p, newline="", encoding="utf-8") as f:
                for r in csv.DictReader(f):
                    out.setdefault(r["case_id"], r)
    return out


def load_request(case_id):
    return _requests().get(case_id)


def _connect(db):
    db = re.sub(r"[^a-z_]", "", db.replace(".sqlite", ""))
    p = D / f"{db}.sqlite"
    if not p.exists():
        raise ValueError(f"unknown database {db}")
    return sqlite3.connect(f"file:{p}?mode=ro", uri=True)


@functools.lru_cache(maxsize=None)
def get_schema():
    out = {}
    for p in sorted(D.glob("*.sqlite")):
        con = _connect(p.stem)
        tabs = {}
        for (t,) in con.execute("select name from sqlite_master where type='table'"):
            cols = [r[1] for r in con.execute(f'pragma table_info("{t}")')]
            n = con.execute(f'select count(*) from "{t}"').fetchone()[0]
            sample = [{k: (v[:100] if isinstance(v, str) else v) for k, v in zip(cols, r)}
            for r in con.execute(f'select * from "{t}" limit 1')]
            tabs[t] = {"columns": cols, "rows": n, "sample": sample}
        out[p.stem] = tabs
    return json.dumps(out, default=str)[:30000]

def get_request(case_id):
    r = load_request(case_id)
    return json.dumps(r) if r else f"no such case_id {case_id}"


def get_brief(campaign_id):
    d = D / "campaign_briefs"
    hits = [p for p in sorted(d.iterdir()) if p.is_file() and campaign_id in p.name] if d.exists() else []
    if not hits and d.exists():
        hits = [p for p in sorted(d.iterdir()) if p.is_file() and campaign_id in p.read_text(errors="ignore")]
    if not hits:
        return f"no brief found for {campaign_id}"
    return hits[0].read_text(errors="ignore")[:8000]


def query_db(db, sql, limit=100):
    s = sql.strip().rstrip(";")
    if not re.match(r"(?is)^(select|with)\b", s):
        return "error: only SELECT queries are allowed"
    try:
        con = _connect(db)
        cur = con.execute(s)
        cols = [c[0] for c in cur.description]
        rows = cur.fetchmany(limit + 1)
    except Exception as e:  # surface SQL errors so the model can correct itself
        return f"sql error: {e}"
    trunc = len(rows) > limit
    rows = rows[:limit]
    txt = json.dumps({"columns": cols, "rows": rows, "truncated": trunc}, default=str)
    return txt[:16000]


def _img_block(data, media="image/jpeg"):
    return {"type": "image", "data": data, "mime": media}


def inspect_media(path, timestamps=None):
    """Return image blocks (image file, or video frames at given seconds) for the model to look at."""
    p = (D / path) if not str(path).startswith("/") else pathlib.Path(path)
    if not p.exists():
        p = D / "media" / path
    if not p.exists():
        return [{"type": "text", "text": f"media not found: {path}"}]
    ext = p.suffix.lower()
    if ext in (".png", ".jpg", ".jpeg", ".webp", ".gif"):
        mt = {".png": "image/png", ".webp": "image/webp", ".gif": "image/gif"}.get(ext, "image/jpeg")
        return [_img_block(p.read_bytes(), mt)]
    blocks = []
    for t in (timestamps or [0, 2, 4, 6]):
        try:
            data = subprocess.run(["ffmpeg", "-v", "error", "-ss", str(t), "-i", str(p), "-frames:v", "1",
                                   "-vf", "scale=640:-1", "-f", "image2pipe", "-vcodec", "mjpeg", "-"],
                                  capture_output=True, timeout=30).stdout
        except Exception as e:
            return [{"type": "text", "text": f"ffmpeg unavailable or failed: {e}"}]
        if data:
            blocks += [{"type": "text", "text": f"frame at {t}s:"}, _img_block(data)]
    return blocks or [{"type": "text", "text": "no frames extracted"}]


import pathlib  # noqa: E402  (used above in inspect_media)

TOOL_DEFS = [
    {"name": "get_schema", "description": "List every SQLite database, table, columns, row counts and sample rows. Call first.",
     "input_schema": {"type": "object", "properties": {}}},
    {"name": "get_request", "description": "Fetch the request row (as_of, budget, scope_id(s), metric rules, test prices...) for a case_id.",
     "input_schema": {"type": "object", "properties": {"case_id": {"type": "string"}}, "required": ["case_id"]}},
    {"name": "get_brief", "description": "Fetch the campaign brief (goal, audience, qualifying outcome, budget, deadline) by campaign_id.",
     "input_schema": {"type": "object", "properties": {"campaign_id": {"type": "string"}}, "required": ["campaign_id"]}},
    {"name": "query_db", "description": "Run a read-only SELECT against one SQLite db (e.g. delivery_report, outcome_reports, secondary_reports, ab_tests, ads, case_scopes, ad_limits, video_segment_metrics). Max 100 rows. Always filter by the case's scope and by publication/report date <= as_of.",
     "input_schema": {"type": "object", "properties": {"db": {"type": "string"}, "sql": {"type": "string"}}, "required": ["db", "sql"]}},
    {"name": "inspect_media", "description": "View an ad image, or frames of a video at given second offsets (from video start), to cite visual details/timestamps.",
     "input_schema": {"type": "object", "properties": {"path": {"type": "string"}, "timestamps": {"type": "array", "items": {"type": "number"}}}, "required": ["path"]}},
]


def dispatch(name, args):
    """Returns (content_for_model, text_for_grounding)."""
    if name == "get_schema":
        r = get_schema()
    elif name == "get_request":
        r = get_request(args["case_id"])
    elif name == "get_brief":
        r = get_brief(args["campaign_id"])
    elif name == "query_db":
        r = query_db(args["db"], args["sql"])
    elif name == "inspect_media":
        blocks = inspect_media(args["path"], args.get("timestamps"))
        return blocks, f"media:{args['path']} " + json.dumps(args.get("timestamps"))
    else:
        r = f"unknown tool {name}"
    return r, r
