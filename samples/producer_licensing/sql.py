"""Render SQL Server load and read-only verification scripts."""
from datetime import date, datetime

from .reference import (
    AGENT, AGENT_STATUS, CONTRACT, FIRM, FIRM_STATUS, HEADER, IND, IND_ID, KEY, LIC,
    AGENT_IND, AGENCY_IND, PRODUCER_TYPES, LICENSE_CODES, LICENSE_WEIGHTS, LINE, LOA, MAP, STATUS, TABLES, USER, contract_codes, fields,
)


def literal(value):
    if value is None:
        return "NULL"
    if type(value) is int:
        return str(value)
    if isinstance(value, (date, datetime)):
        value = value.isoformat()
    return "'" + value.replace("'", "''") + "'"


def insert_statements(table, rows):
    cols = fields(table)
    prefix = f"INSERT INTO dbo.[{table}] (" + ", ".join(f"[{k}]" for k in cols) + ") VALUES"
    for start in range(0, len(rows), 250):
        tuples = []
        for row in rows[start:start+250]:
            values = [literal(row[col]) for col in cols]
            tuples.append("(" + ", ".join(values) + ")")
        yield prefix + "\n" + ",\n".join(tuples) + ";"


def write_load(out, rows):
    with out.open("w", encoding="utf-8", newline="\n") as f:
        f.write("-- Isolated fixture database. Create the seven tables once before running.\n"
                "SET NOCOUNT ON;\nSET XACT_ABORT ON;\nDECLARE @explicit_indicator_ids BIT = 0;\nBEGIN TRY\nBEGIN TRANSACTION;\n")
        for t in TABLES:
            f.write(f"IF EXISTS (SELECT 1 FROM dbo.[{t}] WITH (TABLOCKX, HOLDLOCK))\n"
                    f"    THROW 51000, 'Fixture load requires empty dbo.{t}.', 1;\n")
        for t in TABLES:
            if t == IND:
                f.write(f"SET IDENTITY_INSERT dbo.[{IND}] ON;\nSET @explicit_indicator_ids = 1;\n")
            for stmt in insert_statements(t, rows[t]):
                f.write(stmt + "\n")
            if t == IND:
                f.write(f"SET IDENTITY_INSERT dbo.[{IND}] OFF;\nSET @explicit_indicator_ids = 0;\n")
        f.write("COMMIT TRANSACTION;\nEND TRY\nBEGIN CATCH\n"
                "    IF XACT_STATE() <> 0 ROLLBACK TRANSACTION;\n"
                f"    IF @explicit_indicator_ids = 1 SET IDENTITY_INSERT dbo.[{IND}] OFF;\n    THROW;\nEND CATCH;\nGO\n")


