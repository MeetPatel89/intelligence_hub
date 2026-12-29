"""The catalog model as the pages read it: an index of every element, whole elements on request, and search.

A response that carried the whole model grew with every field (docs/scale.md, D-9). `index` lists each element
with what lists, links and labels need, and leaves out the two parts that have no bound per element: a dataset's
fields and a value mapping's values. `element` returns one element whole, with what is certified and drafted
inside it and, for a value mapping, the fields that use it, and `certified` the state of the references named. `cards` gives the Model view the few fields each card shows, and `search` finds elements, fields and
values by what people call them, so no page holds every field to look through.
"""

from __future__ import annotations

from ihub_semantic import refs, store, values
from ihub_semantic.model import Model, field_column, value_groups

# The part of each kind the index leaves to `element`, and the count the index gives in its place.
LEFT_OUT = {"dataset": ("fields", "field_count"), "value_mapping": ("values", "value_count")}
FIRST_VALUES = 4
CARD_FIELDS, CARD_FIRST, CARD_TEXT, CARDS_MAX = 12, 5, 200, 200
REFS_MAX = 200
SEARCH_LIMIT, SEARCH_MAX = 10, 50
SEARCH_KINDS = ("dataset", "field", "relationship", "value")
# Fields a value mapping's element names as using it, before it counts the rest.
USED_BY = 20


def _summary(kind: str, body: dict, digest: str) -> dict:
    """What the index says about an element in place of the part it leaves out."""
    part, count = LEFT_OUT[kind]
    out = {count: len(body.get(part) or []), "digest": digest}
    if kind == "dataset":
        out["value_mappings"] = sorted({f["value_mapping"] for f in body["fields"] if f.get("value_mapping")})
    else:
        out["first_values"] = [{"value": v["value"], "label": v["label"]} for v in body["values"][:FIRST_VALUES]]
    return out


def _drafted(published: Model, kind: str, eid: str, body: dict) -> list[str]:
    """The references in an element that differ from the published model: the element, and in a dataset each
    changed or added field."""
    was = published.get(kind, eid)
    if was == body:
        return []
    if kind != "dataset":
        return [refs.make(kind, eid)]
    before = {f["name"]: f for f in (was or {}).get("fields", [])}
    return [refs.make(kind, eid), *(refs.make(kind, eid, "fields", f["name"]) for f in body["fields"]
                                    if before.get(f["name"]) != f)]


def _digest(body: dict, certified: dict, drafted: list[str]) -> str:
    """Names what `element_of` returns for an element, so a reader that kept one asks again only when its body,
    or what is certified or drafted inside it, has changed."""
    return refs.digest([body, certified, drafted])


def index_of(model: Model, published: Model, *, drafts: bool = False) -> dict:
    """Every element of `model` without datasets' fields and value mappings' values. `summary` has their counts
    and a digest of each whole element, `certifications` each element's state in the published model (a
    dataset's with its `parts`), and with `drafts`, `drafted` names the elements that differ from it. What is
    nested in an element comes with `element_of`."""
    inside: dict[str, dict] = {}  # element → the state of it and of what is nested in it
    for ref, status in store.certification_status(published).items():
        inside.setdefault(ref.partition("/")[0], {})[ref] = status
    elements, summary, drafted = {}, {}, []
    for kind, items in model.elements.items():
        left = LEFT_OUT.get(kind)
        elements[kind] = items
        if left:
            elements[kind] = {eid: {k: v for k, v in body.items() if k != left[0]} for eid, body in items.items()}
            summary[kind] = {}
        for eid, body in items.items():
            changed = _drafted(published, kind, eid, body) if drafts else []
            drafted += changed[:1]
            if left:
                state = _digest(body, inside.get(refs.make(kind, eid), {}), changed)
                summary[kind][eid] = _summary(kind, body, state)
    return {"version": model.version, "elements": elements, "summary": summary,
            "certifications": {ref: found[ref] for ref, found in inside.items()}, "drafted": sorted(drafted)}


def element_of(model: Model, published: Model, kind: str, eid: str, *, drafts: bool = False) -> dict | None:
    """One element whole, with the certification state of it and of what is nested in it, and with `drafts` the
    references in it that differ from the published model. None when the model has no such element."""
    body = model.get(kind, eid)
    if body is None:
        return None
    certified = store.certification_status(published, kind, eid)
    drafted = _drafted(published, kind, eid, body) if drafts else []
    found = {"kind": kind, "id": eid, "body": body, "digest": _digest(body, certified, drafted),
             "certifications": certified, "drafted": drafted}
    if kind == "value_mapping":
        found["used_by"] = used_by(model, eid)
    return found


def used_by(model: Model, mapping: str) -> dict:
    """The fields that use a value mapping: the first `USED_BY` of them and how many there are. A mapping no
    field uses takes no part in answering."""
    fields = values.lexicon(model).fields.get(mapping, [])
    shown = []
    for ds_name, field_name in fields[:USED_BY]:
        ds, field = model.dataset(ds_name) or {}, model.field(ds_name, field_name) or {}
        shown.append({"ref": model.field_ref(ds_name, field_name), "dataset": ds_name, "field": field_name,
                      "label": f"{ds.get('label', ds_name)} › {field.get('label', field_name)}"})
    return {"fields": shown, "total": len(fields)}


def index(cs_id: str | None) -> dict:
    """The index of the published model, or of a change set's draft with its conflicts."""
    model, conflicts = store.draft_model(cs_id)
    published = store.published_model() if cs_id else model
    return {**index_of(model, published, drafts=bool(cs_id)), "cs_id": cs_id,
            "draft_revision": refs.digest(model.elements), "published_version": published.version,
            "conflicts": conflicts}


