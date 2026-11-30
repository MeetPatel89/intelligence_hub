"""YAML/JSON projection of the model and parsing of uploaded files into element bodies."""

from __future__ import annotations

import copy
import io
import json
import posixpath
import re
import zipfile

import yaml
from pydantic import ValidationError

from .model import Model
from .models import KIND_MODELS, KIND_YAML_NAMES, YAML_NAME_KINDS, normalize


API_VERSION = "catalog/v1"


class Dumper(yaml.SafeDumper):
    pass



def _str_presenter(dumper, data):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


Dumper.add_representer(str, _str_presenter)


def _compact(kind: str, body: dict) -> dict:
    """Drop defaults so files only contain what an author decided."""
    if kind == "rule" or (kind == "reference_query" and body.get("definition")):
        return normalize(kind, body)  # Include nested contract discriminators.
    return KIND_MODELS[kind].model_validate(body).model_dump(mode="json", exclude_defaults=True)


def element_doc(kind: str, body: dict) -> dict:
    return {"apiVersion": API_VERSION, "kind": KIND_YAML_NAMES[kind], **_compact(kind, body)}


def to_yaml(kind: str, body: dict) -> str:
    return yaml.dump(element_doc(kind, body), Dumper=Dumper, sort_keys=False, allow_unicode=True, width=110)


def to_json(kind: str, body: dict) -> str:
    return json.dumps(element_doc(kind, body), indent=2)


SQL_FILE = re.compile(r"^(\.\./|\./)?sql/[\w\-./]+\.sql$")


def _sql_slots(kind: str, doc: dict) -> list[tuple[dict, str]]:
    """(container, suggested file stem) for every place a document can hold SQL."""
    slots = []
    if kind == "dataset":
        if isinstance(doc.get("source"), dict):
            slots.append((doc["source"], doc.get("id", "")))
        for f in doc.get("fields") or []:
            if isinstance(f, dict) and isinstance(f.get("calculated"), dict):
                slots.append((f["calculated"], f"{doc.get('id', '')}.{f.get('id', '')}"))
    elif kind == "reference_query":
        slots.append((doc, doc.get("id", "")))
    return slots


def externalize_sql(kind: str, doc: dict) -> tuple[dict, dict[str, str]]:
    """Move multi-line SQL out of a document into sql/<name>.sql files; short expressions stay inline."""
    doc = copy.deepcopy(doc)
    files = {}
    for holder, stem in _sql_slots(kind, doc):
        sql = holder.get("sql")
        if isinstance(sql, str) and "\n" in sql.strip():
            files[f"sql/{stem}.sql"] = sql if doc.get("definition") else sql.rstrip("\n") + "\n"
            holder["sql"] = f"../sql/{stem}.sql"
    return doc, files


def resolve_sql_files(kind: str, doc: dict, sql_files: dict[str, str] | None, filename: str) -> list[dict]:
    """Replace `sql: ../sql/x.sql` references with the file's text. Returns errors for missing files.

    A reference is resolved against the directory of the document that names it, so `../sql/x.sql` in
    `catalog/producer_licensing/datasets/x.yaml` reads `catalog/producer_licensing/sql/x.sql`.
    """
    errors = []
    for holder, _ in _sql_slots(kind, doc):
        sql = holder.get("sql")
        if not isinstance(sql, str) or not SQL_FILE.match(sql.strip()):
            continue
        name = posixpath.normpath(posixpath.join(posixpath.dirname(filename), sql.strip()))
        text = (sql_files or {}).get(name)
        if text is None:
            name = posixpath.normpath(sql.strip()).lstrip("./")
            text = (sql_files or {}).get(name)
        if text is None:
            errors.append({"file": filename, "path": "sql", "message":
                           f"SQL file {name} is referenced but was not uploaded; upload a zip that includes it "
                           f"or inline the SQL"})
        else:
            holder["sql"] = text if doc.get("definition") else text.rstrip("\n")
    return errors