def integrity_queries(cfg):
    tests = {}
    def duplicates(name, table, columns):
        tests[name] = (f"SELECT COUNT(*) FROM (SELECT 1 AS hit FROM dbo.{table} GROUP BY {columns} "
                       "HAVING COUNT(*) > 1) d")
    def orphan(name, child, parent, key, nullable=False):
        present = f"c.{key} IS NOT NULL AND " if nullable else ""
        tests[name] = (f"SELECT COUNT(*) FROM dbo.{child} c WHERE {present}"
                       f"NOT EXISTS (SELECT 1 FROM dbo.{parent} p WHERE p.{key}=c.{key})")
    tests["nondigit_producer_id"] = (f"SELECT COUNT(*) FROM dbo.{KEY} WHERE DATALENGTH({USER}) = 0 OR "
                                     f"DATALENGTH({USER}) <> LEN({USER}) OR {USER} COLLATE Latin1_General_100_BIN2 LIKE '%[^0-9]%'")
    for table, indicator in ((LIC, AGENT_IND), (AGENT, AGENT_IND), (FIRM, AGENCY_IND)):
        tests[f"wrong_producer_type_{table}"] = (f"SELECT COUNT(*) FROM dbo.{table} c JOIN dbo.{KEY} k "
                                                  f"ON k.{USER}=c.{USER} WHERE k.{IND_ID}<>{indicator}")
    orphan("orphan_indicator", KEY, IND, IND_ID)
    for table in (LIC, FIRM, AGENT):
        orphan(f"orphan_producer_{table}", table, KEY, USER)
    orphan("orphan_license_loa", LOA, LIC, LINE)
    orphan("orphan_header", AGENT, FIRM, HEADER, nullable=True)
    duplicates("duplicate_license_line", LIC, LINE)
    duplicates("duplicate_header", FIRM, HEADER)
    duplicates("duplicate_individual_contract", AGENT, CONTRACT)
    duplicates("duplicate_loa_tuple", LOA, f"{LINE}, AGENT_AGENCY_APPOINTMENT_ID_C, PROMPT_BUS_CODE, END_DATE")
    duplicates("duplicate_mapping_row", MAP, "State, RegEd_LOA_Codes, ProductLine, Producer_Type")
    if cfg.profile == "baseline":
        duplicates("duplicate_mapping_pair", MAP, "State, RegEd_LOA_Codes")
    tests["unexpected_appointment"] = f"SELECT COUNT(*) FROM dbo.{LOA} WHERE AGENT_AGENCY_APPOINTMENT_ID_C IS NOT NULL"
    tests["loa_state_mismatch"] = (
        f"SELECT COUNT(*) FROM dbo.{LOA} a JOIN dbo.{LIC} l ON l.{LINE}=a.{LINE} WHERE NOT EXISTS "
        f"(SELECT 1 FROM dbo.{MAP} m WHERE m.State=l.LIC_JURIS_ID_C AND m.RegEd_LOA_Codes=a.PROMPT_BUS_CODE)")
    for table, field, values in ((LIC, STATUS, [LICENSE_CODES[label] for label in LICENSE_WEIGHTS]),
                                  (AGENT, AGENT_STATUS, contract_codes(cfg.agent_encoding).values()),
                                  (FIRM, FIRM_STATUS, contract_codes(cfg.firm_encoding).values())):
        tests[f"out_of_domain_{field}"] = (
            f"SELECT COUNT(*) FROM dbo.{table} WHERE {field} NOT IN ({', '.join(literal(v) for v in values)})")
    return tests


def write_verification(path, cfg, rows, evaluations):
    checks = [(f"rows_{t}", len(rows[t]), f"SELECT COUNT(*) FROM dbo.[{t}]") for t in TABLES]
    for label, indicator in PRODUCER_TYPES.items():
        checks.append((f"type_{label}", 1, f"SELECT COUNT(*) FROM dbo.{IND} WHERE {IND_ID}={indicator} "
                                          f"AND PRODUCER_SHORT_NAME='{label}'"))
        checks.append((f"keys_{label}", cfg.individuals if indicator == AGENT_IND else cfg.agencies,
                       f"SELECT COUNT(*) FROM dbo.{KEY} WHERE {IND_ID}={indicator}"))
    checks.extend((name, 0, query) for name, query in integrity_queries(cfg).items())
    checks.extend((e["id"], e["expectedOutput"], e["metadata"]["reference_sql"]) for e in evaluations)
    with path.open("w", encoding="utf-8", newline="\n") as f:
        f.write("-- Read-only with respect to all target tables. Expected counts come from this fixture.\n"
                "SET NOCOUNT ON;\nDECLARE @results TABLE (test VARCHAR(100), expected BIGINT, actual BIGINT);\n")
        for key, expected, query in checks:
            f.write(f"INSERT INTO @results SELECT {literal(key)}, {expected}, ({query});\n")
        f.write("SELECT test, expected, actual, CASE WHEN actual = expected THEN 'PASS' ELSE 'FAIL' END AS result\n"
                "FROM @results ORDER BY test;\nIF EXISTS (SELECT 1 FROM @results WHERE actual <> expected OR actual IS NULL)\n"
                "    THROW 51001, 'Producer fixture verification failed. See mismatched counts.', 1;\nGO\n")
