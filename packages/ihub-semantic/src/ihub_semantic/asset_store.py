"""What was read of the repositories that keep agents, skills and instructions, and which reading is in use.

A sync reads one commit whole (`ihub_assets.read`) and publishes it here in one transaction: the snapshot, what it
found and the pointer that puts it in use. Until that commits, readers see the snapshot before it. A sync that
fails leaves that one in use and records why, so a repository that could not be read never looks like an empty
one.

One sync of a repository runs at a time. It holds the repository's row by a token (`begin`), and only the sync that
still holds it can publish, so one that was overtaken cannot put an older commit over a newer.

A snapshot never changes. The last `KEPT` of a repository stay, to compare them. All of it is made from Git and can
be read again. What somebody may see of it is the application's to decide: this module is asked for snapshots by
their id and knows nothing of people.
"""
from __future__ import annotations

import base64
import binascii
from collections.abc import Collection, Iterable, Sequence
from dataclasses import asdict, dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import json
from typing import Literal
from uuid import uuid4

import sqlalchemy as sa

from ihub_assets import KINDS, STATES, Asset, Inventory, Problem, detail_from_json, detail_to_json

from .db import catalog_conn, catalog_database, catalog_transaction
from .storage import tables as T

R, S, A = T.asset_repositories, T.asset_snapshots, T.assets
KEPT = 5
# A sync that has not ended after this long was cut off, and another may start. Reading is limited to less
# (`ihub_assets.Limits.seconds`).
LEASE_S = 300
PAGE_SIZE, PAGE_MAX = 50, 200
# Changes a snapshot lists by name: a page of repositories brings those of each. All of them are counted.
LISTED_CHANGES = 20
# Texts that another asset brings in are shown with that asset and not in lists.
LISTED_KINDS = tuple(kind for kind in KINDS if kind != "file")


class Busy(Exception):
    """Another sync of the repository is running."""


class Overtaken(Exception):
    """The sync no longer holds the repository: a later one started."""


@dataclass(frozen=True)
class Snapshot:
    """One complete reading of a repository. `changes` is what differs from the snapshot it replaced: how many were
    `added`, `changed` and `removed`, and the first of them by name (`items`)."""
    id: str
    repository: str
    branch: str
    commit: str
    profile: str
    read_at: str
    read_by: str | None
    changes: dict
    problems: tuple[Problem, ...] = ()


@dataclass(frozen=True)
class Standing:
    """How a repository stands: the snapshot in use, and how the last attempt to sync it ended."""
    snapshot: Snapshot | None = None
    syncing: bool = False
    tried_at: str | None = None
    tried_by: str | None = None
    error_kind: str | None = None
    error: str | None = None


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _text(moment: datetime) -> str:
    return moment.isoformat(timespec="seconds")


def key_of(kind: str, path: str, item: str = "") -> str:
    return hashlib.sha256(json.dumps([kind, path, item]).encode()).hexdigest()[:40]


# ---------------------------------------------------------------- a sync

def begin(repository: str, by: str) -> str:
    """Take the repository for one sync and return the token that names it. `Busy` while another sync has it."""
    token, now = uuid4().hex, _now()
    with catalog_conn() as c:
        c.insert_new(R, {"id": repository, "snapshot": None})
        free = sa.or_(R.c.lease.is_(None), R.c.lease_until < _text(now))
        taken = c.execute(R.update().where(R.c.id == repository, free).values(
            lease=token, lease_until=_text(now + timedelta(seconds=LEASE_S)), tried_at=_text(now), tried_by=by))
        if taken.rowcount != 1:
            raise Busy("This repository is being synced now. Wait for that sync to end.")
    return token


def _let_go(c, repository: str, token: str, **values) -> None:
    """Record how the sync ended and free the repository, unless a later sync has it."""
    done = c.execute(R.update().where(R.c.id == repository, R.c.lease == token).values(lease=None, lease_until=None, **values))
    if done.rowcount != 1:
        raise Overtaken("A later sync of this repository has started, so this one changed nothing.")


def failed(repository: str, token: str, kind: str, message: str) -> None:
    """End a sync that could not read the repository. The snapshot before it stays in use."""
    with catalog_conn() as c:
        c.execute(R.update().where(R.c.id == repository, R.c.lease == token).values(
            lease=None, lease_until=None, error_kind=kind, error=message))


def unchanged(repository: str, token: str) -> None:
    """End a sync that found the commit already in use."""
    with catalog_conn() as c:
        _let_go(c, repository, token, error_kind=None, error=None)