class ParseIssue(Exception):
    def __init__(self, errors: list[dict]):
        super().__init__("; ".join(e["message"] for e in errors))
        self.errors = errors


def parse_documents(text: str, filename: str = "input", sql_files: dict[str, str] | None = None) -> list[dict]:
    """Returns [{kind, id, body | None (deleted)}]. Raises ParseIssue with line-aware errors."""
    errors = []
    out = []
    try:
        if filename.endswith(".json"):
            raw = json.loads(text)
            docs = raw if isinstance(raw, list) else [raw]
        else:
            docs = [d for d in yaml.safe_load_all(text) if d is not None]
    except (yaml.YAMLError, json.JSONDecodeError) as e:
        mark = getattr(e, "problem_mark", None)
        line = mark.line + 1 if mark else getattr(e, "lineno", None)
        raise ParseIssue([{"file": filename, "line": line, "message": f"Cannot parse: {getattr(e, 'problem', e)}"}])
    for n, d in enumerate(docs):
        if not isinstance(d, dict):
            errors.append({"file": filename, "doc": n, "message": "Each document must be a mapping"})
            continue
        d = dict(d)
        api_version = d.pop("apiVersion", None)
        d.pop("_meta", None)
        if api_version is not None and api_version != API_VERSION:
            errors.append({"file": filename, "doc": n, "line": _line_of(text, ("apiVersion",)),
                           "message": f"Unsupported apiVersion '{api_version}' (expected {API_VERSION})"})
            continue
        kind_name = d.pop("kind", None)
        kind = YAML_NAME_KINDS.get(kind_name)
        if not kind:
            errors.append({"file": filename, "doc": n,
                           "message": f"Unknown or missing kind '{kind_name}' (expected one of {', '.join(YAML_NAME_KINDS)})"})
            continue
        if d.pop("deleted", False):
            out.append({"kind": kind, "id": d.get("id"), "body": None, "file": filename})
            continue
        d = copy.deepcopy(d)
        missing = resolve_sql_files(kind, d, sql_files, filename)
        if missing:
            errors += [{**m, "doc": n} for m in missing]
            continue
        try:
            body = normalize(kind, d)
        except ValidationError as e:
            for err in e.errors():
                loc = ".".join(str(x) for x in err["loc"])
                errors.append({"file": filename, "doc": n, "path": loc, "kind": kind,
                               "line": _line_of(text, err["loc"]), "message": f"{loc}: {err['msg']}"})
            continue
        out.append({"kind": kind, "id": body["id"], "body": body, "file": filename})
    if errors:
        raise ParseIssue(errors)
    return out


def _line_of(text: str, loc: tuple) -> int | None:
    """Best-effort line of a validation error: the last key of the path that appears in the text."""
    for key in reversed([str(x) for x in loc if isinstance(x, str)]):
        for n, line in enumerate(text.splitlines(), start=1):
            if re.match(rf"\s*-?\s*\"?{re.escape(key)}\"?\s*:", line):
                return n
    return None


def export_zip(model: Model) -> bytes:
    """The catalog directory layout (see files.py) under catalog/ in a zip."""
    from .files import tree

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for rel, text in tree(model).items():
            z.writestr(f"catalog/{rel}", text)
    return buf.getvalue()


def read_upload(filename: str, data: bytes) -> tuple[list[tuple[str, str]], dict[str, str]]:
    """Expand a zip or single file into (name, text) pairs of YAML/JSON files plus {path: SQL text}."""
    if filename.endswith(".zip"):
        docs, sql_files = [], {}
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            for n in z.namelist():
                if n.endswith(".sql") and "sql/" in n:
                    sql_files[posixpath.normpath(n)] = z.read(n).decode("utf-8")
                elif n.endswith((".yaml", ".yml", ".json")) and not n.endswith("catalog.yaml"):
                    docs.append((n, z.read(n).decode("utf-8")))
        return docs, sql_files
    return [(filename, data.decode("utf-8"))], {}
