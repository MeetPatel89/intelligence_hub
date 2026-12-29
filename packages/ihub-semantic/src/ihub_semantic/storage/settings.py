"""Which database holds the app's own state, read from the environment.

`CATALOG_STORE` is `sqlite` (the default: files under the data directory), `postgresql` or `azure-sql`. The two
servers hold every store in one schema of one database. This is the app's own state, never the source it reads.
"""
from __future__ import annotations

from dataclasses import dataclass
import os
import re

KINDS = ("sqlite", "postgresql", "azure-sql")
# As for the source (`ihub_semantic.azure_auth`): the connection string signs in, or Entra does and the store is
# reached as the same identity as the source.
AZURE_AUTH = ("dsn", "cli", "browser", "service-principal", "managed-identity")


@dataclass(frozen=True)
class StoreSettings:
    kind: str = "sqlite"
    dsn: str | None = None  # PostgreSQL: a connection URI. Azure SQL: an ODBC connection string. Never logged.
    schema: str = "ihub"
    azure_auth: str = "dsn"
    azure_server: str | None = None
    azure_database: str | None = None

    @classmethod
    def from_env(cls, env=None) -> "StoreSettings":
        env = os.environ if env is None else env

        def read(name: str) -> str | None:
            return (env.get(name) or "").strip() or None

        kind = read("CATALOG_STORE") or "sqlite"
        if kind not in KINDS:
            raise ValueError(f"Unknown CATALOG_STORE {kind!r}. Choose sqlite, postgresql or azure-sql.")
        found = cls(kind, read("CATALOG_STORE_DSN"), read("CATALOG_STORE_SCHEMA") or "ihub",
                    read("CATALOG_STORE_AZURE_AUTH") or "dsn", read("CATALOG_STORE_AZURE_SERVER"),
                    read("CATALOG_STORE_AZURE_DATABASE"))
        if kind == "sqlite":
            return found
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]{0,62}", found.schema):
            raise ValueError("CATALOG_STORE_SCHEMA must name one schema: letters, digits and underscores.")
        if kind == "postgresql" and not found.dsn:
            raise ValueError("Set CATALOG_STORE_DSN to a PostgreSQL connection URI, such as "
                             "postgresql://user:password@host:5432/database.")
        if kind == "azure-sql":
            if found.azure_auth not in AZURE_AUTH:
                raise ValueError(f"CATALOG_STORE_AZURE_AUTH must be one of {', '.join(AZURE_AUTH)}.")
            if found.azure_auth == "dsn" and not found.dsn:
                raise ValueError("Set CATALOG_STORE_DSN to an ODBC connection string for the store's database, "
                                 "or CATALOG_STORE_AZURE_AUTH to service-principal, managed-identity, cli or "
                                 "browser.")
            if found.azure_auth != "dsn" and not (found.azure_server and found.azure_database):
                raise ValueError("Set CATALOG_STORE_AZURE_SERVER and CATALOG_STORE_AZURE_DATABASE.")
        return found

    def describe(self) -> dict:
        """What may be shown of the store: its kind, schema, host and database. Never a credential."""
        if self.kind == "sqlite":
            return {"kind": "sqlite"}
        host = database = None
        if self.kind == "postgresql":
            import sqlalchemy as sa
            url = sa.make_url(_postgres_url(self.dsn))
            host, database = url.host, url.database
        elif self.azure_auth != "dsn":
            host, database = self.azure_server, self.azure_database
        else:
            parts = {k.strip().lower(): v.strip().strip("{}") for k, _, v in
                     (item.partition("=") for item in (self.dsn or "").split(";")) if v}
            host = parts.get("server") or parts.get("data source") or parts.get("address")
            database = parts.get("database") or parts.get("initial catalog")
        return {"kind": self.kind, "schema": self.schema, "host": host, "database": database}


def _postgres_url(dsn: str) -> str:
    """The URI with the driver this project installs (psycopg 3), whatever scheme it was written with."""
    scheme, separator, rest = dsn.partition("://")
    if not separator or scheme.split("+")[0] not in ("postgresql", "postgres"):
        raise ValueError("CATALOG_STORE_DSN must be a PostgreSQL URI: postgresql://user:password@host:5432/database.")
    return "postgresql+psycopg://" + rest