def element(cs_id: str | None, kind: str, eid: str) -> dict | None:
    """One element of the published model, or of a change set's draft, whole."""
    model = store.get_model(cs_id)
    return element_of(model, store.published_model() if cs_id else model, kind, eid, drafts=bool(cs_id))


def certified(wanted: list[str]) -> dict:
    """The certification state of the named references of the published model, read an element at a time.
    References the model does not have are left out."""
    published = store.published_model()
    owners: dict[tuple[str, str], list[str]] = {}
    for ref in wanted:
        kind, _, rest = ref.partition(":")
        owners.setdefault((kind, rest.partition("/")[0]), []).append(ref)
    out = {}
    for (kind, eid), named in owners.items():
        found = store.certification_status(published, kind, eid)
        out.update({ref: found[ref] for ref in named if ref in found})
    return out


def _card_field(field: dict) -> dict:
    return {"name": field["name"], "label": field.get("label") or field["name"],
            "description": (field.get("description") or "")[:CARD_TEXT], "value_mapping": field.get("value_mapping"),
            "expression": field.get("expression") if field_column(field) is not None else None,
            "lookup": field.get("lookup")}


def cards(cs_id: str | None, names: list[str]) -> dict:
    """What the Model view draws on each named dataset's card before it is opened: every field of a dataset of
    up to `CARD_FIELDS`, else its key fields, the fields relationships match, its answer columns and its first
    fields, in the dataset's order and no more than that many. {dataset: {fields, field_count}}; an opened
    card reads the dataset whole."""
    model = store.get_model(cs_id)
    matched: dict[str, list[str]] = {}
    for rel in model.all("relationship"):
        matched.setdefault(rel["from"], []).extend(rel["from_columns"])
        matched.setdefault(rel["to"], []).extend(rel["to_columns"])
    out = {}
    for name in names:
        dataset = model.dataset(name)
        if not dataset:
            continue
        fields = dataset["fields"]
        if len(fields) > CARD_FIELDS:
            first = [f["name"] for f in fields[:CARD_FIRST]]
            wanted = [*(dataset.get("primary_key") or []), *matched.get(name, []),
                      *(c for key in dataset.get("unique_keys") or [] for c in key),
                      *((dataset.get("settings") or {}).get("default_columns") or []), *first]
            chosen = set(list(dict.fromkeys(wanted))[:CARD_FIELDS])
            fields = [f for f in fields if f["name"] in chosen]
        out[name] = {"fields": [_card_field(f) for f in fields], "field_count": len(dataset["fields"])}
    return out


def _by_label(items, prefer: str | None) -> list[dict]:
    """In label order, with the elements of the preferred domain first."""
    return sorted(items, key=lambda b: (bool(prefer) and b.get("domain") != prefer,
                                        (b.get("label") or b["name"]).casefold(), b["name"]))


def _reach(model: Model, domain: str | None, related: bool, prefer: str | None) -> list[dict]:
    """A domain's datasets, with `related` also the datasets of other domains its relationships reach (what
    the Model view draws); every dataset when no domain is given. In label order, `prefer`'s first."""
    found = {d["name"]: d for d in model.datasets(domain)}
    if domain and related:
        for rel in model.all("relationship"):
            if rel["from"] in found or rel["to"] in found:
                for end in (rel["from"], rel["to"]):
                    if end not in found and model.dataset(end):
                        found[end] = model.dataset(end)
    return _by_label(found.values(), prefer)


def _synonyms(body: dict) -> list[str]:
    return list((body.get("ai_context") or {}).get("synonyms") or [])


def search(cs_id: str | None, text: str, domain: str | None = None, kinds: tuple[str, ...] = SEARCH_KINDS,
           limit: int = SEARCH_LIMIT, related: bool = False, dataset: str | None = None,
           prefer: str | None = None) -> dict:
    """Elements whose business or source names contain `text`: datasets, then fields, relationships, metrics
    (when asked for) and value names, each as {ref, kind, label}; `more` says the limit cut the list. With no text, the first of each kind
    in label order, for a picker that has not been typed in yet. `domain` keeps one domain's, with `related`
    also the datasets its relationships reach, and `dataset` keeps to one dataset's fields. `prefer` lists a
    domain's datasets and value mappings before the others'. The kinds metric and value_mapping (a mapping by
    its own name) are returned only when asked for."""
    needle = text.strip().casefold()
    limit = max(1, min(limit, SEARCH_MAX))
    model = store.get_model(cs_id)

    def has(*values) -> bool:
        return not needle or any(needle in str(v).casefold() for v in values if v not in (None, ""))

    hits: list[dict] = []
    datasets = [d for d in _reach(model, domain, related, prefer) if dataset in (None, d["name"])]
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
    if "metric" in kinds and len(hits) <= limit:
        hits += [{"ref": refs.make("metric", m["name"]), "kind": "metric", "label": m.get("label") or m["name"]}
                 for m in model.all("metric") if not domain or m.get("domain") == domain
                 if has(m.get("label"), m["name"], m.get("description"), *_synonyms(m))]
    if "value_mapping" in kinds and len(hits) <= limit:
        hits += [{"ref": refs.make("value_mapping", m["name"]), "kind": "value_mapping",
                  "label": m.get("label") or m["name"]}
                 for m in _by_label(model.all("value_mapping"), prefer) if not domain or m.get("domain") == domain
                 if has(m.get("label"), m["name"], m.get("description"))]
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

