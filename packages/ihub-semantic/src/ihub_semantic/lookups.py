"""Lookup fields: a field of one dataset that reads a field of the one row another dataset holds for it.

A lookup names the relationships to follow and the field to read ({"via": [relationship, ...], "field": name}).
Each relationship is followed from the side that has at most one match (`Model.keeps_grain`), so the dataset
keeps one row per row. The compiler writes the joins (`compiler.source_tree`), and only for the lookups a query
uses. A lookup may read a calculated field or another lookup, and a relationship may match on a lookup field:
that is how a join whose key comes from several datasets stays one relationship between two of them. See
"Lookup fields" in the package guide.
"""
from __future__ import annotations

import re
from typing import NamedTuple

from . import expressions as ex
from .model import Model, field_column
from .models import MAX_LOOKUP_STEPS

MAX_STEPS = MAX_LOOKUP_STEPS
MAX_DEPTH = 6  # lookups read through other lookups (a key field or the field read) no deeper than this


class Broken(ValueError):
    """A lookup that cannot be followed. The message says why, for its author."""


class Step(NamedTuple):
    """One relationship of a lookup's path, seen from the dataset it leaves."""
    relationship: dict
    base: str  # the dataset it leaves
    other: str  # the dataset it reaches
    pairs: list[tuple[str, str]]  # (field of base, field of other)


def slug(text: str) -> str:
    words = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if len(words) > 48:  # cut at a word boundary, not mid-word
        words = words[:49].rsplit("_", 1)[0] if "_" in words[:49] else words[:48]
    return words.strip("_") or "item"


def calculated(fields: list[dict], expression: dict, like: dict, compared: str, read: list[str]) -> tuple[dict, bool]:
    """(field, whether it is new): the field among `fields` that holds `expression`, or a new calculated field
    for it. A join compares the value with `like` (a name, a label and perhaps a datatype), a field of the
    dataset labelled `compared`: the new field is named after it. `read` labels the fields it is calculated
    from. Such a field is what a lookup reads when a join's key is calculated from another table."""
    held = next((f for f in fields if ex.same(f.get("expression"), expression)), None)
    if held:
        return held, False
    base, n = slug(like["name"]), 2
    name = base
    while any(f["name"] == name for f in fields):
        name, n = f"{base}_{n}", n + 1
    label = like["label"]
    listed = read[0] if len(read) == 1 else ", ".join(read[:-1]) + " and " + read[-1] if read else "its row"
    return {k: v for k, v in {
        "name": name, "label": label, "expression": expression, "datatype": like.get("datatype"),
        "description": f"{label}, calculated from {listed} to match {compared} › {label}."}.items() if v is not None}, True


def keyed(ds: dict, fields: list[str]) -> bool:
    """Whether `fields` are a declared key of the dataset: at most one of its rows holds given values of them."""
    return bool(fields) and any(set(fields) == set(key) for key in [ds["primary_key"], *ds["unique_keys"]] if key)


def is_lookup(field: dict | None) -> bool:
    return bool((field or {}).get("lookup"))


def _label(model: Model, dataset: str) -> str:
    return (model.dataset(dataset) or {}).get("label") or dataset


def steps(model: Model, dataset: str, lookup: dict) -> list[Step]:
    """The lookup's path from `dataset`, or `Broken` at the first relationship that cannot be followed."""
    if len(lookup["via"]) > MAX_STEPS:
        raise Broken(f"A lookup follows at most {MAX_STEPS} relationships; this one names {len(lookup['via'])}")
    found, at = [], dataset
    for name in lookup["via"]:
        rel = model.relationship(name)
        if not rel:
            raise Broken(f"Unknown relationship '{name}'")
        if at not in (rel["from"], rel["to"]) or rel["from"] == rel["to"]:
            raise Broken(f"Relationship “{rel['label']}” does not start at {_label(model, at)}")
        other = rel["to"] if rel["from"] == at else rel["from"]
        if not model.dataset(other):
            raise Broken(f"Relationship “{rel['label']}” points to a missing dataset")
        if not model.keeps_grain(rel, at):
            raise Broken(f"“{rel['label']}” can match several {_label(model, other)} rows for one {_label(model, at)} "
                         f"row. A lookup needs a relationship that is many-to-one from {_label(model, at)}")
        found.append(Step(rel, at, other, model.join_pairs(rel, at)))
        at = other
    return found


def end(model: Model, dataset: str, lookup: dict) -> str | None:
    """The dataset the path reaches, read from the relationships alone, or None when one is missing or does not
    connect. Cardinality is not checked: this serves references, which exist for a lookup that is not valid yet."""
    at = dataset
    for name in lookup["via"]:
        rel = model.relationship(name)
        if not rel or at not in (rel["from"], rel["to"]):
            return None
        at = rel["to"] if rel["from"] == at else rel["from"]
    return at


