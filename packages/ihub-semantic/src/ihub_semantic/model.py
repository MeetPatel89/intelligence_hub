"""In-memory snapshot of a catalog (published or draft) with lookup helpers."""

from __future__ import annotations

import copy

from .models import KIND_MODELS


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

    def datasets(self, domain: str | None = None) -> list[dict]:
        return [d for d in self.all("dataset") if domain is None or d["domain"] == domain]

    def dataset(self, id: str) -> dict | None:
        return self.get("dataset", id)

    def vocab(self, id: str | None) -> dict | None:
        return self.get("vocabulary", id) if id else None

    def field(self, ds_id: str, field_id: str) -> dict | None:
        ds = self.dataset(ds_id)
        if not ds:
            return None
        return next((f for f in ds["fields"] if f["id"] == field_id), None)

    def relationship(self, ds_id: str, rel_id: str) -> dict | None:
        ds = self.dataset(ds_id)
        if not ds:
            return None
        return next((r for r in ds["relationships"] if r["id"] == rel_id), None)

    def expected_refs(self, expects: dict):
        """Yield each field or relationship used by a verified example and the spec that refers to it."""
        base = expects["dataset"]
        for op in expects.get("operations", []):
            (kind, spec), = op.items()
            if kind == "filter":
                yield base, "fields", spec, "field"
            elif "relationship" in spec:
                yield base, "relationships", spec, "relationship"
                rel = self.relationship(base, spec["relationship"])
                if rel:
                    for f in spec.get("filters", []):
                        yield rel["to"], "fields", f, "field"

    def relationships_between(self, a: str, b: str) -> list[tuple[str, dict, bool]]:
        """(owner dataset id, relationship, reversed) for relationships linking a and b in either direction."""
        out = []
        for owner, other, rev in ((a, b, False), (b, a, True)):
            ds = self.dataset(owner)
            for r in (ds or {}).get("relationships", []):
                if r["to"] == other:
                    out.append((owner, r, rev))
        return out

    def dataset_for_table(self, table: str, domain: str | None = None) -> dict | None:
        """The dataset bound to a source table. Bindings are domain-scoped, so pass the domain
        to ignore datasets that other domains publish over the same table."""
        t = table.lower()
        return next(
            (d for d in self.datasets(domain) if (d["source"].get("table") or "").lower() == t), None
        )

    def default_domain(self) -> str | None:
        doms = self.all("domain")
        return doms[0]["id"] if doms else None

    def to_json(self) -> dict:
        return {"version": self.version, "elements": self.elements}
