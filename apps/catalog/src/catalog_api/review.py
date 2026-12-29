"""What was published without a review, and marking it reviewed (`/api/review`).

A definition a data dictionary import published at once, one named from the source alone and one a model
wrote are `unreviewed` until a person says they have read them (`store.unreviewed`). The Model view and each
element already carry the state of every definition; this adds the totals the Home page and the banners show,
and the one action that clears the mark.
"""
from __future__ import annotations

from fastapi import APIRouter, Depends
from pydantic import BaseModel, Field

from ihub_semantic import refs, store

from .auth import editor

router = APIRouter(prefix="/api/review", tags=["Review"])


def summary() -> dict:
    """How much of the published catalog nobody has reviewed: `total` definitions (an object and each field
    of a dataset count one each), how many are `unreviewed` and by which origin, and the same for each domain
    with how many of its datasets hold something unreviewed. One grouped statement over the marks; the
    definitions are counted from the model in memory."""
    model = store.published_model()
    domains = {body["name"]: {"name": body["name"], "label": body.get("label") or body["name"], "total": 0,
                              "unreviewed": 0, "origins": {}, "datasets": {"total": 0, "unreviewed": 0}}
               for body in model.all("domain")}
    home: dict[tuple[str, str], str | None] = {}
    total = 0
    for kind, items in model.elements.items():
        for eid, body in items.items():
            count = len(refs.element_refs(kind, eid, body))
            total += count
            home[kind, eid] = eid if kind == "domain" else body.get("domain")
            domain = domains.get(home[kind, eid])
            if domain is not None:
                domain["total"] += count
                domain["datasets"]["total"] += kind == "dataset"
    origins: dict[str, int] = {}
    unreviewed = 0
    marked: set[str] = set()
    for row in store.unreviewed_counts():
        if (row["kind"], row["element"]) not in home:
            continue  # a mark the published model has no object for
        unreviewed += row["count"]
        origins[row["origin"]] = origins.get(row["origin"], 0) + row["count"]
        domain = domains.get(home[row["kind"], row["element"]])
        if domain is None:
            continue
        domain["unreviewed"] += row["count"]
        domain["origins"][row["origin"]] = domain["origins"].get(row["origin"], 0) + row["count"]
        if row["kind"] == "dataset" and row["element"] not in marked:
            marked.add(row["element"])
            domain["datasets"]["unreviewed"] += 1
    return {"total": total, "unreviewed": unreviewed, "origins": origins,
            "domains": sorted(domains.values(), key=lambda one: (-one["unreviewed"], one["label"].casefold()))}


@router.get("")
def review_summary():
    return summary()


class ReviewedIn(BaseModel):
    refs: list[str] = Field(min_length=1, max_length=store.REVIEWED_AT_ONCE,
                            description="References such as dataset:licenses or dataset:licenses/fields/state.")
    nested: bool = Field(default=False, description="Also what is nested in each: a dataset with its fields.")


@router.post("")
def mark_reviewed(body: ReviewedIn, user=Depends(editor)):
    """Say that a person has read these definitions and accepts them as published. Their marks go, a decision
    on each object records who reviewed how much of it, and they read as uncertified from then on: certifying
    is the step after."""
    return {**store.mark_reviewed(body.refs, user["name"], nested=body.nested), "summary": summary()}