def target(model: Model, dataset: str, lookup: dict) -> tuple[dict, dict]:
    """(dataset, field) the lookup reads, or `Broken`."""
    ds = model.dataset(steps(model, dataset, lookup)[-1].other)
    field = model.field(ds["name"], lookup["field"])
    if not field:
        raise Broken(f"Field '{lookup['field']}' is not in {ds['label']}")
    return ds, field


def uses(model: Model, dataset: str, lookup: dict) -> list[tuple[str, str]]:
    """(dataset, field) the lookup's value is read through: the fields each relationship matches, on both of
    its sides, and the field read."""
    path = steps(model, dataset, lookup)
    found = [pair for step in path for mine, theirs in step.pairs for pair in ((step.base, mine), (step.other, theirs))]
    return list(dict.fromkeys([*found, (path[-1].other, lookup["field"])]))


def problems(model: Model, dataset: str, field: dict) -> list[str]:
    """Why a lookup field cannot be read, each a sentence for its author. Empty when it can."""
    try:
        target(model, dataset, field["lookup"])
    except Broken as e:
        return [str(e)]
    start = (dataset, field["name"])

    def visit(at: tuple[str, str], depth: int, trail: tuple) -> str | None:
        body = model.field(*at)
        if not is_lookup(body):
            return None
        if depth > MAX_DEPTH:
            return f"It reads through more than {MAX_DEPTH} other lookup fields"
        try:
            needs = uses(model, at[0], body["lookup"])
        except Broken:
            return None  # reported on that field
        for need in needs:
            if need == start:
                via = " → ".join(f"{_label(model, d)} › {(model.field(d, f) or {}).get('label', f)}" for d, f in (*trail, at))
                return f"It depends on itself ({via}): a relationship it follows, or the field it reads, uses this field"
            if need not in trail and (found := visit(need, depth + 1, (*trail, at))):
                return found
        return None

    found = visit(start, 1, ())
    return [found] if found else []


def origin(model: Model, dataset: str, name: str) -> tuple[str, str] | None:
    """(source table, column) whose value the field shows unchanged, following lookups. None for a calculated
    field, or a lookup that cannot be followed."""
    for _ in range(MAX_DEPTH + 1):
        ds, field = model.dataset(dataset), model.field(dataset, name)
        if not ds or not field:
            return None
        if not is_lookup(field):
            column = field_column(field)
            return (ds["source"].split(".")[-1], column) if column else None
        try:
            read_ds, read = target(model, dataset, field["lookup"])
        except Broken:
            return None
        dataset, name = read_ds["name"], read["name"]
    return None


def find(home: dict, via: list[str], field: str) -> dict | None:
    """The field of `home` that already is this lookup."""
    wanted = {"via": list(via), "field": field}
    return next((f for f in home["fields"] if f.get("lookup") == wanted), None)


def make(model: Model, home: dict, via: list[str], field: str) -> tuple[str, dict | None]:
    """A lookup field of `home` that reads `field` along `via`: its name, and the field to add, or None when
    `home` already has this lookup. Its label, data type and value mapping come from the field it reads."""
    existing = find(home, via, field)
    if existing:
        return existing["name"], None
    parent, read = target(model, home["name"], {"via": list(via), "field": field})
    taken = {f["name"] for f in home["fields"]}
    base = slug(f"{parent['name']}_{field}")
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    return name, {k: v for k, v in {
        "name": name, "label": f"{parent['label']} › {read['label']}",
        "description": f"{read['label']} of the {parent['label']} row this row belongs to.",
        "lookup": {"via": list(via), "field": field},
        "datatype": read.get("datatype"), "value_mapping": read.get("value_mapping")}.items() if v is not None}


def reachable(model: Model, dataset: str, max_steps: int = MAX_STEPS) -> list[list[Step]]:
    """Every path a lookup of `dataset` can follow: up to `max_steps` relationships, each keeping one row, no
    dataset visited twice. Shortest first, then in the model's order."""
    found: list[list[Step]] = []
    frontier: list[list[Step]] = [[]]
    for _ in range(max_steps):
        grown = []
        for path in frontier:
            at = path[-1].other if path else dataset
            seen = {dataset, *(s.other for s in path)}
            for rel, other in model.relationships_of(at):
                if other in seen or not model.dataset(other) or not model.keeps_grain(rel, at):
                    continue
                grown.append([*path, Step(rel, at, other, model.join_pairs(rel, at))])
        found += grown
        frontier = grown
    return found
