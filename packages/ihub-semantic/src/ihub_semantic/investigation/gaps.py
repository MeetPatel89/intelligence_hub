"""What nobody has explained about the definitions a run is given, found by the app and not by the model.

Four things leave a question open whatever a model writes: a code in the data that no value mapping explains, a
dataset without a key or without a meaning for its rows, a data check that failed, and a definition nobody has
reviewed. Each is read from the published catalog and from the results that data checks left behind
(`checks.cached`). Nothing is checked now and nothing is asked of the source, so a dataset whose data was never
checked is a gap too: what it may hold is not known.
"""
from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass, replace

from sqlalchemy.exc import SQLAlchemyError

from .. import checks, refs
from ..model import Model
from ..sources import SourceNotReady, SourceTimeout
from .evidence import Item, label

# Codes and fields one gap names. The rest are counted.
NAMED = 5
CODE_CHARS = 40


@dataclass(frozen=True)
class Gap:
    """Something open about `about`, which people call `label`. `role` is who can settle it, and `seen_at` when the
    data was checked. `plain` is the same without values of the data, for a model that must not be sent any."""
    about: str
    text: str
    role: str
    kind: str
    plain: str = ""
    seen_at: str | None = None
    label: str = ""


def found(model: Model, items: Iterable[Item]) -> list[Gap]:
    """What is open about these definitions, each once and in the order they are given."""
    items = [item for item in items if item.kind != "lineage"]
    # A field's data is checked with its dataset's.
    owners = {item.id: item.id.partition("/")[0] for item in items if item.kind in ("dataset", "field", "relationship")}
    checked, asked = _checked(model, set(owners.values()))
    out = []
    for item in items:
        if item.kind == "dataset":
            out += _undescribed(model, item)
        owner = owners.get(item.id)
        for issue in checks.issues_of({owner: checked[owner]} if owner in checked else {}):
            if issue["element"] in item.covers:
                out.append(replace(_issue(model, issue), seen_at=checked[owner]["checked_at"]))
        if owner in asked and owner not in checked and item.kind != "relationship":
            out.append(Gap(owner, _unchecked(label(model, owner), "has not been"), "developer", "unchecked"))
        if gap := _unreviewed(model, item):
            out.append(gap)
    return list(dict.fromkeys(replace(gap, label=label(model, gap.about)) for gap in out))


def _checked(model: Model, about: set[str]) -> tuple[dict[str, dict], set[str]]:
    """The kept results of these definitions' own data checks, and which of them have a check at all."""
    if not about:
        return {}, set()
    try:
        plan = [check for check in checks.plan(model, about, checks.DATA_KINDS, as_saved=True) if check.ref in about]
        return checks.cached(plan)[0], {check.ref for check in plan}
    except (SourceNotReady, SourceTimeout, SQLAlchemyError, OSError, ValueError):
        return {}, {ref for ref in about if ref.startswith("dataset:")}


def _unchecked(name: str, how: str) -> str:
    return f"The data of “{name}” {how} checked, so what it holds that nobody explained would not show here."


def _undescribed(model: Model, item: Item) -> list[Gap]:
    dataset = refs.body_of(model, item.id)
    out = []
    if not (dataset.get("row_meaning") or "").strip():
        out.append(Gap(item.id, f"Nobody has written what one row of “{item.label}” is.", "business_owner", "row_meaning"))
    if not dataset.get("primary_key"):
        out.append(Gap(item.id, f"“{item.label}” has no primary key, so nothing says what keeps a row from being counted twice.",
                       "developer", "key"))
    return out


def _issue(model: Model, issue: dict) -> Gap:
    """What a kept check found, said for somebody who did not run it."""
    about, codes = issue["element"], [str(code) for code in issue.get("codes") or []]
    if issue["check"] == "data" and issue["level"] == "error":
        # The message is the database's own, which can quote a row and says nothing to somebody who reads the catalog.
        return Gap(about, _unchecked(label(model, about), "could not be"), "developer", "unchecked")
    if issue["check"] != "values":
        return Gap(about, issue["message"], "developer", "check")
    mapping = model.value_mapping((refs.body_of(model, about) or {}).get("value_mapping")) or {}
    explains = f"“{mapping.get('label') or 'its value mapping'}” does not explain"
    if not codes:  # kept by a version that wrote only the sentence
        return Gap(about, issue["message"], "business_owner", "codes", f"The data holds codes that {explains}.")
    shown = [code if len(code) <= CODE_CHARS else code[:CODE_CHARS] + "…" for code in codes[:NAMED]]
    more = len(codes) - len(shown)
    one = len(codes) == 1
    text = (f"Code {shown[0]} appears in the data, and {explains} it." if one else
            f"Codes {_listed(shown, more)} appear in the data, and {explains} them.")
    return Gap(about, text, "business_owner", "codes",
               f"{'A code appears' if one else f'{len(codes)} codes appear'} in the data of “{label(model, about)}”, and {explains} {'it' if one else 'them'}.")


def _listed(names: list[str], more: int) -> str:
    if more:
        return f"{', '.join(names)} and {more} more"
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def _unreviewed(model: Model, item: Item) -> Gap | None:
    fields = [label(model, ref).partition(" › ")[2] for ref in item.unreviewed if ref != item.id]
    named = f"field{'s' if len(fields) > 1 else ''} {_listed(fields[:NAMED], max(0, len(fields) - NAMED))}" if fields else ""
    if item.id in item.unreviewed:
        what = f"“{item.label}”" + (f" and its {named}" if fields else "")
    elif fields:
        what = f"the {named} of “{item.label}”"
    else:
        return None
    return Gap(item.id, f"Nobody has reviewed {what}.", "reviewer", "unreviewed")
