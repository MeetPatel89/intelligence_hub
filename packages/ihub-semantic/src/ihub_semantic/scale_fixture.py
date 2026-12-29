"""A generated source schema at production scale, and a catalog modelled on it, for the scale checks.

`schema` lays out a deterministic schema with the variety production databases have: wide tables, composite
keys, a table most others refer to, self references, tables without a key, unique and filtered unique indexes,
long, mixed-case and spaced names, and views. Two small tables hold rows with known duplicates and orphans for
the data checks. `build` creates it on any SQLAlchemy connection, SQLite or SQL Server; `cached_sqlite` builds a
SQLite copy once per machine. `catalog_elements` models part of it as a catalog of the reference size and
`publish` writes that catalog straight into the catalog database.

The profiles count tables and views together, and columns of tables. See docs/scale.md for the reference scale.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import random
import tempfile

import sqlalchemy as sa

PROFILES = {"tiny": (60, 600), "small": (1_200, 15_000), "reference": (10_000, 150_000)}
DATASETS, FIELDS, RELATIONSHIPS, TESTS = 500, 7_500, 600, 100
HUB, PARENT, CHILD = "HUB_PARTY", "ROWS_PARENT", "ROWS_CHILD"
PARENT_ROWS, CHILD_ROWS, ORPHAN_PARENTS = 2_000, 10_000, 100
# Children point at parents 1 to PARENT_ROWS + ORPHAN_PARENTS in turn, so these point at no parent.
ORPHAN_CHILDREN = sum(1 for i in range(1, CHILD_ROWS + 1) if i % (PARENT_ROWS + ORPHAN_PARENTS) >= PARENT_ROWS)
DOMAIN = "scale"

_PREFIXES = ("SALES", "FIN", "HR", "OPS", "CRM", "INV", "LOG", "MKT", "RISK", "PAY")
_NOUNS = ("ORDER", "ACCOUNT", "LEDGER", "POLICY", "CLAIM", "SHIPMENT", "INVOICE", "CONTACT", "ASSET", "EVENT")
_FILL = ("int", "str", "num", "date", "str", "code", "dt", "bool")
_TYPES = {"int": lambda: sa.Integer(), "str": lambda: sa.String(64), "code": lambda: sa.String(16),
          "num": lambda: sa.Numeric(18, 2), "date": lambda: sa.Date(), "dt": lambda: sa.DateTime(),
          "bool": lambda: sa.Boolean()}


def _name(i: int) -> str:
    base = f"{_PREFIXES[i % len(_PREFIXES)]}_{_NOUNS[(i // len(_PREFIXES)) % len(_NOUNS)]}_{i:05d}"
    if i % 499 == 17:
        return base.replace("_", " ")
    if i % 97 == 13:
        return (base + "_" + "HISTORY_SNAPSHOT_" * 8)[:120]
    if i % 10 == 6:
        return "_".join(part.capitalize() for part in base.split("_"))
    return base


def layout(tables: int, columns: int, seed: int = 7) -> dict:
    """The schema as plain data: {"tables": [{name, columns: [(name, type)], pk, fks, unique}], "views": [...]}.

    `fks` are (columns, table, ref_columns); `unique` are (columns, filtered). Column counts sum to about
    `columns`: a table whose keys and references need more columns than its share keeps them all."""
    rng = random.Random(seed)
    views = max(1, tables // 100)
    physical = tables - views
    specs: list[dict] = []
    fixed = {0: HUB, 1: PARENT, 2: CHILD}
    count = max(2, physical // 100)
    wide = sorted({3 + k * (physical - 3) // count for k in range(count)})
    sizes = {wide[0]: min(1000, columns // 15), wide[1]: min(400, columns // 30)} | \
        {i: rng.randint(100, 300) for i in wide[2:]}
    fixed_cols = {0: 4, 1: 3, 2: 3}
    budget = columns - sum(sizes.values()) - sum(fixed_cols.values())
    normal = [i for i in range(physical) if i not in sizes and i not in fixed]
    per, extra = divmod(budget, len(normal))
    if per < 4:
        raise ValueError(f"{columns} columns are too few for {tables} tables")
    width = {i: per + (1 if n < extra else 0) for n, i in enumerate(normal)} | sizes | fixed_cols
    hub_refs = set(rng.sample(normal, min(len(normal), max(physical // 20, 250))))
    composite: list[int] = []
    keyed: list[int] = [0]
    for i in range(physical):
        name = fixed.get(i) or _name(i)
        cols: list[tuple[str, str]] = []
        pk: list[str] = []
        fks: list[tuple[list[str], str, list[str]]] = []
        unique: list[tuple[list[str], bool]] = []
        if i == 0:
            cols, pk = [("PARTY_ID", "int"), ("PARTY_NAME", "str"), ("PARTY_TYPE", "code"), ("CREATED_AT", "dt")], ["PARTY_ID"]
        elif i == 1:
            cols, pk = [("PARENT_ID", "int"), ("CODE", "code"), ("STATUS", "code")], ["PARENT_ID"]
        elif i == 2:
            cols, pk = [("CHILD_ID", "int"), ("PARENT_ID", "int"), ("STATUS", "code")], ["CHILD_ID"]
        else:
            if i % 20 == 7:
                cols, pk = [("REGION_CODE", "code"), ("ITEM_NO", "int")], ["REGION_CODE", "ITEM_NO"]
                composite.append(i)
            elif i % 33 != 5:
                cols, pk = [("ID", "int")], ["ID"]
            if i in hub_refs:
                cols.append(("PARTY_ID", "int"))
                fks.append((["PARTY_ID"], HUB, ["PARTY_ID"]))
            if pk == ["ID"] and len(keyed) > 1 and rng.random() < 0.6:
                for ref in {rng.choice(keyed[1:]) for _ in range(rng.randint(1, 2))}:
                    ref_name = specs[ref]["name"]
                    col = f"REF_{ref:05d}_ID"
                    cols.append((col, "int"))
                    fks.append(([col], ref_name, ["ID"]))
            if i % 40 == 9 and composite:
                target = specs[composite[-1]]["name"]
                cols += [("REF_REGION_CODE", "code"), ("REF_ITEM_NO", "int")]
                fks.append((["REF_REGION_CODE", "REF_ITEM_NO"], target, ["REGION_CODE", "ITEM_NO"]))
            if i % 50 == 11 and pk == ["ID"]:
                cols.append(("PARENT_ID", "int"))
                fks.append((["PARENT_ID"], name, ["ID"]))
            if i % 25 == 4 or i % 50 == 29:
                cols.append(("CODE", "code"))
                unique.append((["CODE"], i % 50 == 29))
            n = 0
            while len(cols) < width[i]:
                n += 1
                kind = _FILL[(i + n) % len(_FILL)]
                cols.append((f"{kind.upper()}_{n:04d}", kind))
            if pk == ["ID"]:
                keyed.append(i)
        specs.append({"name": name, "columns": cols, "pk": pk, "fks": fks, "unique": unique})
    shown = [s for s in specs[3:] if s["pk"]][:views]
    view_specs = [{"name": f"V_{s['name'][:100]}", "table": s["name"], "columns": [c for c, _ in s["columns"][:3]]}
                  for s in shown]
    return {"tables": specs, "views": view_specs}


def schema(plan: dict, namespace: str | None = None) -> sa.MetaData:
    m = sa.MetaData(schema=namespace)
    prefix = f"{namespace}." if namespace else ""
    for t, spec in enumerate(plan["tables"]):
        cols = [sa.Column(c, _TYPES[kind](), primary_key=c in spec["pk"], autoincrement=False,
                          nullable=c not in spec["pk"]) for c, kind in spec["columns"]]
        constraints = [sa.ForeignKeyConstraint(local, [f"{prefix}{ref}.{c}" for c in remote], name=f"FK_{t:05d}_{n}")
                       for n, (local, ref, remote) in enumerate(spec["fks"])]
        table = sa.Table(spec["name"], m, *cols, *constraints)
        for n, (local, filtered) in enumerate(spec["unique"]):
            where = table.c[local[0]] > "" if filtered else None
            sa.Index(f"UX_{t:05d}_{n}", *(table.c[c] for c in local), unique=True,
                     sqlite_where=where, mssql_where=where)
    return m


def build(conn, plan: dict, namespace: str | None = None) -> None:
    """Create the schema, its views and the rows of the row-bearing tables on `conn`, in its transaction."""
    if namespace and not sa.inspect(conn).has_schema(namespace):
        conn.execute(sa.schema.CreateSchema(namespace))
    metadata = schema(plan, namespace)
    metadata.create_all(conn, checkfirst=False)
    quote = conn.dialect.identifier_preparer.quote
    qualify = (lambda n: f"{quote(namespace)}.{quote(n)}") if namespace else quote
    for view in plan["views"]:
        conn.exec_driver_sql(f"CREATE VIEW {qualify(view['name'])} AS SELECT "
                             f"{', '.join(quote(c) for c in view['columns'])} FROM {qualify(view['table'])}")
    parent, child = metadata.tables[f"{namespace}.{PARENT}" if namespace else PARENT], \
        metadata.tables[f"{namespace}.{CHILD}" if namespace else CHILD]
    # One code in a hundred repeats, and ORPHAN_CHILDREN children point at a parent that does not exist.
    conn.execute(parent.insert(), [{"PARENT_ID": i, "CODE": f"C{i % (PARENT_ROWS - PARENT_ROWS // 100)}",
                                    "STATUS": "AIX"[i % 3]} for i in range(1, PARENT_ROWS + 1)])
    conn.execute(child.insert(), [{"CHILD_ID": i, "PARENT_ID": i % (PARENT_ROWS + ORPHAN_PARENTS) + 1,
                                   "STATUS": "AI"[i % 2]} for i in range(1, CHILD_ROWS + 1)])


def _digest(profile: str) -> str:
    text = Path(__file__).read_text(encoding="utf-8") + json.dumps(PROFILES[profile]) + sa.__version__
    return hashlib.sha256(text.encode()).hexdigest()[:16]


def cached_sqlite(profile: str = "small") -> Path:
    """A SQLite file holding the profile's schema, built on first use and kept in the temp directory.

    The name carries a digest of this module and the profile, so changing either builds a new file. Read it in
    place; copy it before writing to it."""
    path = Path(tempfile.gettempdir()) / f"ihub-scale-{profile}-{_digest(profile)}.db"
    if path.exists():
        return path
    partial = path.with_suffix(f".{os.getpid()}.tmp")
    partial.unlink(missing_ok=True)
    engine = sa.create_engine(f"sqlite:///{partial}")
    try:
        with engine.begin() as conn:
            conn.exec_driver_sql("PRAGMA journal_mode=OFF")
            build(conn, layout(*PROFILES[profile]))
    finally:
        engine.dispose()
    os.replace(partial, path)
    return path


def catalog_elements(tables: list[dict], foreign_keys: list[dict], domain: str = DOMAIN) -> list[tuple[str, dict]]:
    """A catalog of the reference size modelled on discovered `tables`: (kind, body) pairs, domain first.

    Datasets cover the hub, the row-bearing tables, the 400-column table, tables that refer to the hub (so the hub
    holds 200 relationships) and enough others to reach about `FIELDS` fields. Relationships come from the
    foreign keys, as publishing a table would seed them, plus one declared between the row-bearing tables."""
    from .extract import discovered_dataset, discovered_relationships
    from .model import Model

    by_name = {t["name"]: t for t in tables}
    referring = [k["table"] for k in foreign_keys if k["ref_table"] == HUB and k["table"] in by_name]
    widest = sorted((t for t in tables if 300 <= len(t["columns"]) <= 500), key=lambda t: t["name"])
    chosen: dict[str, None] = dict.fromkeys([HUB, PARENT, CHILD] + [t["name"] for t in widest[:1]])
    chosen |= dict.fromkeys(sorted(referring)[:210])
    fields = sum(len(by_name[n]["columns"]) for n in chosen)
    wide = sorted((t for t in tables if 100 <= len(t["columns"]) < 300 and t["name"] not in chosen),
                  key=lambda t: t["name"])
    rest = sorted((t for t in tables if len(t["columns"]) < 100 and t["name"] not in chosen), key=lambda t: t["name"])
    average = sum(len(t["columns"]) for t in rest[:200]) / max(1, min(200, len(rest)))
    while len(chosen) < DATASETS and (wide or rest):
        short = FIELDS - fields - (DATASETS - len(chosen) - 1) * average
        t = wide.pop(0) if wide and short > 100 else (rest or wide).pop(0)
        chosen[t["name"]] = None
        fields += len(t["columns"])
    model = Model({"domain": {domain: {"name": domain, "label": "Scale"}}})
    datasets = []
    for name in chosen:
        ds = discovered_dataset(by_name[name], domain, model)
        ds["row_meaning"] = f"One row per {ds['label'].lower()}"
        model.put("dataset", ds["name"], ds)
        datasets.append(ds)
    keys_by_table: dict[str, list[dict]] = {}
    for k in foreign_keys:
        if k["table"] in chosen and k["ref_table"] in chosen:
            keys_by_table.setdefault(k["table"], []).append(k)
    relationships: list[dict] = []
    order = [HUB] + [n for n in chosen if n != HUB]
    for name in order:
        if len(relationships) >= RELATIONSHIPS - 1:
            break
        ds = next(d for d in datasets if d["source"] == name)
        keys = keys_by_table.get(name, []) + ([k for t in chosen for k in keys_by_table.get(t, [])
                                               if k["ref_table"] == HUB] if name == HUB else [])
        for found in discovered_relationships(model, ds["name"], keys):
            body = found["body"]
            model.put("relationship", body["name"], body)
            relationships.append(body)
            if len(relationships) >= RELATIONSHIPS - 1:
                break
    # Few foreign keys join two modelled tables, so declare the rest the way a modeller joins tables by hand: a
    # dataset's integer field to the next keyed dataset's key.
    keyed = [d for d in datasets if d["primary_key"] == ["id"] and d["source"] != HUB]
    joined = {(r["from"], r["to"]) for r in relationships}
    for frm, to in zip(keyed, keyed[1:] + keyed[:1]):
        if len(relationships) >= RELATIONSHIPS - 1:
            break
        field = next((f["name"] for f in frm["fields"] if f["name"].startswith("int_")), None)
        if not field or (frm["name"], to["name"]) in joined:
            continue
        body = {"name": f"{frm['name']}_{field}_to_{to['name']}"[:120], "domain": domain,
                "label": f"{frm['label']} to {to['label']}", "from": frm["name"], "to": to["name"],
                "from_columns": [field], "to_columns": ["id"], "cardinality": "many_to_one"}
        model.put("relationship", body["name"], body)
        relationships.append(body)
    parent, child = (next(d for d in datasets if d["source"] == n) for n in (PARENT, CHILD))
    declared = {"name": "rows_child_to_rows_parent", "domain": domain, "label": "Child to parent",
                "from": child["name"], "to": parent["name"], "from_columns": ["parent_id"],
                "to_columns": ["parent_id"], "cardinality": "many_to_one"}
    relationships.append(declared)
    tests = [{"name": f"scale_test_{n:03d}", "domain": domain, "question": f"List {ds['label'].lower()}",
              "expects": {"dataset": ds["name"]}, "origin": "seed"}
             for n, ds in enumerate(datasets[:TESTS])]
    return ([("domain", model.get("domain", domain))] + [("dataset", d) for d in datasets]
            + [("relationship", r) for r in relationships] + [("test", t) for t in tests])


def publish(elements: list[tuple[str, dict]], user: str = "system") -> int:
    """Write `elements` as one published version of the catalog without going through proposals, which would merge
    each of them into a growing draft. The catalog database must exist (`store.init`). Returns the version."""
    from . import store
    from .db import catalog_conn, changed
    from .models import normalize
    from .storage import tables as T

    version = store.published_version() + 1
    ts = store.now()
    cs_id = store.new_id("cs")
    bodies = [(kind, body["name"], json.dumps(normalize(kind, body))) for kind, body in elements]
    with catalog_conn() as c:
        # Whole batches, not a statement for each element: a reference catalog is tens of thousands of rows.
        c.upsert(T.elements, [{"kind": kind, "id": name, "body": text, "revision": 1, "version": version,
                               "updated_at": ts, "updated_by": user} for kind, name, text in bodies])
        c.insert(T.element_history, [{"kind": kind, "id": name, "revision": 1, "version": version, "body": text,
                                      "change_set_id": cs_id, "changed_at": ts, "changed_by": user}
                                     for kind, name, text in bodies])
        c.execute(T.change_sets.insert().values(
            id=cs_id, title="Scale catalog", description="Generated for the scale checks", status="published",
            created_by=user, created_at=ts, base_version=version - 1, published_version=version, reviews="[]"))
        c.execute(T.versions.insert().values(version=version, change_set_id=cs_id, title="Scale catalog",
                                             published_at=ts, published_by=user))
    changed(published=version)
    return version
