"""In-memory snapshot of a catalog (published or draft) with lookup helpers.

A dataset is the only row source: it reads one table or view, with fields, an optional filter and
optionally distinct rows. Queries over several tables stay in verified queries.
"""

from __future__ import annotations

import copy
from functools import lru_cache

from sqlglot import exp

from . import expressions as ex
from .models import KIND_MODELS


@lru_cache(maxsize=4096)
def _bare_column(text: str) -> str | None:
    try:
        node = ex.parse(text)
    except ex.ExpressionError:
        return None
    return node.name if isinstance(node, exp.Column) and not node.table else None


def field_column(field: dict | None) -> str | None:
    """The source column a field reads unchanged, or None for a calculated field."""
    expression = (field or {}).get("expression") or {}
    return _bare_column(expression["sql"]) if expression.get("sql") else None


def value_groups(mapping: dict | None) -> dict[str, list]:
    """{label: [stored codes]} in first-seen order. A label stands for every code that carries it."""
    out: dict[str, list] = {}
    for v in (mapping or {}).get("values", []):
        out.setdefault(v["label"], []).append(v["value"])
    return out


def is_raw(ds: dict) -> bool:
    """True when the dataset reads every row of its table as is (no filter, no distinct rows)."""
    return not ds.get("filter") and not ds.get("distinct")


class Model:
    def __init__(self, elements: dict[str, dict[str, dict]] | None = None, version: int | None = None):
        self.elements = {k: {} for k in KIND_MODELS}
        for kind, items in (elements or {}).items():
            self.elements.setdefault(kind, {}).update(items)
        self.version = version

    def copy(self) -> "Model":
        return Model(copy.deepcopy(self.elements), self.version)

    def get(self, kind: str, id: str) -> dict | None:
        return self.elements.get(kind, {}).get(id)

    def put(self, kind: str, id: str, body: dict | None) -> None:
        if body is None:
            self.elements[kind].pop(id, None)
        else:
            self.elements[kind][id] = body

    def all(self, kind: str) -> list[dict]:
        return list(self.elements.get(kind, {}).values())

    # ------------------------------------------------------------ datasets

    def datasets(self, domain: str | None = None) -> list[dict]:
        """Every dataset, optionally limited to one domain."""
        return [d for d in self.all("dataset") if domain is None or d["domain"] == domain]

    def dataset(self, name: str | None) -> dict | None:
        return self.get("dataset", name) if name else None

    def ref(self, name: str) -> str:
        return f"dataset:{name}"

    def field_ref(self, ds_name: str, field_name: str) -> str:
        return f"{self.ref(ds_name)}/fields/{field_name}"

    def field(self, ds_name: str, field_name: str) -> dict | None:
        ds = self.dataset(ds_name)
        if not ds:
            return None
        return next((f for f in ds["fields"] if f["name"] == field_name), None)

    def dataset_for_table(self, table: str, domain: str | None = None, *, raw: bool = False) -> dict | None:
        """The dataset bound to a source table. Bindings are domain-scoped, so pass the domain
        to ignore datasets that other domains publish over the same table.

        A raw binding reads every row of the table: no dataset filter and no distinct rows. It is
        preferred; `raw=True` returns only a raw binding."""
        t = table.lower().split(".")[-1]
        bound = [d for d in self.datasets(domain) if d["source"].lower().split(".")[-1] == t]
        plain = [d for d in bound if is_raw(d)]
        return next(iter(plain if raw else plain + bound), None)

    # ------------------------------------------------------------ value mappings

    def value_mapping(self, name: str | None) -> dict | None:
        return self.get("value_mapping", name) if name else None

    def field_mapping(self, ds_name: str, field_name: str) -> dict | None:
        return self.value_mapping((self.field(ds_name, field_name) or {}).get("value_mapping"))

    # ------------------------------------------------------------ relationships

    def relationship(self, name: str) -> dict | None:
        return self.get("relationship", name)

    def relationships(self, domain: str | None = None) -> list[dict]:
        return [r for r in self.all("relationship") if domain is None or r["domain"] == domain]

    def relationships_of(self, ds_name: str) -> list[tuple[dict, str]]:
        """(relationship, other dataset) for every relationship that touches a dataset."""
        out = []
        for r in self.all("relationship"):
            if r["from"] == ds_name:
                out.append((r, r["to"]))
            elif r["to"] == ds_name:
                out.append((r, r["from"]))
        return out

    def relationships_between(self, a: str, b: str) -> list[dict]:
        return [r for r in self.all("relationship") if {r["from"], r["to"]} == {a, b}]

    @staticmethod
    def join_pairs(rel: dict, base: str) -> list[tuple[str, str]]:
        """[(field of base, field of the other side)] for a relationship seen from `base`."""
        pairs = list(zip(rel["from_columns"], rel["to_columns"]))
        return pairs if rel["from"] == base else [(b, a) for a, b in pairs]

    @staticmethod
    def join_signature(rel: dict) -> tuple[str, str, frozenset]:
        """The two datasets and the fields a relationship matches, the same whichever side is `from`."""
        a, b, pairs = rel["from"], rel["to"], list(zip(rel["from_columns"], rel["to_columns"]))
        if b < a:
            a, b, pairs = b, a, [(y, x) for x, y in pairs]
        return a, b, frozenset(pairs)

    def relationship_joining(self, a: str, b: str, pairs: list[tuple[str, str]], *, exclude: str | None = None) -> dict | None:
        """The relationship that matches field pairs [(field of a, field of b)], whichever side it calls `from`."""
        wanted = self.join_signature({"from": a, "to": b, "from_columns": [x for x, _ in pairs],
                                      "to_columns": [y for _, y in pairs]})
        return next((r for r in self.all("relationship")
                     if r["name"] != exclude and self.join_signature(r) == wanted), None)

    @staticmethod
    def keeps_grain(rel: dict, base: str) -> bool:
        """Whether adding the other side's columns keeps one row per base row."""
        if rel["cardinality"] == "one_to_one":
            return True
        return rel["cardinality"] == "many_to_one" and rel["from"] == base

    # ------------------------------------------------------------ tests

    def expected_refs(self, expects: dict):
        """Yield (ref, spec) for each field or relationship a test's expected operations use."""
        base = expects["dataset"]
        for op in expects.get("operations", []):
            (kind, spec), = op.items()
            if kind == "filter":
                yield self.field_ref(base, spec["field"]), spec
                continue
            yield f"relationship:{spec['relationship']}", spec
            rel = self.relationship(spec["relationship"])
            if rel:
                other = rel["to"] if rel["from"] == base else rel["from"]
                for f in spec.get("where", []):
                    yield self.field_ref(other, f["field"]), f

    def default_domain(self) -> str | None:
        doms = self.all("domain")
        return doms[0]["name"] if doms else None

    def to_json(self) -> dict:
        return {"version": self.version, "elements": self.elements}
