"""What a run is given of the catalog: published definitions, each under an id that a statement can cite.

An id is the reference the catalog uses everywhere (`refs`): `metric:active_licenses`, or
`dataset:licenses/fields/status` for one field. What a definition rests on and what uses it is an item of its own,
`lineage:` and the reference.

A definition is told as it is stored, without what records who owns or approved it and without what is empty. One
that is too long for its room is told in whole parts: a dataset's fields and a mapping's values while they fit, the
others by name, and a count of those that do not fit by name either. A field told only by name is not evidence for a
statement about it: `Item.covers` says what is.

Nothing here reads a row, a draft or the source.
"""
from __future__ import annotations

from collections.abc import Collection, Iterable
from dataclasses import dataclass
import json

from .. import cards, deps, expressions as ex, refs, store
from ..model import Model, field_column

# What a person can start from, and what a run may be given or read.
STARTS = ("metric", "dataset")
KINDS = ("metric", "dataset", "relationship", "value_mapping", "verified_query", "concept")
LINEAGE = "lineage:"
# Definitions a run is given at the start, and links it is told of beside them. The others are counted.
SUPPLIED, LINKED = 25, 30
# The least a definition is told in: enough for its id, its label and the start of what it says.
SMALLEST = 600
# Who owns, approved or produced a definition, and how the app shows it. None of it says what it means.
_LEFT_OUT = {"name", "domain", "owner", "verified_by", "verified_at", "artifact", "connection", "settings",
             "use_as_onboarding_question"}
# The parts a long definition is told in: where they are, and what names one.
_PARTS = {"dataset": ("fields", "name"), "value_mapping": ("values", "value")}
REVIEW = {"certified": "certified", "uncertified": "accepted by a person, not certified",
          "stale": "certified before something it rests on changed", "unreviewed": "published without anybody's review"}


@dataclass(frozen=True)
class Item:
    """One thing a run was given or read. `covers` are the references whose definition the text holds in full,
    `state` how far it has been reviewed (`trust.STATES`), and `partly` says what is told by name only. Those of
    `covers` that were published without anybody's review are `unreviewed`."""
    id: str
    kind: str
    label: str
    state: str
    text: str
    covers: tuple[str, ...]
    partly: str = ""
    unreviewed: tuple[str, ...] = ()


@dataclass(frozen=True)
class Link:
    """A definition a run is told of and not given, and how it is related to one it is given."""
    id: str
    label: str
    how: str


def label(model: Model, ref: str) -> str:
    """What people call a definition: `Active licenses`, or `Licenses › Status` for a field."""
    kind, eid, sub, sub_id = refs.parse(ref.removeprefix(LINEAGE))
    owner = model.get(kind, eid) or {}
    name = owner.get("label") or owner.get("question") or eid
    return f"{name} › {(refs.body_of(model, ref) or {}).get('label') or sub_id}" if sub else name


def published(model: Model, ref: str) -> bool:
    """Whether a run may read it: a definition of `KINDS`, or a field, of this published model."""
    return ref.partition(":")[0] in KINDS and refs.body_of(model, ref) is not None and refs.make(*_named(ref)) == ref


def _named(ref: str) -> tuple:
    kind, eid, sub, sub_id = refs.parse(ref)
    return (kind, eid, sub, sub_id) if sub else (kind, eid)


def _json(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), default=str)


def _said(value):
    """`value` without what is empty in it."""
    if isinstance(value, dict):
        return {k: said for k, v in value.items() if (said := _said(v)) not in (None, "", [], {})}
    return [_said(v) for v in value] if isinstance(value, list) else value


def _clipped(value, chars: int):
    if isinstance(value, str):
        return value if len(value) <= chars else value[:chars] + " …(cut to fit)"
    if isinstance(value, dict):
        return {k: _clipped(v, chars) for k, v in value.items()}
    return [_clipped(v, chars) for v in value[:20]] if isinstance(value, list) else value


def reviewed(model: Model, wanted: Iterable[str], states: dict[str, dict]) -> dict[str, dict]:
    """How far these definitions and what is nested in them have been reviewed (`store.certification_status`). They
    are read together and added to `states`, which holds those that were read before."""
    missing: dict[str, dict[str, None]] = {}
    for kind, eid, _, _ in map(refs.parse, wanted):
        if refs.make(kind, eid) not in states:
            missing.setdefault(kind, {})[eid] = None
    for kind, names in missing.items():
        states.update(store.certification_status(model, kind, list(names)))
    return states


