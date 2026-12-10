"""The catalog model as the pages read it: an index of every element, whole elements on request, and search.

A response that carried the whole model grew with every field (docs/scale.md, D-9). `index` lists each element
with what lists, links and labels need, and leaves out the two parts that have no bound per element: a dataset's
fields and a value mapping's values. `element` returns one element whole, with what is certified and drafted
inside it. `cards` gives the Model view the few fields each card shows, and `search` finds elements, fields and
values by what people call them, so no page holds every field to look through.
"""

from __future__ import annotations

from ihub_semantic import refs, store
from ihub_semantic.model import field_column, value_groups

# The part of each kind the index leaves to `element`, and the count the index gives in its place.
LEFT_OUT = {"dataset": ("fields", "field_count"), "value_mapping": ("values", "value_count")}
FIRST_VALUES = 4
CARD_FIELDS = 12
SEARCH_LIMIT, SEARCH_MAX = 10, 50
SEARCH_KINDS = ("dataset", "field", "relationship", "value")


def _summary(kind: str, body: dict) -> dict:
    """What the index says about an element in place of the part it leaves out."""
    part, count = LEFT_OUT[kind]
    out = {count: len(body.get(part) or []), "digest": refs.digest(body)}
    if kind == "dataset":
        out["value_mappings"] = sorted({f["value_mapping"] for f in body["fields"] if f.get("value_mapping")})
    else:
        out["first_values"] = [{"value": v["value"], "label": v["label"]} for v in body["values"][:FIRST_VALUES]]
    return out


def index(cs_id: str | None) -> dict:
    """Every element of the published model, or of a change set's draft, without datasets' fields and value
    mappings' values. `summary` has their counts and a digest of each whole body, `drafted` the elements that
    differ from the published model, and `certifications` each element's state (a dataset's with its `parts`).
    What is nested in an element comes with `element`."""
    model, conflicts = store.draft_model(cs_id)
    published = store.published_model() if cs_id else model
    elements, summary = {}, {}
    for kind, items in model.elements.items():
        left = LEFT_OUT.get(kind)
        if left:
            elements[kind] = {eid: {k: v for k, v in body.items() if k != left[0]} for eid, body in items.items()}
            summary[kind] = {eid: _summary(kind, body) for eid, body in items.items()}
        else:
            elements[kind] = items
    drafted = [refs.make(kind, eid) for kind, items in model.elements.items() for eid, body in items.items()
               if published.get(kind, eid) != body] if cs_id else []
    certified = store.certification_status(published)
    return {"version": model.version, "elements": elements, "summary": summary, "cs_id": cs_id,
            "draft_revision": refs.digest(model.elements), "published_version": published.version,
            "certifications": {ref: status for ref, status in certified.items() if "/" not in ref},
            "drafted": sorted(drafted), "conflicts": conflicts}


def element(cs_id: str | None, kind: str, eid: str) -> dict | None:
    """One element whole, with the certification state of it and of what is nested in it, and the references in
    it that differ from the published model. None when the model has no such element."""
    model = store.get_model(cs_id)
    body = model.get(kind, eid)
    if body is None:
        return None
    published = store.published_model() if cs_id else model
    ref = refs.make(kind, eid)
    nested = [ref] + ([refs.make(kind, eid, "fields", f["name"]) for f in body["fields"]] if kind == "dataset" else [])
    certified = store.certification_status(published, nested)
    drafted = [r for r in nested if refs.body_of(published, r) != refs.body_of(model, r)] if cs_id else []
    return {"kind": kind, "id": eid, "body": body, "digest": refs.digest(body), "certifications": certified,
            "drafted": drafted}


def _card_field(dataset: dict, field: dict) -> dict:
    return {"name": field["name"], "label": field.get("label") or field["name"],
            "description": (field.get("description") or "")[:200], "value_mapping": field.get("value_mapping"),
            "calculated": field_column(field) is None}


