"""A field of one dataset that reads a value from the one row of another dataset it belongs to.

With such a field a join whose key comes from two datasets is two relationships, each between two datasets:
the dataset between them carries the other's part of the key. Knowledge Studio lowers reviewed SQL this way
(`studio.modeling`), and the reference query extraction offers it as an option (`extract`). See "A join whose
key comes from two datasets" in the package guide.
"""
from __future__ import annotations

import re

from sqlglot import exp

from .model import field_column


def slug(text: str) -> str:
    words = re.sub(r"[^a-z0-9]+", "_", text.lower()).strip("_")
    if len(words) > 48:  # cut at a word boundary, not mid-word
        words = words[:49].rsplit("_", 1)[0] if "_" in words[:49] else words[:48]
    return words.strip("_") or "item"


def keyed(ds: dict, fields: list[str]) -> bool:
    """Whether `fields` are a declared key of the dataset: at most one of its rows holds given values of them."""
    return bool(fields) and any(set(fields) == set(key) for key in [ds["primary_key"], *ds["unique_keys"]] if key)


def looked_up(home: dict, parent: dict, pairs: list[tuple[str, str]], field: str) -> tuple[str, dict | None]:
    """A field of `home` that reads `field` of its `parent` row, the one matching `pairs` [(home field, parent
    field)]: its name, and the field to add, or None when `home` already has a field with this expression. The
    parent fields must be a declared key of the parent (`keyed`), so the subquery yields one value."""
    def named(ds: dict, name: str) -> dict:
        return next(f for f in ds["fields"] if f["name"] == name)

    def column(ds: dict, name: str, row: str) -> exp.Column:
        return exp.Column(this=exp.to_identifier(field_column(named(ds, name)), quoted=True), table=exp.to_identifier(row))

    read = named(parent, field)
    match = exp.and_(*[column(parent, theirs, "x").eq(column(home, mine, "t")) for mine, theirs in pairs])
    text = "(" + exp.select(column(parent, field, "x")).from_(exp.to_table(parent["source"]).as_("x")).where(match).sql() + ")"
    for f in home["fields"]:
        if any(v["dialect"].upper() == "ANSI_SQL" and v["expression"] == text
               for v in f["expression"].get("dialects") or []):
            return f["name"], None
    taken = {f["name"] for f in home["fields"]}
    base = slug(f"{parent['name']}_{field}")
    name, n = base, 2
    while name in taken:
        name, n = f"{base}_{n}", n + 1
    keys = ", ".join(named(parent, theirs)["label"] for _, theirs in pairs)
    return name, {k: v for k, v in {
        "name": name, "label": f"{parent['label']} › {read['label']}",
        "description": f"{read['label']} of the {parent['label']} row with the same {keys}.",
        # A correlated subquery is outside the portable Ossie subset, so it is a dialect variant.
        "expression": {"dialects": [{"dialect": "ANSI_SQL", "expression": text}]},
        "datatype": read.get("datatype"), "value_mapping": read.get("value_mapping")}.items() if v is not None}
