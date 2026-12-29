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
from .models import API_VERSION, KIND_MODELS, KIND_YAML_NAMES, YAML_NAME_KINDS, element_id, normalize
from .upgrade import LEGACY_QUERY_KIND

V1 = "catalog/v1"
V1_KINDS = {"Domain": "domain", "Vocabulary": "vocabulary", "Dataset": "dataset", "ReferenceQuery": "reference_query",
            "Rule": "rule", "Concept": "concept", "VerifiedExample": "verified_example", "Convention": "convention"}
V1_KEYS = {"domain": {"id", "label", "description", "owners", "identifier_default", "example_questions"},
           "vocabulary": {"id", "label", "description", "values"},
           "dataset": {"id", "label", "domain", "description", "source", "row_meaning", "identity", "population",
                       "fields", "relationships", "settings"},
           "verified_example": {"id", "domain", "question", "expects", "origin", "note"},
           "convention": {"id", "domain", "text"}}


class Dumper(yaml.SafeDumper):
    pass



def _str_presenter(dumper, data):
    if "\n" in data:
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style="|")
    return dumper.represent_scalar("tag:yaml.org,2002:str", data)


Dumper.add_representer(str, _str_presenter)


def _compact(kind: str, body: dict) -> dict:
    """Drop defaults so files only contain what an author decided."""
    return KIND_MODELS[kind].model_validate(body).model_dump(mode="json", exclude_defaults=True, by_alias=True)


def element_doc(kind: str, body: dict) -> dict:
    """The file form of an object: the envelope, then the object with defaults left out."""
    return {"apiVersion": API_VERSION, "kind": KIND_YAML_NAMES[kind], **_compact(kind, body)}


def to_yaml(kind: str, body: dict) -> str:
    return yaml.dump(element_doc(kind, body), Dumper=Dumper, sort_keys=False, allow_unicode=True, width=110)


def to_json(kind: str, body: dict) -> str:
    return json.dumps(element_doc(kind, body), indent=2)


SQL_FILE = re.compile(r"^(\.\./|\./)?sql/[\w\-./]+\.sql$")


def _sql_slots(kind: str, doc: dict) -> list[tuple[dict, str, str]]:
    """(container, key, suggested file stem) for every place a document can hold long SQL."""
    slots = []
    name = str(doc.get("name") or doc.get("id") or "")
    if kind == LEGACY_QUERY_KIND and isinstance(doc.get("source"), str):
        slots.append((doc, "source", name))
    if kind in ("dataset", LEGACY_QUERY_KIND):
        holders = [(f.get("expression") if isinstance(f, dict) else None, f"{name}.{f.get('name', '') if isinstance(f, dict) else ''}")
                   for f in doc.get("fields") or []]
        if kind == "dataset":
            holders.append((doc.get("filter"), f"{name}.filter"))
        for expression, stem in holders:
            if not isinstance(expression, dict):
                continue
            slots.append((expression, "sql", stem))
            for v in expression.get("dialects") or []:
                if isinstance(v, dict):
                    slots.append((v, "expression", f"{stem}.{str(v.get('dialect', '')).lower()}"))
    elif kind == "verified_query":
        slots.append((doc, "sql", name))
    return slots


def externalize_sql(kind: str, doc: dict) -> tuple[dict, dict[str, str]]:
    """Move multi-line SQL out of a document into sql/<name>.sql files; short expressions stay inline."""
    doc = copy.deepcopy(doc)
    files = {}
    for holder, key, stem in _sql_slots(kind, doc):
        sql = holder.get(key)
        if isinstance(sql, str) and "\n" in sql.strip():
            files[f"sql/{stem}.sql"] = sql if kind == "verified_query" else sql.rstrip("\n") + "\n"
            holder[key] = f"../sql/{stem}.sql"
    return doc, files


def resolve_sql_files(kind: str, doc: dict, sql_files: dict[str, str] | None, filename: str) -> list[dict]:
    """Replace `../sql/x.sql` references with the file's text. Returns errors for missing files.

    A reference is resolved against the directory of the document that names it, so `../sql/x.sql` in
    `catalog/producer_licensing/datasets/x.yaml` reads `catalog/producer_licensing/sql/x.sql`.
    """
    errors = []
    for holder, key, _ in _sql_slots(kind, doc):
        sql = holder.get(key)
        if not isinstance(sql, str) or not SQL_FILE.match(sql.strip()):
            continue
        name = posixpath.normpath(posixpath.join(posixpath.dirname(filename), sql.strip()))
        text = (sql_files or {}).get(name)
        if text is None:
            name = posixpath.normpath(sql.strip()).lstrip("./")
            text = (sql_files or {}).get(name)
        if text is None:
            errors.append({"file": filename, "path": key, "message":
                           f"SQL file {name} is referenced but was not uploaded; upload a zip that includes it "
                           f"or inline the SQL"})
        else:
            holder[key] = text if kind == "verified_query" else text.rstrip("\n")
    return errors


