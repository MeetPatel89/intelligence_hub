"""Generate a producer licensing fixture from the reference pack. No database connection required."""
import argparse
import csv
import hashlib
import json
from collections import Counter
from dataclasses import asdict
from datetime import date
from pathlib import Path

from .evaluation import cases
from .fixtures import generate
from .reference import (
    AGENT, AGENT_STATUS, DDL, FIRM, FIRM_STATUS, LIC, PACK, STATES, STATUS, TABLES, VOCAB,
    Config, code_registry, fields,
)
from .sql import write_load, write_verification
from .validate import validate


def write_json(path, value):
    path.write_text(json.dumps(value, indent=2, default=lambda item: item.isoformat()) + "\n", encoding="utf-8")


def digest(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def emit(cfg, out):
    rows = generate(cfg)
    scenarios = validate(cfg, rows)
    evaluations = cases(cfg, rows)
    out.mkdir(parents=True, exist_ok=True)
    counts = {table: len(records) for table, records in rows.items()}
    for table, records in rows.items():
        with (out / f"{table}.csv").open("w", encoding="utf-8", newline="") as f:
            writer = csv.DictWriter(f, fieldnames=fields(table), lineterminator="\n")
            writer.writeheader()
            for row in records:
                writer.writerow({k: (r"\N" if v is None else v.isoformat() if isinstance(v, date) else v)
                                 for k, v in row.items()})
    write_load(out / "load.sql", rows)
    write_verification(out / "verify.sql", cfg, rows, evaluations)
    write_json(out / "evaluations.json", evaluations)
    nulls = {t: {col: sum(r[col] is None for r in rows[t]) for col in fields(t)} for t in TABLES}
    frequencies = {}
    for table, cols in ((LIC, (STATUS, "LIC_JURIS_ID_C", "DO_NOT_RENEW_I", "HOME_STATE_C", "RESI_JURIS_I")),
                        (FIRM, (FIRM_STATUS,)), (AGENT, (AGENT_STATUS, "PRINCIPAL_YN"))):
        for col in cols:
            frequencies[f"{table}.{col}"] = dict(sorted(Counter("NULL" if r[col] is None else str(r[col])
                                                                 for r in rows[table]).items()))
    report = dict(generator_validation="passed", row_counts=counts, null_counts=nulls,
                  null_rates={t: {k: round(n/counts[t], 4) for k, n in ns.items()} for t, ns in nulls.items()},
                  domain_frequencies=frequencies, duplicate_key_violations=0, orphan_reference_violations=0,
                  errors=[], sql_verification="Run verify.sql against the loaded database.")
    write_json(out / "validation.json", report)
    artifacts = [*(f"{t}.csv" for t in TABLES), "load.sql", "verify.sql", "evaluations.json", "validation.json"]
    manifest = dict(config=asdict(cfg), row_counts=counts, load_order=TABLES, scenarios=scenarios,
                    source_sha256={DDL.name: digest(DDL), "02_value_mappings.json": digest(PACK / "02_value_mappings.json")},
                    registry=code_registry(cfg.states), synthetic_contract_vocabulary=VOCAB,
                    assumptions=[
                        "Appendix C supplies numeric license literals. The baseline license subset and weights are synthetic.",
                        "Appendix S supplies contract statuses. Storage encoding per column and use for firm headers are fixture choices.",
                        "Producer type is identified by PRODUCER_KEY.PRODUCER_IND_ID: 1001 Agent, 1002 Agency. Both use generated digit-only user IDs.",
                        "License line IDs and header IDs are globally unique here. LOAs join by line ID and then jurisdiction/code.",
                        "Individual contracts link to headers by agency contract ID. Agency internal codes come from the numeric agency user ID.",
                        "LOA product lines and producer types, date policies and all distributions are synthetic. Appointment IDs are NULL.",
                        "The loader preserves the two fixed indicator IDs with IDENTITY_INSERT. SQL Server allocates the other identities.",
                    ], sha256={name: digest(out / name) for name in artifacts})
    write_json(out / "manifest.json", manifest)
    return counts


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True, help="Directory for the seven CSVs, scripts and reports")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--as-of", type=date.fromisoformat, default=date(2026, 1, 1), metavar="YYYY-MM-DD")
    parser.add_argument("--scale", choices=("default", "smoke"), default="default")
    parser.add_argument("--individuals", type=int, help="Override scale (minimum 7)")
    parser.add_argument("--agencies", type=int, help="Override scale (minimum 4)")
    parser.add_argument("--jurisdictions", default=",".join(STATES), help="Comma-separated subset of " + ",".join(STATES))
    parser.add_argument("--profile", choices=("baseline", "fanout"), default="baseline")
    for role in ("agent", "firm"):
        parser.add_argument(f"--{role}-encoding", choices=("id_string", "description"), default="id_string")
    args = parser.parse_args()
    individuals, agencies = (24, 10) if args.scale == "smoke" else (1000, 100)
    try:
        cfg = Config(seed=args.seed, as_of=args.as_of,
                     individuals=individuals if args.individuals is None else args.individuals,
                     agencies=agencies if args.agencies is None else args.agencies,
                     states=tuple(s.strip().upper() for s in args.jurisdictions.split(",")),
                     profile=args.profile, agent_encoding=args.agent_encoding, firm_encoding=args.firm_encoding)
        print(json.dumps(emit(cfg, args.output), indent=2))
    except (OSError, ValueError) as exc:
        parser.exit(1, f"Generation failed: {exc}\n")


if __name__ == "__main__":
    main()
