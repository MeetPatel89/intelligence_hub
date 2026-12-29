"""A catalog as a directory of files, so semantic objects can be reviewed in git and checked in CI.

Layout (one YAML document per object; long SQL is kept in .sql files next to it)::

    catalog.yaml                       # kind: Catalog, the version the files were exported from
    <domain>/domain.yaml
    <domain>/<folder>/<name>.yaml      # e.g. producer_licensing/datasets/licenses.yaml
    <domain>/sql/<name>.sql
    _shared/<folder>/<name>.yaml       # objects that belong to no domain

The SQLite catalog stays the system of record. Applying a directory creates proposals in a change set,
which then goes through the same review and publish steps as an edit made in the UI.
"""

from __future__ import annotations

from pathlib import Path, PurePosixPath

import yaml

from . import store
from .diff import diff
from .model import Model
from .models import KIND_FOLDERS
from .yaml_io import API_VERSION, Dumper, ParseIssue, element_doc, externalize_sql, parse_documents

SHARED = "_shared"
CATALOG_FILE = "catalog.yaml"


def _dump(doc: dict) -> str:
    return yaml.dump(doc, Dumper=Dumper, sort_keys=False, allow_unicode=True, width=110)


def object_path(kind: str, element_id: str, body: dict) -> str:
    if kind == "domain":
        return f"{element_id}/domain.yaml"
    return f"{body.get('domain') or SHARED}/{KIND_FOLDERS[kind]}/{element_id}.yaml"


def tree(model: Model) -> dict[str, str]:
    """{relative path: text} for every object in the model. The same model always gives the same text."""
    files = {CATALOG_FILE: _dump({"apiVersion": API_VERSION, "kind": "Catalog",
                                  "_meta": {"base_version": model.version}})}
    for kind in KIND_FOLDERS:
        for eid, body in sorted(model.elements.get(kind, {}).items()):
            path = object_path(kind, eid, body)
            doc, sql_files = externalize_sql(kind, element_doc(kind, body))
            files[path] = _dump(doc)
            folder = PurePosixPath(path).parent.parent
            for name, sql in sql_files.items():
                files[str(folder / name)] = sql
    return dict(sorted(files.items()))


def write_tree(model: Model, root: Path, prune: bool = False) -> dict[str, list[str]]:
    """Write the model under root. Unchanged files are left alone; with prune, stale files are removed."""
    root = Path(root)
    wanted = tree(model)
    out: dict[str, list[str]] = {"written": [], "unchanged": [], "removed": []}
    for rel, text in wanted.items():
        path = root / rel
        if path.exists() and path.read_text(encoding="utf-8") == text:
            out["unchanged"].append(rel)
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        out["written"].append(rel)
    if prune and root.exists():
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            if path.is_file() and path.suffix in (".yaml", ".yml", ".json", ".sql") and rel not in wanted:
                path.unlink()
                out["removed"].append(rel)
    return out


def read_files(files: dict[str, str]) -> list[dict]:
    """Parse {path: text} into [{kind, id, body | None}]. Raises ParseIssue listing every file's errors."""
    sql_files = {p: t for p, t in files.items() if p.endswith(".sql")}
    docs, errors = [], []
    for path, text in sorted(files.items()):
        if not path.endswith((".yaml", ".yml", ".json")) or PurePosixPath(path).name == CATALOG_FILE:
            continue
        try:
            docs += parse_documents(text, path, sql_files)
        except ParseIssue as e:
            errors += e.errors
    if errors:
        raise ParseIssue(errors)
    seen: dict[tuple[str, str], str] = {}
    for d in docs:
        key = (d["kind"], d["id"])
        if key in seen:
            errors.append({"file": d.get("file", ""), "message": f"{d['kind']} {d['id']} is defined twice"})
        seen[key] = d.get("file", "")
    if errors:
        raise ParseIssue(errors)
    return docs


def read_tree(root: Path) -> list[dict]:
    root = Path(root)
    if not root.is_dir():
        raise ParseIssue([{"file": str(root), "message": "Catalog directory does not exist"}])
    files = {p.relative_to(root).as_posix(): p.read_text(encoding="utf-8")
             for p in root.rglob("*") if p.is_file() and p.suffix in (".yaml", ".yml", ".json", ".sql")}
    return read_files(files)


def model_from(docs: list[dict], version: int | None = None) -> Model:
    model = Model(version=version)
    for d in docs:
        if d["body"] is not None:
            model.put(d["kind"], d["id"], d["body"])
    return model


def plan_apply(docs: list[dict], model: Model, prune: bool = False) -> list[dict]:
    """What applying these documents would change: [{kind, id, action, changes}], unchanged ones omitted."""
    out = []
    named = set()
    for d in docs:
        named.add((d["kind"], d["id"]))
        current = model.get(d["kind"], d["id"])
        if d["body"] is None:
            if current is not None:
                out.append({"kind": d["kind"], "id": d["id"], "action": "delete", "changes": []})
            continue
        changes = diff(current, d["body"])
        if changes:
            out.append({"kind": d["kind"], "id": d["id"], "action": "create" if current is None else "update",
                        "changes": changes})
    if prune:
        for kind, items in model.elements.items():
            for eid in sorted(items):
                if (kind, eid) not in named:
                    out.append({"kind": kind, "id": eid, "action": "delete", "changes": []})
    return out


def propose(docs: list[dict], cs_id: str, author: str, channel: str,
            base_model: Model | None = None) -> tuple[list[dict], list[dict]]:
    """Three-way merge of each document onto the change set's draft. Returns (proposals, conflicts)."""
    created, conflicts = [], []
    for d in docs:
        kwargs = dict(after=d["body"], channel=channel, author=author)
        if base_model is not None:
            kwargs |= dict(base=base_model.get(d["kind"], d["id"]), use_base=True)
        p, conf = store.merge_proposal(cs_id, d["kind"], d["id"], **kwargs)
        if p:
            created.append(p)
        conflicts += conf
    return created, conflicts


def apply(root: Path, author: str, cs_id: str | None = None, title: str | None = None,
          prune: bool = False) -> dict:
    """Turn a catalog directory into proposals in a change set. Nothing is published."""
    docs = read_tree(root)
    model = store.get_model(cs_id)
    planned = plan_apply(docs, model, prune)
    if not planned:
        return {"change_set_id": cs_id, "proposals": [], "conflicts": [], "planned": []}
    cs_id = cs_id or store.create_change_set(title or f"Apply {Path(root).name}", author)["id"]
    deletes = [{"kind": p["kind"], "id": p["id"], "body": None} for p in planned
               if p["action"] == "delete" and (p["kind"], p["id"]) not in {(d["kind"], d["id"]) for d in docs}]
    created, conflicts = propose(docs + deletes, cs_id, author, "files")
    return {"change_set_id": cs_id, "proposals": created, "conflicts": conflicts, "planned": planned}
