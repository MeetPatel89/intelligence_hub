"""Storage contract and literal registries for the seven-table producer fixture."""
import json
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
REFERENCE = ROOT / "data_reference_artefacts"
PACK = REFERENCE / "producer_synthetic_data_reference_pack"
DDL = REFERENCE / "producer_licensing_ddl.sql"
MAPPINGS = json.loads((PACK / "02_value_mappings.json").read_text())
DOMAINS = MAPPINGS["domains"]
IND, KEY, MAP, LIC, LOA, FIRM, AGENT = (
    "PRODUCER_IND", "PRODUCER_KEY", "RegEd_LOA_Codes_Licenses", "PRODUCER_LICENSES",
    "PRODUCER_LOA", "AGENCY_CONTRACTS", "AGENT_CONTRACTS",
)
TABLES = (IND, KEY, MAP, LIC, LOA, FIRM, AGENT)
USER = "PRODUCER_USERID_C"
LINE = "AGENT_AGENCY_LIC_ID_C"
IND_ID = "PRODUCER_IND_ID"
PRODUCER_TYPES = {v["canonical_label"]: v["code"] for v in DOMAINS["producer_type"]["values"]}
AGENT_IND = PRODUCER_TYPES["Agent"]
AGENCY_IND = PRODUCER_TYPES["Agency"]
HEADER = "AGENCY_CONTRACT_ID"
CONTRACT = "INDIVIDUAL_CONTRACT_ID"
STATUS = "LIC_STATUS_C"
FIRM_STATUS = "FIRM_CONTRACT_STATUS"
AGENT_STATUS = "INDIVIDUAL_CONTRACT_STATUS"
STATES = ("AL", "CA", "FL", "GA", "NC", "NY", "TX", "VA")

# Relative frequencies among non-null statuses, from the generation spec.
LICENSE_WEIGHTS = {
    "Active": 48, "Terminated": 12, "Pending": 9, "Inactive": 7, "Approved": 5,
    "Rejected": 3, "Suspended": 3, "Withdrawn": 2, "Active - Renewing": 5,
    "Inactive - Renewing": 2, "Pending Termination": 2, "Active-Perpetual": 2,
}
CONTRACT_WEIGHTS = {
    "New": 8, "Interview Complete": 5, "Pending Signature": 8, "Signed Document Downloaded": 4,
    "BI Review": 4, "BI Completed": 4, "Rejected": 5, "Completed": 52, "Terminated": 10,
}
LICENSE_CODES = {v["canonical_label"]: v["code"] for v in DOMAINS["appointment_license_status"]["values"]}
FLAGS = {v["canonical_label"]: v["literal"] for v in DOMAINS["yes_no"]["values"]}
VOCAB = {
    "products": ["SYN_LIFE", "SYN_HEALTH", "SYN_PROPERTY"],
    "business_lines": ["SYN_PERSONAL", "SYN_COMMERCIAL", "SYN_GROUP"],
    "companies": ["SYN_CARRIER_01", "SYN_CARRIER_02", "SYN_CARRIER_03"],
    "contract_types": ["SYN_STANDARD", "SYN_LIMITED", "SYN_SPECIALTY"],
    "agent_types": ["SYN_DIRECT", "SYN_ASSOCIATE"], "firm_types": ["SYN_GENERAL", "SYN_REGIONAL"],
    "titles": ["SYN_ADVISER", "SYN_MANAGER", "SYN_BROKER"], "communication": ["Email", "Mail", "Portal"],
}


def contract_codes(encoding):
    field = {"id_string": "fixture_id_string", "description": "canonical_label"}[encoding]
    return {v["canonical_label"]: v[field] for v in DOMAINS["contract_status"]["values"]}


@dataclass(frozen=True)
class Config:
    seed: int = 42
    as_of: date = date(2026, 1, 1)
    individuals: int = 1000
    agencies: int = 100
    states: tuple[str, ...] = STATES
    profile: str = "baseline"
    agent_encoding: str = "id_string"
    firm_encoding: str = "id_string"

    def __post_init__(self):
        if self.individuals < 7 or self.agencies < 4:
            raise ValueError("Coverage requires at least 7 individuals and 4 agencies.")
        if not self.states or len(set(self.states)) != len(self.states) or set(self.states) - set(STATES):
            raise ValueError(f"Choose unique jurisdictions from {', '.join(STATES)}.")
        if self.profile not in ("baseline", "fanout"):
            raise ValueError("Choose baseline or fanout.")
        if any(e not in ("id_string", "description") for e in (self.agent_encoding, self.firm_encoding)):
            raise ValueError("Choose id_string or description for each contract status column.")
        if not 1760 <= self.as_of.year <= 9997:
            raise ValueError("Choose an as-of year from 1760 to 9997 to fit SQL DATETIME and renewal dates.")


@dataclass(frozen=True)
class Column:
    name: str
    type: str
    length: int | None
    required: bool
    identity: bool


def read_schema():
    """Read the column declarations of the reference pack's fixed-format T-SQL DDL."""
    result = {}
    for name, body in re.findall(r"CREATE TABLE \[dbo\]\.\[(\w+)\] \((.*?)\n\);", DDL.read_text(), re.S):
        columns = []
        for line in body.splitlines():
            match = re.match(r"\s*\[(\w+)\]\s+(\w+)(?:\s*\(\s*(\d+|MAX)\s*\))?\s+(.*)", line)
            if match:
                field, dtype, length, tail = match.groups()
                columns.append(Column(field, dtype, int(length) if length and length.isdigit() else None,
                                      "NOT NULL" in tail, "IDENTITY" in tail))
        result[name] = columns
    if set(result) != set(TABLES):
        raise ValueError("Producer DDL table set differs from the fixture contract.")
    return result


SCHEMA = read_schema()


def fields(table):
    # Producer type IDs have fixed business meanings. Other identities are allocated on load.
    return [c.name for c in SCHEMA[table] if not c.identity or table == IND]


def code_registry(states):
    registry = {"ltp": [], "loa": []}
    policy = MAPPINGS["fixture_only_code_policy"]
    for state in states:
        for kind, domain in (("ltp", "license_type_examples"), ("loa", "loa_examples")):
            for row in DOMAINS[domain]["values"]:
                if row["jurisdiction"] == state:
                    registry[kind].append(dict(state=state, code=row["literal"],
                                               description=row["description"], origin="DOC"))
        for name in ("AGENT", "ALT"):
            registry["ltp"].append(dict(state=state, code=policy["license_type_template"].format(STATE=state, TYPE=name),
                                        description=f"Synthetic {name.lower()}", origin="SYNTHETIC"))
        for name in ("LIFE", "HEALTH", "PC"):
            registry["loa"].append(dict(state=state, code=policy["loa_template"].format(STATE=state, AUTHORITY=name),
                                        description=f"Synthetic {name.lower()}", origin="SYNTHETIC"))
    return registry
