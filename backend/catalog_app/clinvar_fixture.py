"""Portable DDL and transactional loading for the bundled ClinVar snapshot."""

import csv
import hashlib
import io
import json
from pathlib import Path

import sqlalchemy as sa
from sqlalchemy.dialects import mssql

from .config import ROOT
from .sources import SqlSource

BUNDLE = ROOT / "samples" / "clinvar"


def schema(namespace=None):
    m = sa.MetaData(schema=namespace)

    def string(size):
        # XML literals are case-sensitive, including under a case-insensitive server default.
        return sa.Unicode(size).with_variant(mssql.NVARCHAR(size, collation="Latin1_General_100_BIN2"), "mssql")

    sa.Table("variants", m,
             sa.Column("variation_id", sa.Integer, primary_key=True, autoincrement=False),
             sa.Column("vcv_accession", string(24), nullable=False),
             sa.Column("vcv_version", sa.Integer, nullable=False),
             sa.Column("gene", string(24), nullable=False),
             sa.Column("preferred_name", string(512), nullable=False),
             sa.Column("variant_type", string(100), nullable=False))
    sa.Table("conditions", m,
             sa.Column("condition_id", string(64), primary_key=True),
             sa.Column("preferred_name", string(512), nullable=False))
    sa.Table("interpretations", m,
             sa.Column("rcv_accession", string(24), primary_key=True),
             sa.Column("rcv_version", sa.Integer, nullable=False),
             sa.Column("variation_id", sa.Integer, sa.ForeignKey("variants.variation_id"), nullable=False),
             sa.Column("classification", string(256)),
             sa.Column("review_status", string(256)))
    sa.Table("interpretation_conditions", m,
             sa.Column("rcv_accession", string(24), sa.ForeignKey("interpretations.rcv_accession"), primary_key=True),
             sa.Column("condition_id", string(64), sa.ForeignKey("conditions.condition_id"), primary_key=True))
    sa.Table("submissions", m,
             sa.Column("scv_accession", string(24), primary_key=True),
             sa.Column("scv_version", sa.Integer, nullable=False),
             sa.Column("rcv_accession", string(24), sa.ForeignKey("interpretations.rcv_accession"), nullable=False),
             sa.Column("submitter", string(512)),
             sa.Column("classification", string(256)),
             sa.Column("review_status", string(256)))
    return m


def read_bundle(metadata, directory=BUNDLE):
    manifest = json.loads((directory / "manifest.json").read_text(encoding="utf-8"))
    data = {}
    for table in metadata.sorted_tables:
        raw = (directory / f"{table.name}.csv").read_bytes()
        expected = manifest["tables"][table.name]
        if hashlib.sha256(raw).hexdigest() != expected["sha256"]:
            raise ValueError(f"Checksum mismatch for {table.name}.csv")
        csv_rows = csv.DictReader(io.StringIO(raw.decode("utf-8"), newline=""))
        if csv_rows.fieldnames != list(table.columns.keys()):
            raise ValueError(f"Unexpected columns in {table.name}.csv")
        rows = []
        for item in csv_rows:
            row = {}
            for col in table.columns:
                value = item[col.name]
                row[col.name] = int(value) if isinstance(col.type, sa.Integer) else value or None
            rows.append(row)
        if len(rows) != expected["rows"]:
            raise ValueError(f"Incorrect row count for {table.name}.csv")
        data[table.name] = rows
    return data


def _verify(conn, metadata, data):
    ins = sa.inspect(conn)
    for table in metadata.sorted_tables:
        name, ns = table.name, table.schema
        cols = ins.get_columns(name, schema=ns)
        actual_cols = [(c["name"], c["nullable"], c["type"].compile(dialect=conn.dialect).lower()) for c in cols]
        expected_cols = [(c.name, c.nullable, c.type.compile(dialect=conn.dialect).lower()) for c in table.columns]
        pk = ins.get_pk_constraint(name, schema=ns)["constrained_columns"]
        actual_fks = {(tuple(fk["constrained_columns"]), fk["referred_schema"], fk["referred_table"],
                       tuple(fk["referred_columns"])) for fk in ins.get_foreign_keys(name, schema=ns)}
        expected_fks = {((f.parent.name,), f.column.table.schema, f.column.table.name, (f.column.name,))
                        for f in table.foreign_keys}
        if actual_cols != expected_cols or pk != list(table.primary_key.columns.keys()) or actual_fks != expected_fks:
            raise ValueError(f"Schema conflict in {name}. Check its columns, primary key and foreign keys.")
        rows = data[name]
        actual = conn.execute(sa.select(table).limit(len(rows) + 1)).all()
        expected = [tuple(row[c.name] for c in table.columns) for row in rows]
        if len(actual) != len(rows) or set(actual) != set(expected):
            raise ValueError(f"Data conflict in {name}. Contents differ from the bundled snapshot.")


def _existing(conn, metadata):
    ins = sa.inspect(conn)
    names = {t.name for t in metadata.tables.values()}
    ns = metadata.schema
    existing = set(ins.get_table_names(schema=ns)) & names
    if set(ins.get_view_names(schema=ns)) & names or (existing and existing != names):
        raise ValueError("Incomplete or conflicting ClinVar tables. Use an empty sample schema or the complete snapshot.")
    return bool(existing)


def load_sample(source: SqlSource):
    metadata = schema(source.schema)
    data = read_bundle(metadata)
    with source.load_transaction() as conn:
        exists = _existing(conn, metadata)
        if not exists:
            if source.schema and not sa.inspect(conn).has_schema(source.schema):
                conn.execute(sa.schema.CreateSchema(source.schema))
            metadata.create_all(conn, checkfirst=False)
            for table in metadata.sorted_tables:
                conn.execute(table.insert(), data[table.name])
        _verify(conn, metadata, data)
    return {"status": "verified" if exists else "loaded", "rows": {k: len(v) for k, v in data.items()}}


def verify_sample(source: SqlSource):
    metadata = schema(source.schema)
    with source.reader.connect() as conn:
        source.prepare_read(conn, 5)
        if not _existing(conn, metadata):
            raise ValueError("Missing ClinVar sample. Run python main.py load-sample with the loader connection.")
        _verify(conn, metadata, read_bundle(metadata))
