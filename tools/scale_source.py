"""Build the generated scale schema on a database, or measure how its metadata reflects in batches.

    uv run tools/scale_source.py build --sqlite /tmp/scale.db --profile reference
    uv run tools/scale_source.py build --dsn "Driver={ODBC Driver 18 for SQL Server};..." --schema dbo
    uv run tools/scale_source.py measure --dsn "..." --schema dbo --batch 50 200 500 --workers 1 4

`measure` prints, for each batch size and worker count, the seconds and statements each kind of reflection took
and the slowest single statement. It reads metadata only. See docs/scale.md.
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
import time

import sqlalchemy as sa

from ihub_semantic import scale_fixture

KINDS = ("columns", "pk_constraint", "foreign_keys", "indexes")


def engine_for(args) -> sa.Engine:
    if args.sqlite:
        return sa.create_engine(f"sqlite:///{args.sqlite}")
    url = sa.URL.create("mssql+pyodbc", query={"odbc_connect": args.dsn})
    return sa.create_engine(url, fast_executemany=True, connect_args={"timeout": 10})


def build(args) -> None:
    engine = engine_for(args)
    began = time.perf_counter()
    with engine.begin() as conn:
        scale_fixture.build(conn, scale_fixture.layout(*scale_fixture.PROFILES[args.profile]), args.schema)
    print(json.dumps({"profile": args.profile, "seconds": round(time.perf_counter() - began, 1)}))


def measure(args) -> None:
    engine = engine_for(args)
    with engine.connect() as conn:
        names = sorted(sa.inspect(conn).get_table_names(schema=args.schema))
    for batch in args.batch:
        chunks = [names[i:i + batch] for i in range(0, len(names), batch)]
        for workers in args.workers:
            for kind in KINDS:
                slowest = [0.0]
                statements = [0]

                def reflect(chunk, kind=kind):
                    with engine.connect() as conn:
                        seen = []
                        listener = lambda *a: seen.append(time.perf_counter())  # noqa: E731
                        sa.event.listen(conn, "before_cursor_execute", listener)
                        began = time.perf_counter()
                        getattr(sa.inspect(conn), f"get_multi_{kind}")(schema=args.schema, filter_names=chunk)
                        took = time.perf_counter() - began
                        statements[0] += len(seen)
                        slowest[0] = max(slowest[0], took)

                began = time.perf_counter()
                with ThreadPoolExecutor(workers) as pool:
                    list(pool.map(reflect, chunks))
                print(json.dumps({"tables": len(names), "batch": batch, "workers": workers, "kind": kind,
                                  "seconds": round(time.perf_counter() - began, 2), "statements": statements[0],
                                  "slowest_batch_s": round(slowest[0], 2)}), flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("build", "measure"):
        p = sub.add_parser(name)
        target = p.add_mutually_exclusive_group(required=True)
        target.add_argument("--sqlite", help="Path of a SQLite file")
        target.add_argument("--dsn", help="ODBC connection string for SQL Server or Azure SQL")
        p.add_argument("--schema", default=None, help="Source schema (SQL Server)")
        if name == "build":
            p.add_argument("--profile", choices=sorted(scale_fixture.PROFILES), default="reference")
        else:
            p.add_argument("--batch", type=int, nargs="+", default=[50, 200, 500])
            p.add_argument("--workers", type=int, nargs="+", default=[1, 4])
    args = parser.parse_args()
    {"build": build, "measure": measure}[args.command](args)


if __name__ == "__main__":
    main()