class ParseIssue(Exception):
    def __init__(self, errors: list[dict]):
        super().__init__("; ".join(e["message"] for e in errors))
        self.errors = errors


def _resolve_v1_sql(value, sql_files, filename, errors):
    if isinstance(value, dict):
        return {k: _resolve_v1_sql(v, sql_files, filename, errors) for k, v in value.items()}
    if isinstance(value, list):
        return [_resolve_v1_sql(v, sql_files, filename, errors) for v in value]
    if isinstance(value, str) and SQL_FILE.match(value.strip()):
        name = posixpath.normpath(posixpath.join(posixpath.dirname(filename), value.strip()))
        text = (sql_files or {}).get(name, (sql_files or {}).get(posixpath.normpath(value.strip()).lstrip("./")))
        if text is None:
            errors.append({"file": filename, "message": f"SQL file {name} is referenced but was not uploaded"})
            return value
        return text.rstrip("\n")
    return value


def _upgrade_v1(v1_docs: list[tuple[int, str, dict]], filename: str, errors: list[dict]) -> list[dict]:
    """catalog/v1 documents are upgraded together, because one v1 dataset becomes several v2 objects."""
    from .upgrade import upgrade

    bundle: dict[str, dict[str, dict]] = {}
    for _, kind, body in v1_docs:
        bundle.setdefault(kind, {})[body["id"]] = body
    try:
        upgraded, _, _ = upgrade(bundle)
    except (ValidationError, KeyError, TypeError, ValueError) as e:
        errors.append({"file": filename, "message": f"Cannot upgrade catalog/v1 documents: {e}"})
        return []
    return [{"kind": kind, "id": eid, "body": body, "file": filename}
            for kind, items in upgraded.items() for eid, body in items.items()]


def parse_documents(text: str, filename: str = "input", sql_files: dict[str, str] | None = None) -> list[dict]:
    """Returns [{kind, id, body | None (deleted), file}]. Raises ParseIssue with line-aware errors.

    catalog/v1 documents are accepted and upgraded to the current format."""
    errors = []
    out = []
    v1_docs: list[tuple[int, str, dict]] = []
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
        if api_version == V1:
            kind_name = d.pop("kind", None)
            if kind_name not in V1_KINDS or d.pop("deleted", False) or "id" not in d:
                errors.append({"file": filename, "doc": n, "message":
                               f"catalog/v1 {kind_name or 'document'} cannot be read; export it again as {API_VERSION}"})
                continue
            unknown = sorted(set(d) - V1_KEYS.get(V1_KINDS[kind_name], set(d)))
            if unknown:
                errors.append({"file": filename, "doc": n, "line": _line_of(text, (unknown[0],)),
                               "message": f"{', '.join(unknown)}: extra inputs are not permitted"})
                continue
            v1_docs.append((n, V1_KINDS[kind_name], _resolve_v1_sql(d, sql_files, filename, errors)))
            continue
        if api_version is not None and api_version != API_VERSION:
            errors.append({"file": filename, "doc": n, "line": _line_of(text, ("apiVersion",)),
                           "message": f"Unsupported apiVersion '{api_version}' (expected {API_VERSION})"})
            continue
        kind_name = d.pop("kind", None)
        kind = YAML_NAME_KINDS.get(kind_name)
        if kind_name == "BaseQuery":
            out += _base_query_document(d, filename, n, sql_files, errors)
            continue
        if not kind:
            errors.append({"file": filename, "doc": n,
                           "message": f"Unknown or missing kind '{kind_name}' (expected one of {', '.join(YAML_NAME_KINDS)})"})
            continue
        if d.pop("deleted", False):
            out.append({"kind": kind, "id": d.get("name", d.get("id")), "body": None, "file": filename})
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
        out.append({"kind": kind, "id": element_id(body), "body": body, "file": filename})
    if v1_docs and not errors:
        out += _upgrade_v1(v1_docs, filename, errors)
    if errors:
        raise ParseIssue(errors)
    return out


def _base_query_document(d: dict, filename: str, n: int, sql_files, errors: list[dict]) -> list[dict]:
    """A BaseQuery document written by an earlier version: a dataset when its SELECT reads one table."""
    from .upgrade import dataset_from_select

    if d.pop("deleted", False):
        return [{"kind": "dataset", "id": d.get("name"), "body": None, "file": filename}]
    d = copy.deepcopy(d)
    missing = resolve_sql_files(LEGACY_QUERY_KIND, d, sql_files, filename)
    if missing:
        errors += [{**m, "doc": n} for m in missing]
        return []
    body, reason, _ = dataset_from_select(d)
    if body is None:
        errors.append({"file": filename, "doc": n, "message":
                       f"Base query {d.get('name')} cannot become a dataset ({reason}). A dataset reads one table or "
                       "view; save the SQL as a verified query."})
        return []
    return [{"kind": "dataset", "id": element_id(body), "body": body, "file": filename}]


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
