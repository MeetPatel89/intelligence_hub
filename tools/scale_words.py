"""Measure the word index at a generated catalog's size, on SQLite or on a test database.

    uv run tools/scale_words.py --profile reference
    CATALOG_TEST_STORE_POSTGRES_DSN=... uv run tools/scale_words.py --profile reference --store postgresql
    CATALOG_TEST_STORE_MSSQL_DSN=...    uv run tools/scale_words.py --profile reference --store azure-sql

It builds the documents of the generated catalog and its source tables (`ihub_semantic.scale_fixture`), writes
their words to an index of the store, and searches by words. One JSON object is printed: how long the build
took and in how many statements, and for a set of questions the statements and time of one search, at the
median and the 95th percentile. On a server the index is made in a schema of its own, named `ihub_t_…`, and
dropped at the end; on SQLite it is a file in a temporary directory. No `.env` is read. See docs/scale.md.

With `--memory` the searches are answered as a server answers them: from a copy of the index in memory
(`storage.fulltext.Mirror`), filled from the store first. The object then also says how long filling took, in
how many statements, and how much memory the copy takes.
"""
from __future__ import annotations

import argparse
import dataclasses
import json
import os
from pathlib import Path
import secrets
import statistics
import tempfile
import time

os.environ["CATALOG_TESTING"] = "1"  # no .env, and a temporary data directory: this is a measurement

import sqlalchemy as sa  # noqa: E402

import ihub_retrieval  # noqa: E402
from ihub_semantic import ai, evaluate_search, indexing, retrieval, scale_fixture as sf  # noqa: E402
from ihub_semantic.storage import Database, StoreSettings, fulltext  # noqa: E402
from ihub_semantic.storage.engine import server_engine  # noqa: E402

SERVERS = {"postgresql": "CATALOG_TEST_STORE_POSTGRES_DSN", "azure-sql": "CATALOG_TEST_STORE_MSSQL_DSN"}
CALLS = ("has", "add", "delete", "ids", "count", "statistics", "candidates", "unsettled", "near",
         "state", "after", "rows", "read")


class Counted:
    """An index that counts the calls it is given and, on a server, the statements they send."""

    def __init__(self, index, engine: sa.Engine | None):
        self.index, self.calls, self.statements = index, [], 0
        if engine is not None:
            sa.event.listen(engine, "before_cursor_execute", self._sent)

    def _sent(self, *_):
        self.statements += 1

    def __getattr__(self, name):
        found = getattr(self.index, name)
        if name not in CALLS:
            return found

        def call(*args, **kwargs):
            self.calls.append(name)
            return found(*args, **kwargs)
        return call

    def window(self) -> dict:
        seen = {"calls": len(self.calls), "statements": self.statements}
        self.calls, self.statements = [], 0
        return seen


class Snapshot(list):
    """The tables as the app holds them: a saved snapshot is named by its revision, so a search does not read
    them to know them (`retrieval.tables_key`)."""
    tag = "measured"


def catalog(profile: str):
    plan = sf.layout(*sf.PROFILES[profile])
    tables = [{"name": t["name"], "foreign_keys": [],
               "columns": [{"name": c, "type": kind, "nullable": c not in t["pk"], "pk": c in t["pk"]}
                           for c, kind in t["columns"]]} for t in plan["tables"]]
    keys = [{"name": "", "table": t["name"], "columns": local, "ref_table": ref, "ref_columns": remote,
             "unique": False} for t in plan["tables"] for local, ref, remote in t["fks"]]
    return evaluate_search._model(sf.catalog_elements(tables, keys)), Snapshot(tables)


