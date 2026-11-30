"""Reviewed SQL files for Knowledge Studio: a CSV or JSON list of queries, or a single .sql file.

A CSV has one row per query with the columns `query`, `label` and `description` (the business question
the SQL answers) and an optional `ai_context` (guidance for agents that pick and explain the query).
Headers match case-insensitively; `sql` is accepted for `query` and `question` for `description`.
JSON takes the same keys as a list, or as `{"queries": [...]}`. A JSON record that has both a
`question` and a `description` keeps the description as the verified query's description.
"""
import csv
import io
import json

MAX_BYTES = 2_000_000
MAX_ROWS = 64
REQUIRED = ("query", "label", "description")
OPTIONAL = ("ai_context",)
ALIASES = {"sql": "query", "question": "description"}
TEXT = ("query", "label", "description", "connection", "dialect")
TEMPLATE = (
    "query,label,description,ai_context\n"
    '"SELECT LICENSE_NUMBER FROM dbo.PRODUCER_LICENSES WHERE LIC_JURIS_ID_C = \'GA\'",'
    'Georgia licenses,List the Georgia license numbers,Use for license lookups by state. GA is Georgia.\n'
)


def _key(header) -> str:
    return "_".join(str(header or "").strip().casefold().replace("-", " ").split())


def _canonical(raw: dict) -> dict:
    """Records keyed by canonical column. A filled column wins over an empty one under the same meaning."""
    out: dict = {}
    for header, value in raw.items():
        key = ALIASES.get(_key(header), _key(header))
        if key not in out or out[key] in (None, ""):
            out[key] = value
    return out


def _json_record(raw: dict) -> dict:
    keys = {_key(k): v for k, v in raw.items()}
    if keys.get("question") not in (None, "") and keys.get("description") not in (None, ""):
        rest = {k: v for k, v in raw.items() if _key(k) not in ("question", "description")}
        return {**_canonical(rest), "description": keys["question"], "_about": keys["description"]}
    return _canonical(raw)


def _text(record: dict, key: str) -> str:
    value = record.get(key)
    if value is None:
        return ""
    if key == "ai_context" and isinstance(value, dict):
        value = value.get("instructions") or ""
    if not isinstance(value, str):
        raise ValueError(f"{key} must be text")
    return value


def _item(record: dict, dialect: str, connection: str) -> dict:
    for key in TEXT:
        _text(record, key)
    item = {"question": _text(record, "description").strip(), "sql": _text(record, "query"),
            "label": _text(record, "label").strip(), "description": _text(record, "_about").strip(),
            "ai_context": _text(record, "ai_context").strip(),
            "connection": _text(record, "connection") or connection, "dialect": _text(record, "dialect") or dialect}
    item.update({k: record[k] for k in ("expected", "holdouts") if record.get(k) is not None})
    return item


def parse(filename: str, content: bytes, *, dialect: str, connection: str) -> list[dict]:
    """Import records from an uploaded file. Errors name what is missing."""
    if len(content) > MAX_BYTES:
        raise ValueError("Upload files of at most 2 MB")
    text = content.decode("utf-8-sig")
    ext = (filename or "").rpartition(".")[-1].lower()
    if ext == "sql":
        return [_item({"query": text}, dialect, connection)]
    if ext == "csv":
        reader = csv.DictReader(io.StringIO(text))
        headers = {ALIASES.get(_key(h), _key(h)) for h in reader.fieldnames or []}
        missing = [c for c in REQUIRED if c not in headers]
        if missing:
            raise ValueError(f"The CSV needs the column{'s' if len(missing) > 1 else ''} {', '.join(missing)}. "
                             f"Use the columns {', '.join(REQUIRED)} and optionally {', '.join(OPTIONAL)}.")
        records = [_canonical({k: v for k, v in row.items() if k is not None}) for row in reader]
    elif ext == "json":
        try:
            rows = json.loads(text)
        except json.JSONDecodeError as e:
            raise ValueError(f"The JSON file is not valid: {e.msg} at line {e.lineno}") from None
        if isinstance(rows, dict):
            rows = rows.get("queries", [rows])
        if not isinstance(rows, list) or any(not isinstance(r, dict) for r in rows):
            raise ValueError("Use a JSON list of query records")
        records = [_json_record(r) for r in rows]
    else:
        raise ValueError("Choose a CSV, JSON or SQL file")
    if not 1 <= len(records) <= MAX_ROWS:
        raise ValueError(f"Upload 1 to {MAX_ROWS} queries in one file")
    return [_item(record, dialect, connection) for record in records]