def publish(repository: str, token: str, *, branch: str, inventory: Inventory, by: str) -> Snapshot:
    """Put a complete reading in use, for the sync that holds the repository."""
    made, now = uuid4().hex, _text(_now())
    rows = [_row(made, asset) for asset in inventory.assets]
    with catalog_transaction(), catalog_conn() as c:
        before = c.scalar(sa.select(R.c.snapshot).where(R.c.id == repository))
        changes = _changes(_known(c, before), rows)
        _let_go(c, repository, token, snapshot=made, error_kind=None, error=None)
        c.insert(S, [{"id": made, "repository": repository, "branch": branch, "commit_sha": inventory.commit,
                      "profile": inventory.profile, "read_at": now, "read_by": by, "changes": json.dumps(changes),
                      "problems": _problems(inventory.problems)}])
        c.insert(A, rows)
        old = c.column(sa.select(S.c.id).where(S.c.repository == repository).order_by(S.c.rowid.desc()))[KEPT:]
        if old:
            c.execute(A.delete().where(A.c.snapshot.in_(old)))
            c.execute(S.delete().where(S.c.id.in_(old)))
    return Snapshot(made, repository, branch, inventory.commit, inventory.profile, now, by, changes, inventory.problems)


def keep_only(listed: Collection[str]) -> None:
    """Delete what was read of every repository but these, unless it is being synced."""
    with catalog_transaction(), catalog_conn() as c:
        free = sa.or_(R.c.lease.is_(None), R.c.lease_until < _text(_now()))
        for repository in c.column(sa.select(R.c.id).where(R.c.id.not_in(listed), free)):
            of_it = c.column(sa.select(S.c.id).where(S.c.repository == repository))
            if of_it:
                c.execute(A.delete().where(A.c.snapshot.in_(of_it)))
                c.execute(S.delete().where(S.c.id.in_(of_it)))
            c.execute(R.delete().where(R.c.id == repository))


def _problems(problems: Iterable[Problem]) -> str:
    return json.dumps([asdict(problem) for problem in problems])


def _row(snapshot: str, asset: Asset) -> dict:
    place = f"{KINDS.index(asset.kind)} {asset.name.casefold()[:150]} {asset.path}"
    # Cut the way SQL Server counts, for which an emoji is two characters.
    place = place.encode("utf-16-le")[:2 * T.KEY_CHARS].decode("utf-16-le", "ignore")
    return {"snapshot": snapshot, "key": key_of(*asset.key), "place": place, "kind": asset.kind, "state": asset.state,
            "path": asset.path, "item": asset.item, "name": asset.name, "digest": asset.digest, "description": asset.description,
            "detail": json.dumps(detail_to_json(asset.detail)), "problems": _problems(asset.problems), "body": asset.body}


def _known(c, snapshot: str | None) -> dict[str, dict]:
    if snapshot is None:
        return {}
    columns = [A.c[name] for name in ("key", "place", "digest", "state", "kind", "path", "item", "name")]
    return {row["key"]: dict(row) for row in c.all(sa.select(*columns).where(A.c.snapshot == snapshot))}


def _changes(before: dict[str, dict], rows: Sequence[dict]) -> dict:
    """What differs between two snapshots. An asset has changed when its content did, or when another file made it
    usable or not: a second agent with its ID, say. One that moved was removed and added."""
    after = {row["key"]: row for row in rows}
    found = [("added", after[key]) for key in after.keys() - before.keys()]
    found += [("removed", before[key]) for key in before.keys() - after.keys()]
    found += [("changed", after[key]) for key in after.keys() & before.keys()
              if (after[key]["digest"], after[key]["state"]) != (before[key]["digest"], before[key]["state"])]
    found.sort(key=lambda one: (one[1]["place"], one[1]["key"]))
    return {change: sum(one[0] == change for one in found) for change in ("added", "changed", "removed")} | {
        "items": [{"change": change, **{name: row[name] for name in ("kind", "path", "item", "name", "state")}}
                  for change, row in found[:LISTED_CHANGES]]}


# ---------------------------------------------------------------- reading what is kept

def _snapshot(row) -> Snapshot:
    return Snapshot(row["id"], row["repository"], row["branch"], row["commit_sha"], row["profile"], row["read_at"], row["read_by"],
                    json.loads(row["changes"]), tuple(Problem(**problem) for problem in json.loads(row["problems"])))


def standing(repositories: Collection[str]) -> dict[str, Standing]:
    """How each of these repositories stands, with one never synced among them."""
    now = _text(_now())
    with catalog_conn() as c:
        rows = {row["id"]: row for row in c.all(sa.select(R).where(R.c.id.in_(repositories)))}
        used = [row["snapshot"] for row in rows.values() if row["snapshot"]]
        found = {row["id"]: _snapshot(row) for row in c.all(sa.select(S).where(S.c.id.in_(used)))} if used else {}
    return {name: Standing() if (row := rows.get(name)) is None else Standing(
        found.get(row["snapshot"]), bool(row["lease"]) and row["lease_until"] >= now, row["tried_at"], row["tried_by"],
        row["error_kind"], row["error"]) for name in repositories}


def snapshots(repository: str) -> list[Snapshot]:
    """The complete readings that are kept, newest first."""
    with catalog_conn() as c:
        return [_snapshot(row) for row in c.all(sa.select(S).where(S.c.repository == repository).order_by(S.c.rowid.desc()))]