def questions(model, tables) -> dict[str, list[str]]:
    datasets = model.datasets()
    step = max(1, len(datasets) // 25)
    named = [d["label"] for d in datasets[::step]] + [f"dbo.{t['name']}" for t in tables[::max(1, len(tables) // 25)]]
    return {"a name": named,
            "a word most cards hold": ["id", "identifier of the party", "party identifier"],
            "a misspelt word": ["acount identifer", "polciy premuim", "cliam setlement amount"]}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("--profile", choices=sorted(sf.PROFILES), default="small")
    parser.add_argument("--store", choices=["sqlite", *SERVERS], default="sqlite")
    parser.add_argument("--repeat", type=int, default=5, help="times each question is asked")
    parser.add_argument("--memory", action="store_true", help="answer the searches from a copy of the index in memory")
    parser.add_argument("--memory-mb", type=float, default=256.0, help="what the copy may take")
    args = parser.parse_args()

    model, tables = catalog(args.profile)
    began = time.perf_counter()
    documents = [doc for corpus in retrieval.corpora(model, tables) for doc in corpus.documents()]
    texts = len({doc.word_key for doc in documents})
    carded = time.perf_counter() - began
    engine = database = None
    with tempfile.TemporaryDirectory() as folder:
        if args.store == "sqlite":
            index = fulltext.sqlite_index(Path(folder) / fulltext.FILE)
        else:
            dsn = os.environ.get(SERVERS[args.store])
            if not dsn:
                raise SystemExit(f"Set {SERVERS[args.store]} to a test database")
            schema = "ihub_t_" + secrets.token_hex(5)
            engine = server_engine(StoreSettings(args.store, dsn, schema))
            database = Database(engine, schema=schema, name="search", lock_timeout_s=5.0)
            index = (fulltext.PostgresIndex if args.store == "postgresql" else fulltext.SqlServerIndex)(database)
        counted = Counted(index, engine)
        try:
            began = time.perf_counter()
            written = indexing.write_words(documents, counted)[1]
            build = {"seconds": round(time.perf_counter() - began, 2), **counted.window()}
            settle = getattr(index, "settle", None)
            if settle is not None:
                began = time.perf_counter()
                build["settled"] = bool(settle(600.0))
                build["settle_seconds"] = round(time.perf_counter() - began, 2)
                counted.window()
            again = time.perf_counter()
            indexing.write_words(documents, counted)  # a pass that finds everything written
            unchanged = {"seconds": round(time.perf_counter() - again, 2), **counted.window()}
            found, memory, searched = {}, None, counted
            if args.memory:
                searched = fulltext.Mirror(counted, args.memory_mb)
                began = time.perf_counter()
                filled = searched.load()
                memory = {"filled": filled, "seconds": round(time.perf_counter() - began, 2), **counted.window(),
                          **searched.status()}
            with ai.use(dataclasses.replace(ai.current(), words=searched)):
                retrieval.search(model, "party", tables=tables, dense=False)  # the first search builds the cards
                counted.window()
                for name, asked in questions(model, tables).items():
                    took, sent, calls, hits = [], [], [], 0
                    for question in asked * args.repeat:
                        began = time.perf_counter()
                        result = retrieval.search(model, question, tables=tables, dense=False, limit=10)
                        took.append((time.perf_counter() - began) * 1000)
                        seen = counted.window()
                        sent.append(seen["statements"])
                        calls.append(seen["calls"])
                        hits += bool(result["hits"])
                    took.sort()
                    found[name] = {"searches": len(took), "answered": hits, "median_ms": round(statistics.median(took), 1),
                                   "p95_ms": round(took[min(len(took) - 1, int(len(took) * 0.95))], 1),
                                   "index_calls": max(calls), "statements": max(sent)}
            read = ihub_retrieval._read
            print(json.dumps({
                "store": args.store, "profile": args.profile, "documents": len(documents), "texts": texts,
                "cards_seconds": round(carded, 2), "written": written, "build": build, "unchanged_pass": unchanged,
                "memory": memory,
                "search": found, "read_cache": {"texts": len(read.items), "characters": read.held, "limit": read.chars},
                "describe": getattr(index, "describe", lambda: "SQLite FTS5")()}))
        finally:
            if database is not None:
                database.drop_schema()
                engine.dispose()
            elif hasattr(index, "close"):
                index.close()


if __name__ == "__main__":
    main()