def definition(model: Model, ref: str, room: int, *, only: Collection[str] | None = None, states: dict[str, dict] | None = None) -> Item:
    """One published definition in about `room` characters, and never in fewer than `SMALLEST`. With `only`, these
    parts of it are told in full and the others by name. Fields of the key come first where not all of them fit.
    `states` is what `reviewed` found so far, for a caller that tells several or tells one again."""
    kind, eid, sub, _ = refs.parse(ref)
    body, room = refs.body_of(model, ref), max(room, SMALLEST)
    states = reviewed(model, [ref], {} if states is None else states)
    head = {"id": ref, "review": REVIEW[states[ref]["state"]],
            **_said({k: v for k, v in body.items() if k not in _LEFT_OUT})}
    covers, partly = [ref], ""
    parts, name = _PARTS.get(kind, ("", "")) if not sub else ("", "")
    listed = head.pop(parts, []) if parts else []
    if len(_json(head)) > room * 3 // 4:
        head = _clipped(head, max(120, room // 12))
        partly = "long texts are cut"
    if listed:
        first = set(body.get("primary_key") or ())
        full, others, more = _fitted(listed, name, room - len(_json(head)), only, first)
        head[parts] = full
        if others:
            head[f"other_{parts}"] = others
        if more:
            head[f"more_{parts}"] = more
        if others or more:
            partly = f"{len(full)} of {len(listed)} {parts} in full"
        if parts == "fields":
            covers += [refs.make(kind, eid, "fields", field["name"]) for field in full]
    return Item(ref, "field" if sub else kind, label(model, ref), states[ref]["state"], _json(head), tuple(covers), partly,
                tuple(one for one in covers if states[one]["state"] == "unreviewed"))


def _fitted(parts: list[dict], name: str, room: int, only: Collection[str] | None, first: Collection[str],
            ) -> tuple[list[dict], list, int]:
    """As many whole parts as fit, the others by name while those fit, and how many are left."""
    sizes = [(len(_json(part)) + 1, len(_json(part[name])) + 1) for part in parts]
    room -= sum(by_name for _, by_name in sizes)
    order = sorted(range(len(parts)), key=lambda at: str(parts[at][name]) not in first)  # stable
    whole = set()
    for at in order:
        if only is not None and str(parts[at][name]) not in only:
            continue
        extra = sizes[at][0] - sizes[at][1]
        if extra > room:
            break
        whole.add(at)
        room -= extra
    names = [part[name] for at, part in enumerate(parts) if at not in whole]
    while names and room < 0:
        room += len(_json(names.pop())) + 1
    return [part for at, part in enumerate(parts) if at in whole], names, len(parts) - len(whole) - len(names)


def supplied(model: Model, ref: str, room: int, states: dict[str, dict] | None = None) -> tuple[list[Item], list[str]]:
    """What a run about `ref` is given from the start, in `room` characters: the definition itself, then what it
    directly rests on. Also the references of what did not fit. `states` is as `definition` takes it."""
    states = {} if states is None else states
    items = [definition(model, ref, room * 2 // 3, states=states)]
    left, waiting = room - len(items[0].text), []
    beneath = list(_beneath(model, ref, items[0]))
    reviewed(model, [other for other, _ in beneath], states)
    for other, only in beneath:
        if len(items) < SUPPLIED and left >= SMALLEST:
            item = definition(model, other, left, only=only, states=states)
            if len(item.text) <= left:
                items.append(item)
                left -= len(item.text)
                continue
        waiting.append(other)
    return items, waiting


def _beneath(model: Model, ref: str, item: Item) -> Iterable[tuple[str, Collection[str] | None]]:
    """What a definition directly rests on, each once and with the fields of it that matter: for a metric the
    datasets and fields it measures, for a dataset its relationships, and for both the values of their fields."""
    kind, eid, _, _ = refs.parse(ref)
    fields: dict[str, set[str]] = {}
    if kind == "metric":
        for used in deps.dependencies(model, kind, model.get(kind, eid)):
            other, name, sub, field = refs.parse(used)
            if other == "dataset":
                fields.setdefault(name, set()).update([field] if sub else [])
        for name, used in fields.items():
            dataset = model.dataset(name)
            if dataset:
                filtered = _filtered(dataset)
                used |= {*dataset["primary_key"], *(field["name"] for field in dataset["fields"]
                                                    if (field_column(field) or "").casefold() in filtered)}
                yield model.ref(name), used
    else:
        fields[eid] = {refs.parse(one)[3] for one in item.covers} - {None}
    mapped = [field.get("value_mapping") for name, used in fields.items() for field in (model.dataset(name) or {}).get("fields", [])
              if field["name"] in used]
    for name in dict.fromkeys(mapped):
        if model.value_mapping(name):
            yield f"value_mapping:{name}", None
    if kind == "dataset":
        for rel, _ in model.relationships_of(eid):
            yield f"relationship:{rel['name']}", None


def _filtered(dataset: dict) -> set[str]:
    """The source columns a dataset's own filter reads: which rows a measure counts depends on them too."""
    try:
        return {name.casefold() for _, name in ex.columns(ex.parse((dataset.get("filter") or {}).get("sql")))}
    except ex.ExpressionError:
        return set()


def linked(model: Model, items: Iterable[Item], waiting: Iterable[str]) -> tuple[list[Link], int]:
    """Definitions one step from what a run is given, which it can read next, and how many there are in all."""
    items = list(items)
    given = {item.id for item in items}
    found: dict[str, Link] = {ref: Link(ref, label(model, ref), "It did not fit with the others") for ref in waiting}
    for item in items:
        if item.kind != "dataset":
            continue
        name = item.id.partition(":")[2]
        for rel, other in model.relationships_of(name):
            how = cards.relationship_text(model, rel)
            found.setdefault(f"relationship:{rel['name']}", Link(f"relationship:{rel['name']}", rel["label"], how))
            if model.dataset(other):
                found.setdefault(model.ref(other), Link(model.ref(other), label(model, model.ref(other)), f"“{rel['label']}” joins it to {item.label}"))
    for concept in model.all("concept"):
        ref = f"concept:{concept['name']}"
        if any(binding.partition("/")[0] in given for binding in concept["bindings"]):
            found.setdefault(ref, Link(ref, concept["label"], "A business concept that one of these stands for"))
    links = [link for ref, link in found.items() if ref not in given]
    return links[:LINKED], len(links)


def lineage(model: Model, ref: str, room: int) -> Item:
    """What a definition rests on and what uses it, one step each way, as an item of its own."""
    kind, eid, sub, _ = refs.parse(ref)
    body, owner = refs.body_of(model, ref), model.get(kind, eid)
    if sub:
        rests = [refs.make(kind, eid)] + ([f"value_mapping:{body['value_mapping']}"] if body.get("value_mapping") else [])
        rests += [f"relationship:{name}" for name in (body.get("lookup") or {}).get("via", [])]
    else:
        rests = deps.dependencies(model, kind, body)
        rests += [other for other in (f"relationship:{rel['name']}" for rel, _ in model.relationships_of(eid))
                  if kind == "dataset" and other not in rests]
    uses = [other for other in deps.dependents(model, ref) if other not in rests]
    told: dict = {"id": LINEAGE + ref, "of": label(model, ref)}
    if owner.get("source"):
        told["source"] = owner["source"]
    room = max(room, SMALLEST) - len(_json(told)) - 80
    listed = [[{"id": other, "label": label(model, other)} for other in found
               if other.partition(":")[0] in KINDS and refs.body_of(model, other) is not None] for found in (rests, uses)]
    needs = [sum(len(_json(one)) + 1 for one in found) for found in listed]
    # Each list has half of the room, and what the other does not need.
    for name, found, share in zip(("rests_on", "used_by"), listed, (max(room // 2, room - needs[1]), max(room // 2, room - needs[0]))):
        kept = []
        for one in found:
            share -= len(_json(one)) + 1
            if share < 0:
                break
            kept.append(one)
        told[name] = kept
        if len(kept) < len(found):
            told[f"more_{name}"] = len(found) - len(kept)
    return Item(LINEAGE + ref, "lineage", label(model, ref), "", _json(told), (LINEAGE + ref,))
