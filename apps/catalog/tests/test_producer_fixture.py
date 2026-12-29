"""Regression cases for the standalone fixture of the seven producer tables.

The fixture is generated from a reference pack, `data_reference_artefacts/`, which is not in the repository.
Where the pack is absent, as on a clean checkout, these tests are skipped and say so."""
import csv
import json
import sqlite3
from dataclasses import replace
from datetime import date
from pathlib import Path

import pytest

# `samples.producer_licensing.reference` reads the pack when it is imported, so ask before importing it.
if not (Path(__file__).resolve().parents[3] / "data_reference_artefacts" / "producer_synthetic_data_reference_pack"
        / "02_value_mappings.json").is_file():
    pytest.skip("the producer reference pack (data_reference_artefacts/) is not in this checkout",
                allow_module_level=True)

from samples.producer_licensing.fixtures import generate  # noqa: E402
from samples.producer_licensing.generate import emit  # noqa: E402
from samples.producer_licensing.reference import (  # noqa: E402
    AGENT, AGENT_STATUS, DDL, FIRM, FIRM_STATUS, IND, IND_ID, KEY, ROOT, USER, LIC, LINE, LOA, PACK, STATUS, TABLES,
    Config, fields,
)
from samples.producer_licensing.validate import validate  # noqa: E402

SMOKE = Config(individuals=24, agencies=10)
BUNDLE = ROOT / "samples" / "producer_licensing" / "baseline"


def test_default_bundle_reproduces_every_file(tmp_path):
    assert DDL.read_bytes() == (PACK / "00_schema.sql").read_bytes()
    emit(Config(), tmp_path)
    assert {p.name for p in tmp_path.iterdir()} == {p.name for p in BUNDLE.iterdir()}
    for path in tmp_path.iterdir():
        assert path.read_bytes() == (BUNDLE / path.name).read_bytes(), path.name
    assert generate(SMOKE) != generate(replace(SMOKE, seed=17))


@pytest.mark.parametrize("cfg", [
    SMOKE,
    replace(SMOKE, profile="fanout", firm_encoding="description", as_of=date(2024, 2, 29)),
    replace(SMOKE, agent_encoding="description", states=("TX",), individuals=7, agencies=4, seed=154),
])
def test_expected_answers_match_queries_on_serialized_data(cfg, tmp_path):
    emit(cfg, tmp_path)
    # SQLite is a local SQL oracle for the portable SELECTs. SQL Server runs the deployable scripts.
    con = sqlite3.connect(":memory:")
    con.execute("ATTACH ':memory:' AS dbo")
    try:
        for table in TABLES:
            cols = fields(table)
            with (tmp_path / f"{table}.csv").open(newline="") as f:
                reader = csv.DictReader(f)
                assert reader.fieldnames == cols
                con.execute(f"CREATE TABLE dbo.[{table}] (" + ", ".join(f"[{c}]" for c in cols) + ")")
                values = ([None if r[c] == r"\N" else int(r[c]) if c in (LINE, STATUS, IND_ID) else r[c] for c in cols]
                          for r in reader)
                con.executemany(f"INSERT INTO dbo.[{table}] VALUES (" + ",".join("?" for _ in cols) + ")", values)
        answers = {}
        for item in json.loads((tmp_path / "evaluations.json").read_text()):
            assert con.execute(item["metadata"]["reference_sql"]).fetchone() == (item["expectedOutput"],), item["id"]
            answers[item["id"]] = item["expectedOutput"]
        assert answers["terminated_lines"] > answers["terminated_producers"] > 0
        assert answers["agency_contracts"] > answers["agency_individuals"] > 0
        assert answers["authority_history"] > answers["authority_lines"] > 0
        assert answers["only_removed"] > 0 and answers["no_loa"] > 0
        assert answers["indicator_licensed_contracted"] > 0
    finally:
        con.close()


def test_producer_types_and_digit_only_keys():
    rows = generate(SMOKE)
    assert {r[IND_ID]: r["PRODUCER_SHORT_NAME"] for r in rows[IND]} == {1001: "Agent", 1002: "Agency"}
    roles = {r[USER]: r[IND_ID] for r in rows[KEY]}
    assert len(roles) == SMOKE.individuals + SMOKE.agencies
    assert all(code.isascii() and code.isdigit() for code in roles)
    for table, expected in ((LIC, 1001), (AGENT, 1001), (FIRM, 1002)):
        assert all(roles[r[USER]] == expected for r in rows[table])


@pytest.mark.parametrize(("mutation", "error"), [
    ("duplicate_pk", "Duplicate"), ("duplicate_nullable_tuple", "Duplicate"),
    ("cross_state", "code/state"), ("orphan_line", "Orphan LOA"), ("wrong_license_status", "status domain"),
    ("wrong_agent_status", "status domain"), ("wrong_firm_status", "status domain"),
    ("alpha_key", "numeric producer"), ("wrong_indicator", "indicator mapping"),
    ("wrong_role", "Agent/Agency counts"), ("oversize", "invalid LIC_NOTES"), ("wrong_renewal", "date policy"),
])
def test_invalid_fixture_is_rejected(mutation, error):
    rows = generate(SMOKE)
    if mutation == "duplicate_pk":
        rows[LIC].append(rows[LIC][0])
    elif mutation == "duplicate_nullable_tuple":
        rows[LOA].append(rows[LOA][0])
    elif mutation == "cross_state":
        rows[LOA][0]["PROMPT_BUS_CODE"] = "LOA_TX_SYN_LIFE"
    elif mutation == "orphan_line":
        rows[LOA][0][LINE] = 9999999999
    elif mutation == "wrong_license_status":
        rows[LIC][0][STATUS] = 93874864
    elif mutation == "wrong_agent_status":
        rows[AGENT][0][AGENT_STATUS] = "7011"
    elif mutation == "wrong_firm_status":
        rows[FIRM][0][FIRM_STATUS] = "Completed"
    elif mutation == "alpha_key":
        rows[KEY][0][USER] = "A001"
    elif mutation == "wrong_indicator":
        rows[IND][0]["PRODUCER_SHORT_NAME"], rows[IND][1]["PRODUCER_SHORT_NAME"] = "Agency", "Agent"
    elif mutation == "wrong_role":
        rows[KEY][0][IND_ID] = 1002
    elif mutation == "oversize":
        rows[LIC][0]["LIC_NOTES"] = "a" * 401
    elif mutation == "wrong_renewal":
        rows[LIC][0]["RENEWAL_DATE_D"] = date(2001, 1, 1)
    with pytest.raises(ValueError, match=error):
        validate(SMOKE, rows)