def cards(cs_id: str | None, domain: str | None = None) -> dict:
    """For each dataset the Model view draws, the fields its card shows before it is expanded: its key fields
    and the fields its relationships match, else its answer columns, else its first fields, at most
    `CARD_FIELDS`. {dataset: {fields, field_count}}."""
    model = store.get_model(cs_id)
    related: dict[str, set[str]] = {}
    for rel in model.all("relationship"):
        related.setdefault(rel["from"], set()).update(rel["from_columns"])
        related.setdefault(rel["to"], set()).update(rel["to_columns"])
    shown = {d["name"] for d in model.datasets(domain)}
    if domain:  # and the datasets of other domains that this domain's relationships reach
        for rel in model.all("relationship"):
            if rel["from"] in shown or rel["to"] in shown:
                shown.update((rel["from"], rel["to"]))
    out = {}
    for name in sorted(shown):
        dataset = model.dataset(name)
        if not dataset:
            continue
        keys = set(dataset.get("primary_key") or []) | related.get(name, set())
        fields = [f for f in dataset["fields"] if f["name"] in keys]
        if not fields:
            answer = set((dataset.get("settings") or {}).get("default_columns") or [])
            fields = [f for f in dataset["fields"] if f["name"] in answer] or dataset["fields"]
        out[name] = {"fields": [_card_field(dataset, f) for f in fields[:CARD_FIELDS]],
                     "field_count": len(dataset["fields"])}
    return out


def _synonyms(body: dict) -> list[str]:
    return list((body.get("ai_context") or {}).get("synonyms") or [])


def search(cs_id: str | None, text: str, domain: str | None = None, kinds: tuple[str, ...] = SEARCH_KINDS,
           limit: int = SEARCH_LIMIT) -> dict:
    """Elements whose business or source names contain `text`: datasets, then fields, relationships and value
    names, each as {ref, kind, label}; `more` says the limit cut the list. With no text, the first of each kind
    in label order, for a picker that has not been typed in yet. `domain` keeps one domain's."""
    needle = text.strip().casefold()
    limit = max(1, min(limit, SEARCH_MAX))
    model = store.get_model(cs_id)

    def has(*values) -> bool:
        return not needle or any(needle in str(v).casefold() for v in values if v not in (None, ""))

    hits: list[dict] = []
    datasets = sorted(model.datasets(domain), key=lambda d: (d.get("label") or d["name"]).casefold())
    if "dataset" in kinds:
        hits += [{"ref": refs.make("dataset", d["name"]), "kind": "dataset", "label": d.get("label") or d["name"]}
                 for d in datasets
                 if has(d.get("label"), d["name"], d.get("description"), d.get("row_meaning"), d.get("source"),
                        *_synonyms(d))]
    if "field" in kinds and len(hits) <= limit:
        for d in datasets:
            for f in d["fields"]:
                if has(f.get("label"), f["name"], f.get("description"), field_column(f), *_synonyms(f)):
                    hits.append({"ref": refs.make("dataset", d["name"], "fields", f["name"]), "kind": "field",
                                 "label": f"{d.get('label') or d['name']} › {f.get('label') or f['name']}"})
            if len(hits) > limit:
                break
    if "relationship" in kinds and len(hits) <= limit:
        hits += [{"ref": refs.make("relationship", r["name"]), "kind": "relationship",
                  "label": r.get("label") or r["name"]}
                 for r in model.relationships(domain) if has(r.get("label"), r.get("description"), *_synonyms(r))]
    if "value" in kinds and len(hits) <= limit:
        for mapping in model.all("value_mapping"):
            if domain and mapping.get("domain") != domain:
                continue
            for label, codes in value_groups(mapping).items():
                named = [s for v in mapping["values"] if v["label"] == label for s in v.get("synonyms") or []]
                if has(mapping.get("label"), label, *codes, *named):
                    hits.append({"ref": refs.make("value_mapping", mapping["name"]), "kind": "value",
                                 "label": f"{mapping.get('label') or mapping['name']} › {label} "
                                          f"({', '.join(str(c) for c in codes)})"})
    return {"hits": hits[:limit], "more": len(hits) > limit}