def _asset(row, body: str = "") -> Asset:
    return Asset(row["kind"], row["path"], row["name"], row["digest"], detail_from_json(row["kind"], json.loads(row["detail"])),
                 row["item"], row["description"], body, tuple(Problem(**problem) for problem in json.loads(row["problems"])))


_WITHOUT_BODY = [column for column in A.c if column.name != "body"]


def assets(snapshot: str) -> list[Asset]:
    """Everything a snapshot holds, in the order lists show it, without the texts (`bodies`)."""
    with catalog_conn() as c:
        return [_asset(row) for row in c.all(sa.select(*_WITHOUT_BODY).where(A.c.snapshot == snapshot).order_by(A.c.place, A.c.key))]


def bodies(snapshot: str, wanted: Iterable[Asset]) -> dict[tuple[str, str, str], str]:
    """The texts of these assets of a snapshot, by asset key."""
    by_key, found = {key_of(*asset.key): asset.key for asset in wanted}, {}
    names = list(by_key)
    with catalog_conn() as c:
        for start in range(0, len(names), 200):
            for row in c.all(sa.select(A.c.key, A.c.body).where(A.c.snapshot == snapshot, A.c.key.in_(names[start:start + 200]))):
                found[by_key[row["key"]]] = row["body"]
    return found


def asset(snapshot: str, key: str) -> Asset | None:
    """One asset with its text, by the key lists give (`key_of`). The key stays the same from one snapshot to the
    next."""
    with catalog_conn() as c:
        row = c.one(sa.select(A).where(A.c.snapshot == snapshot, A.c.key == key))
    return None if row is None else _asset(row, row["body"])


def page(snapshots: Sequence[str], *, kinds: Collection[str] = LISTED_KINDS, states: Collection[str] = (), q: str = "",
         by: Literal["kind", "repository", "state"] = "kind", limit: int = PAGE_SIZE, cursor: str | None = None,
         ) -> tuple[list[tuple[str, Asset]], str | None, int]:
    """One page of what these snapshots hold, with the snapshot of each. It is grouped `by` kind, by snapshot in the
    order given, or by state, and within that runs by kind, name and path. Returns the page, the cursor of the next
    one or None, and how many match in all."""
    if not snapshots:
        return [], None, 0
    where = [A.c.snapshot.in_(snapshots), A.c.kind.in_(kinds)]
    if states:
        where.append(A.c.state.in_(states))
    if q.strip():
        holding = catalog_database().holding
        where.append(sa.or_(*(holding(column, q.strip()) for column in (A.c.name, A.c.path, A.c.description))))
    order = [A.c.place, A.c.key, A.c.snapshot]
    if by != "kind":
        column, values = (A.c.snapshot, snapshots) if by == "repository" else (A.c.state, STATES)
        order.insert(0, sa.case({value: at for at, value in enumerate(values)}, value=column, else_=len(values)))
    limit, after = max(1, min(limit, PAGE_MAX)), _after(cursor, len(order))
    with catalog_conn() as c:
        total = c.scalar(sa.select(sa.func.count()).select_from(A).where(*where))
        if after:
            where.append(sa.or_(*(sa.and_(*(column == value for column, value in zip(order[:at], after)), order[at] > after[at])
                                  for at in range(len(order)))))
        columns = [*_WITHOUT_BODY, *(column.label("grouped") for column in order[:-3])]
        rows = c.all(sa.select(*columns).where(*where).order_by(*order).limit(limit + 1))
    more, rows = len(rows) > limit, rows[:limit]
    following = None
    if more:
        last = json.dumps([rows[-1][name] for name in ("grouped", "place", "key", "snapshot")[-len(order):]])
        following = base64.urlsafe_b64encode(last.encode()).decode()
    return [(row["snapshot"], _asset(row)) for row in rows], following, total


def _after(cursor: str | None, length: int) -> list | None:
    if not cursor:
        return None
    try:
        found = json.loads(base64.urlsafe_b64decode(cursor))
        json.dumps(found, ensure_ascii=False).encode()
    except (ValueError, binascii.Error):
        found = None
    kinds = [int, str, str, str][-length:]
    # A value no page ended at may be one that a database cannot take.
    if not isinstance(found, list) or [type(part) for part in found] != kinds or any(
            not 0 <= part < 1_000 if isinstance(part, int) else "\0" in part for part in found):
        raise ValueError("Unknown page cursor")
    return found


def counts(snapshots: Collection[str]) -> list[dict]:
    """How many assets each snapshot lists of each kind and state."""
    if not snapshots:
        return []
    of = (A.c.snapshot, A.c.kind, A.c.state)
    with catalog_conn() as c:
        return [dict(row) for row in c.all(sa.select(*of, sa.func.count().label("count")).where(
            A.c.snapshot.in_(snapshots), A.c.kind.in_(LISTED_KINDS)).group_by(*of).order_by(*of))]
