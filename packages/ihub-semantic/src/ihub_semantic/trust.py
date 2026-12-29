"""How far the definitions an answer used have been reviewed.

An answer is worked out from definitions: the datasets, fields, relationships and metrics its query names.
`of_answer` gives the state of each (`store.certification_status`), weakest first, so whoever reads the answer
is told when it rests on definitions nobody has reviewed: what a data dictionary import published at once,
what was named from the source alone, and what a model wrote.

`STATES` are the states, weakest first. `unreviewed` is the step below `uncertified`: a person accepted an
uncertified definition when they accepted its proposal, and nobody accepted an unreviewed one.

Scale: an answer names a handful of objects. The state of at most `OBJECTS` is read, an object at a time, and
at most `LISTED` definitions are named; the rest are counted.
"""
from __future__ import annotations

from collections.abc import Mapping

from . import deps, refs, store
from .model import Model

STATES = ("unreviewed", "stale", "uncertified", "certified")
KINDS = ("dataset", "relationship", "metric", "value_mapping", "verified_query")
OBJECTS = 40
LISTED = 30


def used_by(result: Mapping, model: Model) -> list[str]:
    """The references an answer used, in the order it used them: those its steps name, those its typed query
    names (`deps.query_refs`) and the fields its columns show, each field with its dataset, whose table and
    keys it reads."""
    named = [step.get("element") for step in result.get("steps") or [] if isinstance(step, Mapping)]
    query = result.get("query")
    if isinstance(query, Mapping):
        try:
            named += deps.query_refs(model, dict(query))
        except (KeyError, TypeError, ValueError, AttributeError):
            pass  # a query the walk cannot read names nothing more than the answer's steps did
    # The columns an answer shows are fields of the dataset it started from, also where the query named none
    # and the dataset's own answer columns were used.
    home = model.dataset(query["dataset"]) if isinstance(query, Mapping) and query.get("dataset") else None
    if home is not None:
        fields = {field["name"] for field in home["fields"]}
        named += [model.field_ref(home["name"], column["key"]) for column in result.get("columns") or []
                  if isinstance(column, Mapping) and column.get("key") in fields]
    out: list[str] = []
    for ref in named:
        if not isinstance(ref, str) or ref.partition(":")[0] not in KINDS:
            continue
        owner = ref.partition("/")[0]
        out += [owner] if owner == ref else [owner, ref]
    return list(dict.fromkeys(out))


def _label(published: Model, ref: str) -> str:
    kind, eid, _, sub_id = refs.parse(ref)
    owner = published.get(kind, eid) or {}
    label = owner.get("label") or owner.get("question") or eid
    if sub_id is None:
        return label
    return f"{label} › {(refs.body_of(published, ref) or {}).get('label') or sub_id}"


def of_answer(result: Mapping, model: Model, published: Model | None = None) -> dict | None:
    """The state of what an answer used, or None for one that used nothing the published catalog has (an
    error, a request for inputs, a draft of new objects). `model` answered; the states are those of
    `published`, which is `model` unless a change set's draft was asked.

    `state` is the weakest state among them and `counts` how many are in each. `definitions` names those that
    are not certified, weakest first: its reference and label, its state, for an unreviewed one where it came
    from (`origin`, the attributes a model `written`, the `import_id`) and otherwise the aspects nobody
    certified (`missing`) or that went `stale`. `origins` counts the unreviewed ones by origin."""
    published = published or model
    used = used_by(result, model)
    owners = list(dict.fromkeys(ref.partition("/")[0] for ref in used))[:OBJECTS]
    states: dict[str, dict] = {}
    for owner in owners:
        kind, _, eid = owner.partition(":")
        states.update(store.certification_status(published, kind, eid))
    found = [(ref, states[ref]) for ref in used if ref in states]
    if not found:
        return None
    counts = {"used": len(found), **{state: 0 for state in STATES}}
    origins: dict[str, int] = {}
    weak = []
    for ref, status in found:
        counts[status["state"]] += 1
        if status["state"] == "certified":
            continue
        kind, _, sub, _ = refs.parse(ref)
        one = {"ref": ref, "kind": "field" if sub == "fields" else kind, "label": _label(published, ref),
               "state": status["state"]}
        if status["state"] == "unreviewed":
            mark = status["unreviewed"]
            origins[mark["origin"]] = origins.get(mark["origin"], 0) + 1
            one.update(origin=mark["origin"], written=list(mark.get("written") or []), import_id=mark.get("import_id"))
        else:
            one["missing"] = [aspect for aspect, certified in status["aspects"].items() if not certified]
            one["stale"] = [aspect for aspect, certified in status["aspects"].items() if certified and certified["stale"]]
        weak.append(one)
    weak.sort(key=lambda one: STATES.index(one["state"]))  # stable: as the answer used them within a state
    return {"state": next(state for state in STATES if counts[state]), "counts": counts, "origins": origins,
            "definitions": weak[:LISTED], "more": max(0, len(weak) - LISTED)}


def facts(trust: Mapping | None) -> dict | None:
    """What a run record keeps of an answer's trust: the weakest state and the counts, no names."""
    if not trust:
        return None
    return {"status": trust["state"], **trust["counts"], "origins": dict(trust["origins"])}
