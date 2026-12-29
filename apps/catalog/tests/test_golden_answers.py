"""Answers that must not change when the catalog's object format changes.

Each case pins the result of a business question on the seeded licensing data: the chosen dataset,
the output column keys, the row count and a digest of the sorted rows. Plan JSON is deliberately not
pinned, so the planner's internal shape can change while the answers stay the same.
"""

import hashlib
import json

import pytest

from ihub_semantic import store
from ihub_semantic.runtime import ask

LICENSE_COLUMNS = ["license_id", "license_number", "state", "status", "holder_key"]
CONTRACT_COLUMNS = ["contract_id", "holder_key", "contract_type", "status"]

CASES = [
    ("producer_licensing", "Fetch me licenses for A2345678", "licenses", LICENSE_COLUMNS, 3, "07c37482ce233412"),
    ("producer_licensing", "How many licenses by state", "licenses", ["state", "count"], 5, "8de32b3f3ebf5289"),
    ("producer_licensing", "Terminated licenses in Pennsylvania", "licenses", LICENSE_COLUMNS, 4, "28302e4b1be4ab01"),
    ("producer_licensing", "Licenses in Pennsylvania", "licenses", LICENSE_COLUMNS, 29, "20d13d4b88f5f07d"),
    ("producer_licensing", "Licenses not terminated in Ohio", "licenses", LICENSE_COLUMNS, 95, "9b3fa8c5ea4fb3e1"),
    ("producer_licensing", "How many licenses", "licenses", ["count"], 1, "07b8def503a40f4f"),
    ("producer_licensing", "How many producers by home state", "producers", ["home_state", "count"], 5,
     "fb40fcb9a8045b14"),
    ("contracting", "Contracts for A2345678", "contracts", CONTRACT_COLUMNS, 2, "cb5b77a850e9843a"),
    ("contracting", "How many contracts by contract type", "contracts", ["contract_type", "count"], 2,
     "36ee481cc5b81811"),
    ("contracting", "Terminated contracts", "contracts", CONTRACT_COLUMNS, 20, "454b1fa99bd2bcf1"),
]


def rows_digest(rows: list) -> str:
    lines = sorted(json.dumps(row, default=str) for row in rows)
    return hashlib.sha1("\n".join(lines).encode()).hexdigest()[:16]


@pytest.mark.parametrize("domain,question,dataset,columns,count,digest", CASES, ids=[c[1] for c in CASES])
def test_golden_answer(domain, question, dataset, columns, count, digest):
    result = ask(question, store.published_model(), domain)
    assert not result.get("error"), result.get("error")
    assert (result.get("query") or result["plan"])["dataset"] == dataset
    assert [c["key"] for c in result["columns"]] == columns
    assert result["row_count"] == count
    assert rows_digest(result["rows"]) == digest
