"""What each person connected of their own to a provider the application offers them.

Where a person may run their model calls on an account of their own, the application keeps what lets it act
for them: an access secret and, where the provider renews it, a refresh secret, with when each expires. This
library keeps the row and never reads the secrets: the application encrypts them before they come here.

A provider that renews a secret spends the refresh secret, so two instances of the application must not both
renew one row. `lease` gives the renewal to one caller for a short time, and `renew` writes only for the
caller that holds it. Every write changes `stamp`, so a caller sees that the row it read is still the row.
"""
from dataclasses import dataclass, field
from datetime import datetime, timezone
from uuid import uuid4

import sqlalchemy as sa

from .db import catalog_conn
from .storage.tables import connections as T


@dataclass(frozen=True)
class Connection:
    person: str
    provider: str
    login: str | None
    access: str = field(repr=False)  # encrypted, and still kept out of anything that prints a row
    refresh: str | None = field(repr=False)
    expires_at: datetime | None
    refresh_expires_at: datetime | None
    stamp: str
    lease: str | None = None
    lease_until: datetime | None = None

    def leased(self, now: datetime) -> bool:
        """Whether someone holds the renewal of this row at `now`."""
        return self.lease is not None and self.lease_until is not None and self.lease_until > now


def now() -> datetime:
    return datetime.now(timezone.utc)


def _text(moment: datetime | None) -> str | None:
    return None if moment is None else moment.astimezone(timezone.utc).isoformat(timespec="seconds")


def _moment(text: str | None) -> datetime | None:
    return None if not text else datetime.fromisoformat(text)


def _this(person: str, provider: str):
    return sa.and_(T.c.person == person, T.c.provider == provider)


def get(person: str, provider: str) -> Connection | None:
    with catalog_conn() as c:
        row = c.one(sa.select(T.c.login, T.c.access, T.c.refresh, T.c.expires_at, T.c.refresh_expires_at, T.c.stamp,
                              T.c.lease, T.c.lease_until).where(_this(person, provider)))
    if row is None:
        return None
    return Connection(person, provider, row["login"], row["access"], row["refresh"], _moment(row["expires_at"]),
                      _moment(row["refresh_expires_at"]), row["stamp"], row["lease"], _moment(row["lease_until"]))


def put(person: str, provider: str, *, login: str | None, access: str, refresh: str | None,
        expires_at: datetime | None, refresh_expires_at: datetime | None) -> Connection:
    """Connect, or connect again: whatever was kept for this person and provider is replaced."""
    stamp = uuid4().hex
    with catalog_conn() as c:
        c.upsert(T, {"person": person, "provider": provider, "login": login, "access": access, "refresh": refresh,
                     "expires_at": _text(expires_at), "refresh_expires_at": _text(refresh_expires_at),
                     "stamp": stamp, "lease": None, "lease_until": None, "updated_at": _text(now())})
    return Connection(person, provider, login, access, refresh, expires_at, refresh_expires_at, stamp)


def lease(found: Connection, holder: str, until: datetime) -> bool:
    """Take the renewal of the row `found` was read from, until `until`. False when the row changed since, or
    when someone else took it first: of several callers that read the same row, one gets True."""
    free = T.c.lease.is_(None) if found.lease is None else sa.and_(
        T.c.lease == found.lease, T.c.lease_until == _text(found.lease_until))
    with catalog_conn() as c:
        done = c.execute(T.update().where(_this(found.person, found.provider), T.c.stamp == found.stamp, free)
                         .values(lease=holder, lease_until=_text(until)))
        return done.rowcount == 1


def renew(found: Connection, holder: str, *, access: str, refresh: str | None, expires_at: datetime | None,
          refresh_expires_at: datetime | None) -> bool:
    """Write the renewed pair for the caller that holds the lease. False when it no longer does."""
    with catalog_conn() as c:
        done = c.execute(T.update().where(_this(found.person, found.provider), T.c.stamp == found.stamp,
                                          T.c.lease == holder)
                         .values(access=access, refresh=refresh, expires_at=_text(expires_at),
                                 refresh_expires_at=_text(refresh_expires_at), stamp=uuid4().hex, lease=None,
                                 lease_until=None, updated_at=_text(now())))
        return done.rowcount == 1


def release(found: Connection, holder: str) -> None:
    """Give the renewal back without having renewed."""
    with catalog_conn() as c:
        c.execute(T.update().where(_this(found.person, found.provider), T.c.lease == holder)
                  .values(lease=None, lease_until=None))


def remove(person: str, provider: str, *, stamp: str | None = None) -> bool:
    """Disconnect. With `stamp`, only the row that was read: one connected again since is kept."""
    where = _this(person, provider) if stamp is None else sa.and_(_this(person, provider), T.c.stamp == stamp)
    with catalog_conn() as c:
        return c.execute(T.delete().where(where)).rowcount == 1
