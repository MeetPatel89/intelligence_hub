"""Synthetic licensing source data and the initial published catalog.

The source data deliberately contains the cases from the design handoff: a producer with several Ohio
licenses where only some cover Accident & Health, an Agency-only LOA code, producers with missing or
duplicate classification keys, and an unmapped status code.
"""

from __future__ import annotations

import random
import sqlite3

from . import config, conversation_store, refs, run_store, storage, store
from .investigation import history
from .storage import fulltext
from .sources import active_source
from .db import DATA_DIR, SOURCE_DB, changed

STATES = ["OH", "PA", "NY", "CA", "TX"]
# LOA code -> [(producer type, product line)]
REGED = {
    "AH01": [("Agent", "AH")],
    "AH02": [("Agency", "AH")],
    "0110": [("Agent", "AH"), ("Agency", "AH")],
    "LF01": [("Agent", "LIFE"), ("Agency", "LIFE")],
    "PC01": [("Agent", "PC"), ("Agency", "PC")],
}


def build_source() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    if SOURCE_DB.exists():
        SOURCE_DB.unlink()
    rnd = random.Random(42)
    c = sqlite3.connect(SOURCE_DB)
    c.executescript(
        """
        CREATE TABLE PRODUCERS (PRODUCER_USERID_C TEXT PRIMARY KEY, PRODUCER_NAME TEXT, HOME_STATE TEXT);
        CREATE TABLE PRODUCER_KEY (PRODUCER_USERID_C TEXT, PRODUCER_IND_ID TEXT);
        CREATE TABLE PRODUCER_LICENSES (
          AGENT_AGENCY_LIC_ID_C TEXT PRIMARY KEY, PRODUCER_USERID_C TEXT, LIC_JURIS_ID_C TEXT,
          LICENSE_NUMBER TEXT, LIC_STATUS TEXT, TERMINATION_DATE TEXT);
        CREATE TABLE PRODUCER_LOA (
          LOA_ID INTEGER PRIMARY KEY, AGENT_AGENCY_LIC_ID_C TEXT, PROMPT_BUS_CODE TEXT);
        CREATE TABLE RegEd_LOA_Codes_Licenses (
          RegEd_LOA_Codes TEXT, State TEXT, Producer_Type TEXT, ProductLine TEXT);
        CREATE TABLE PRODUCER_APPOINTMENTS (
          APPOINTMENT_ID TEXT PRIMARY KEY, PRODUCER_USERID_C TEXT, STATE TEXT, STATUS TEXT, TERMINATION_DATE TEXT);
        CREATE TABLE AGENT_CONTRACTS (
          CONTRACT_ID TEXT PRIMARY KEY, PRODUCER_USERID_C TEXT, CONTRACT_TYPE TEXT, STATUS TEXT,
          PRODUCT_CATEGORY TEXT);
        """
    )
    for code, pairs in REGED.items():
        for st in STATES:
            for ptype, line in pairs:
                c.execute("INSERT INTO RegEd_LOA_Codes_Licenses VALUES (?,?,?,?)", (code, st, ptype, line))

    loa_id = [0]

    def lic(lid, pid, st, status="A", loas=(), term=None):
        c.execute("INSERT INTO PRODUCER_LICENSES VALUES (?,?,?,?,?,?)",
                  (lid, pid, st, f"{st}-{lid[-6:]}", status, term))
        for code in loas:
            loa_id[0] += 1
            c.execute("INSERT INTO PRODUCER_LOA VALUES (?,?,?)", (loa_id[0], lid, code))

    def producer(pid, name, home, keys):
        c.execute("INSERT INTO PRODUCERS VALUES (?,?,?)", (pid, name, home))
        for k in keys:
            c.execute("INSERT INTO PRODUCER_KEY VALUES (?,?)", (pid, k))

    # Handoff fixtures
    producer("A9906586", "Dana Whitfield", "OH", ["1001"])
    lic("L-100231", "A9906586", "OH", loas=["AH01"])
    lic("L-100877", "A9906586", "OH", loas=["LF01", "0110"])
    lic("L-100554", "A9906586", "OH", loas=["LF01"])
    lic("L-100555", "A9906586", "OH", status="T", term="2025-06-30")
    lic("L-100556", "A9906586", "OH", loas=["AH02"])  # Agency-only code; holder is an Individual
    lic("L-100900", "A9906586", "PA", loas=["AH01"])

    producer("A2345678", "Keystone Agency LLC", "PA", ["1002"])
    lic("L-200101", "A2345678", "PA", loas=["AH02", "PC01"])
    lic("L-200102", "A2345678", "NY", loas=["PC01"])
    lic("L-200103", "A2345678", "OH", status="S", loas=["AH02"])

    # Counterexample producers for the query-variant compare view: the variants disagree on exactly these
    producer("B1112223", "Unclassified Producer", "TX", [])  # no classification key
    lic("L-300001", "B1112223", "TX", loas=["AH01"])
    lic("L-300002", "B1112223", "TX", loas=["0110"])  # covered only if a missing key is treated as Agency
    producer("C4445556", "Dual Key Producer", "CA", ["1001", "1002"])  # violates exactly-one-key
    lic("L-400001", "C4445556", "CA", loas=["AH02"])  # covered only if the 1002 key row is used
    lic("L-400002", "C4445556", "CA", loas=["0110"])  # returned twice by a per-key-row join
    for j, (ctype, status, cat) in enumerate([("Captive", "A", "Life"), ("Independent", "T", "Auto")]):
        c.execute("INSERT INTO AGENT_CONTRACTS VALUES (?,?,?,?,?)", (f"CT-A2345678-{j}", "A2345678", ctype, status, cat))

    first = ["Alex", "Jordan", "Sam", "Riley", "Casey", "Morgan", "Taylor", "Jamie", "Avery", "Quinn"]
    last = ["Nguyen", "Garcia", "Smith", "Patel", "Kim", "Brown", "Lopez", "Miller", "Davis", "Wilson"]
    n = 500000
    for i in range(40):
        pid = f"A{rnd.randint(1000000, 9999999)}"
        is_agency = rnd.random() < 0.3
        name = f"{rnd.choice(last)} Insurance Group" if is_agency else f"{rnd.choice(first)} {rnd.choice(last)}"
        producer(pid, name, rnd.choice(STATES), ["1002" if is_agency else "1001"])
        for _ in range(rnd.randint(1, 5)):
            n += rnd.randint(1, 40)
            status = rnd.choices(["A", "A", "A", "I", "T", "P", "S"], k=1)[0]
            codes = rnd.sample(list(REGED), k=rnd.randint(0, 3))
            lic(f"L-{n}", pid, rnd.choice(STATES), status=status, loas=codes,
                term="2024-12-31" if status == "T" else None)
        for j in range(rnd.randint(0, 3)):
            c.execute("INSERT INTO PRODUCER_APPOINTMENTS VALUES (?,?,?,?,?)",
                      (f"AP-{pid}-{j}", pid, rnd.choice(STATES), rnd.choice(["A", "A", "T"]), None))
        for j in range(rnd.randint(0, 2)):
            c.execute("INSERT INTO AGENT_CONTRACTS VALUES (?,?,?,?,?)",
                      (f"CT-{pid}-{j}", pid, rnd.choice(["Captive", "Independent"]), rnd.choice(["A", "T"]),
                       rnd.choice(["Pet", "Auto", "Home", "Life"])))
    c.commit()
    c.close()


HOLDER_TYPE_SQL = """CASE
  WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY pk
               WHERE pk.PRODUCER_USERID_C = t.PRODUCER_USERID_C AND pk.PRODUCER_IND_ID = '1001')
    THEN 'Individual'
  WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY pk
               WHERE pk.PRODUCER_USERID_C = t.PRODUCER_USERID_C AND pk.PRODUCER_IND_ID = '1002')
    THEN 'Agency'
END"""

# The codebook rows matching one LOA: its code, the license's state and the holder's producer type.
# (code, state, producer type) is unique in the codebook, so the match yields at most one product line.
PRODUCT_LINE_MATCH = """FROM RegEd_LOA_Codes_Licenses m
JOIN PRODUCER_LICENSES l ON l.AGENT_AGENCY_LIC_ID_C = t.AGENT_AGENCY_LIC_ID_C
WHERE m.RegEd_LOA_Codes = t.PROMPT_BUS_CODE
  AND m.State = l.LIC_JURIS_ID_C
  AND m.Producer_Type = CASE
        WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY pk
                     WHERE pk.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND pk.PRODUCER_IND_ID = '1001') THEN 'Agent'
        WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY pk
                     WHERE pk.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND pk.PRODUCER_IND_ID = '1002') THEN 'Agency'
      END"""
PRODUCT_LINE_SQL = f"(SELECT m.ProductLine {PRODUCT_LINE_MATCH})"
PRODUCT_LINE_FILTER = f"EXISTS (SELECT 1 {PRODUCT_LINE_MATCH})"


def _column(name: str) -> dict:
    return {"sql": name}


def seed_elements() -> list[tuple[str, dict]]:
    dom = "producer_licensing"
    return [
        ("domain", {
            "name": dom, "label": "Producer Licensing",
            "description": "Licenses held by producers, the lines of authority they cover, and producer classification.",
            "owners": {"business": ["a.patel"], "developer": ["j.doe"], "reviewer": ["r.kim"]},
            "identifier_default": {"field": "licenses.holder_key", "pattern": "[A-Z]\\d{7}", "example": "A2345678"},
            "ai_context": {
                "instructions": "When a question asks for records that HAVE a related item, keep the records "
                                "that have a match. Show the related rows themselves only when the user asks "
                                "to see them.",
                "examples": [
                    "Get licenses for producer A9906586 in Ohio with accident and health",
                    "Fetch me licenses for A2345678",
                    "How many licenses by state",
                    "Terminated licenses in Pennsylvania",
                ],
            },
        }),
        ("value_mapping", {
            "name": "us_states", "domain": dom, "label": "US states",
            "values": [{"value": "OH", "label": "Ohio"}, {"value": "PA", "label": "Pennsylvania"},
                       {"value": "NY", "label": "New York"}, {"value": "CA", "label": "California"},
                       {"value": "TX", "label": "Texas"}],
        }),
        ("value_mapping", {
            "name": "license_status", "domain": dom, "label": "License status",
            "description": "Business meaning of license status codes.",
            "values": [{"value": "A", "label": "Active"}, {"value": "P", "label": "Pending"},
                       {"value": "I", "label": "Inactive"},
                       {"value": "T", "label": "Terminated", "synonyms": ["termed"]}],
        }),
        ("value_mapping", {
            "name": "product_line", "domain": dom, "label": "Product line",
            "values": [{"value": "AH", "label": "Accident & Health", "synonyms": ["accident and health", "a&h"]},
                       {"value": "LIFE", "label": "Life"},
                       {"value": "PC", "label": "Property & Casualty",
                        "synonyms": ["property and casualty", "p&c"]}],
        }),
        ("dataset", {
            "name": "licenses", "label": "Licenses", "domain": dom,
            "description": "Producer licenses as recorded in the licensing system.",
            "source": "PRODUCER_LICENSES",
            "ai_context": {"examples": ["Licenses for producer A2345678 in Ohio",
                                        "Which licenses cover accident and health?",
                                        "Licenses with a termination date in 2025"]},
            "row_meaning": "One published license record",
            "primary_key": ["license_id"],
            "fields": [
                {"name": "license_id", "label": "License ID", "expression": _column("AGENT_AGENCY_LIC_ID_C"),
                 "datatype": "String", "description": "Identifier of the license record"},
                {"name": "license_number", "label": "License number", "expression": _column("LICENSE_NUMBER"),
                 "datatype": "String", "description": "License number issued by the state"},
                {"name": "state", "label": "License state", "expression": _column("LIC_JURIS_ID_C"),
                 "datatype": "String", "value_mapping": "us_states", "description": "Jurisdiction of the license"},
                {"name": "status", "label": "Status", "expression": _column("LIC_STATUS"), "datatype": "String",
                 "value_mapping": "license_status", "description": "Current license status"},
                {"name": "termination_date", "label": "Termination date", "expression": _column("TERMINATION_DATE"),
                 "datatype": "Date", "dimension": {"is_time": True}},
                {"name": "holder_key", "label": "Holder profile key", "expression": _column("PRODUCER_USERID_C"),
                 "datatype": "String", "description": "Profile key of the producer holding the license",
                 "ai_context": {"synonyms": ["producer", "profile key"]}},
                {"name": "holder_type", "label": "Holder producer type", "datatype": "String",
                 "description": "Individual if a 1001 key exists, else Agency if a 1002 key exists, else empty.",
                 # A correlated subquery is outside the portable Ossie subset, so it is a dialect variant.
                 "expression": {"dialects": [{"dialect": "ANSI_SQL", "expression": HOLDER_TYPE_SQL}]}},
            ],
            "settings": {"default_columns": ["license_id", "license_number", "state", "status", "holder_key"]},
        }),
        ("dataset", {
            "name": "license_product_lines", "label": "License product lines", "domain": dom,
            "description": "Which product lines each license covers, derived from its LOAs through the RegEd codebook.",
            "source": "PRODUCER_LOA",
            # LOAs that map to no product line are left out; several LOAs of one license can map to the
            # same line, so identical rows are counted once.
            "filter": {"dialects": [{"dialect": "ANSI_SQL", "expression": PRODUCT_LINE_FILTER}]},
            "distinct": True,
            "row_meaning": "One license and one product line it covers",
            "primary_key": ["license_id", "product_line"],
            "fields": [
                {"name": "license_id", "label": "License ID", "expression": _column("AGENT_AGENCY_LIC_ID_C"),
                 "datatype": "String"},
                {"name": "product_line", "label": "Product line", "datatype": "String", "value_mapping": "product_line",
                 "description": "Product line of the LOA's code for the license's state and the holder's producer type.",
                 "expression": {"dialects": [{"dialect": "ANSI_SQL", "expression": PRODUCT_LINE_SQL}]}},
            ],
            "settings": {"default_columns": ["license_id", "product_line"]},
        }),
        ("dataset", {
            "name": "producers", "label": "Producers", "domain": dom,
            "source": "PRODUCERS",
            "row_meaning": "One producer profile",
            "primary_key": ["holder_key"],
            "fields": [
                {"name": "holder_key", "label": "Holder profile key", "expression": _column("PRODUCER_USERID_C"),
                 "datatype": "String"},
                {"name": "name", "label": "Producer name", "expression": _column("PRODUCER_NAME"), "datatype": "String"},
                {"name": "home_state", "label": "Home state", "expression": _column("HOME_STATE"), "datatype": "String",
                 "value_mapping": "us_states"},
            ],
            "settings": {"default_columns": ["holder_key", "name", "home_state"]},
        }),
        ("relationship", {
            "name": "covers_product_line", "domain": dom, "label": "License covers product line",
            "description": "Product lines the license's LOAs map to for its state and holder type.",
            "from": "license_product_lines", "to": "licenses",
            "from_columns": ["license_id"], "to_columns": ["license_id"], "cardinality": "many_to_one",
        }),
        ("metric", {
            "name": "active_licenses", "domain": dom, "label": "Active licenses", "dataset": "licenses",
            "description": "License records whose status is Active.",
            "expression": {"sql": "COUNT(licenses.license_id) FILTER (WHERE licenses.status = 'A')"},
            "datatype": "Integer", "ai_context": {"synonyms": ["licenses in force"]},
        }),
        ("relationship", {
            "name": "licenses_held_by", "domain": dom, "label": "License held by producer",
            "from": "licenses", "to": "producers", "from_columns": ["holder_key"], "to_columns": ["holder_key"],
            "cardinality": "many_to_one",
        }),
        ("domain", {
            "name": "contracting", "label": "Agent Contracting",
            "description": "Contracts between the carrier and producers. A second domain, to show that datasets, "
                           "defaults and examples are scoped per domain while value mappings and datasets can be "
                           "shared.",
            "owners": {"business": ["a.patel"], "developer": ["j.doe"], "reviewer": ["r.kim"]},
            "identifier_default": {"field": "contracts.holder_key", "pattern": "[A-Z]\\d{7}", "example": "A2345678"},
            "ai_context": {"examples": ["Contracts for A2345678", "How many contracts by contract type",
                                        "Terminated contracts"]},
        }),
        ("value_mapping", {
            "name": "contract_status", "domain": "contracting", "label": "Contract status",
            "values": [{"value": "A", "label": "Active"},
                       {"value": "T", "label": "Terminated", "synonyms": ["termed"]}],
        }),
        ("dataset", {
            "name": "contracts", "label": "Contracts", "domain": "contracting",
            "description": "Agent contracts as recorded in the contracting system.",
            "source": "AGENT_CONTRACTS",
            "row_meaning": "One contract between the carrier and a producer",
            "primary_key": ["contract_id"],
            "fields": [
                {"name": "contract_id", "label": "Contract ID", "expression": _column("CONTRACT_ID"), "datatype": "String"},
                {"name": "holder_key", "label": "Holder profile key", "expression": _column("PRODUCER_USERID_C"),
                 "datatype": "String", "ai_context": {"synonyms": ["producer"]}},
                {"name": "contract_type", "label": "Contract type", "expression": _column("CONTRACT_TYPE"),
                 "datatype": "String"},
                {"name": "status", "label": "Status", "expression": _column("STATUS"), "datatype": "String",
                 "value_mapping": "contract_status"},
                {"name": "product_category", "label": "Product category", "expression": _column("PRODUCT_CATEGORY"),
                 "datatype": "String"},
            ],
            "settings": {"default_columns": ["contract_id", "holder_key", "contract_type", "status"]},
        }),
        ("relationship", {
            "name": "contracts_held_by", "domain": "contracting", "label": "Contract held by producer",
            "description": "Crosses into the Producer Licensing domain, which owns Producers.",
            "from": "contracts", "to": "producers", "from_columns": ["holder_key"], "to_columns": ["holder_key"],
            "cardinality": "many_to_one",
        }),
        ("test", {
            "name": "ex_contracts_for_producer", "domain": "contracting", "question": "Contracts for A2345678",
            "expects": {"dataset": "contracts", "row_count": 2,
                        "operations": [{"filter": {"field": "holder_key", "op": "in", "values": ["A2345678"]}}]},
            "origin": "seed",
        }),
        ("test", {
            "name": "ex_pa_licenses", "domain": dom, "question": "Licenses in Pennsylvania",
            "expects": {"dataset": "licenses",
                        "operations": [{"filter": {"field": "state", "op": "in", "values": ["PA"]}}]},
            "origin": "seed",
        }),
        ("test", {
            "name": "ex_bare_identifier", "domain": dom, "question": "Fetch me licenses for A2345678",
            "expects": {"dataset": "licenses", "row_count": 3,
                        "operations": [{"filter": {"field": "holder_key", "op": "in", "values": ["A2345678"]}}]},
            "origin": "seed",
        }),
    ]


def seed_catalog() -> None:
    store.clear()
    run_store.clear()  # Recorded runs refer to the catalog that was just replaced.
    conversation_store.current().clear()  # So do the plans that conversations would be continued from,
    history.clear()  # and what people asked of its definitions.
    fulltext.clear()  # The word index is made from the catalog: searches and the indexer write it again.
    changed(reset=True)
    if config.PROFILE in ("blank", "local"):
        return
    if config.PROFILE == "clinvar":
        from .clinvar_model import seed_elements as clinvar_elements
        title, description = "Initial ClinVar model", "NCBI ClinVar, October 2026 germline snapshot."
        elements = clinvar_elements()
    else:
        title, description = "Initial licensing model", "Seeded from the design handoff's licensing slice."
        elements = seed_elements()
    cs = store.create_change_set(title, "system", description)
    for kind, body in elements:
        p = store.add_proposal(cs["id"], kind, body["name"], after=body, channel="upload", author="system")
        store.decide_proposal(p["id"], "accept", "system", "reviewer")
    store.publish_change_set(cs["id"], "system")
    if config.PROFILE == "clinvar":
        return
    # Certification is per element and aspect. Producers and Contracts are fully certified; Licenses only in
    # part, and the "covers product line" relationship is deliberately left uncertified.
    model = store.published_model()
    who = {"meaning": ("a.patel", "business_owner"), "contract": ("r.kim", "reviewer"),
           "implementation": ("j.doe", "developer")}
    full = [r for r in refs.all_refs(model) if r.startswith(("dataset:producers", "dataset:contracts",
                                                             "relationship:contracts_held_by"))]
    part = ["dataset:licenses/fields/license_id", "dataset:licenses/fields/state", "dataset:licenses/fields/status",
            "dataset:licenses/fields/holder_key", "relationship:licenses_held_by",
            "value_mapping:us_states", "value_mapping:license_status"]
    for ref in full + part:
        kind, _, element_id = ref.partition(":")
        for aspect in refs.aspects(ref):
            store.certify(kind, element_id, aspect, *who[aspect])
    store.certify("dataset", "licenses", "implementation", "j.doe", "developer")


def _prepare_source(reset_local=False):
    if config.PROFILE in ("blank", "local"):
        return
    if config.PROFILE == "clinvar":
        from .clinvar_fixture import load_sample, verify_sample
        source = active_source()
        if source.vendor == "sqlite":
            load_sample(source)
        else:
            verify_sample(source)
    elif reset_local or not SOURCE_DB.exists():
        build_source()


def reset(*, operator: bool = False, schema: str | None = None) -> None:
    """Replace the catalog with the profile's first one, and forget the runs and conversations about it.

    A store made to be thrown away (`scratch`: a test's, an evaluation's) is reset as asked. A real one is
    reset only for an operator, who typed the command or pressed the button: its SQLite files are copied
    aside first (`storage.keep_copies`), and a server schema must be named, since others may share it."""
    target = store.catalog_database()
    if target.disposable:
        return _reset()
    if not operator:
        storage.require_emptying(target, "the workspace")
    if target.path is not None:
        storage.keep_copies([config.CATALOG_DB, config.RUNS_DB, config.CONVERSATIONS_DB])
    elif schema != target.schema:
        raise storage.NotDisposable(
            f"Schema {target.schema!r} may be shared, so a reset must name it: "
            f"catalog serve --reset --reset-store {target.schema}")
    with storage.emptying():
        _reset()


def _reset() -> None:
    _prepare_source(reset_local=True)
    if config.PROFILE not in ("blank", "local"):
        active_source().saved().clear_results()  # They describe the data just loaded again.
    seed_catalog()


def ensure_seeded() -> None:
    _prepare_source()
    # Several servers may start together on a store that does not exist yet. One makes it and publishes the
    # first catalog; the others wait here, and then find it.
    with store.catalog_database().first_start():
        if not store.exists():
            # There is no catalog to lose. Runs and conversations left by one that is gone are about nothing
            # now: a real workspace's are copied aside before they are cleared.
            target = store.catalog_database()
            if not target.disposable and target.path is not None:
                storage.keep_copies([config.RUNS_DB, config.CONVERSATIONS_DB])
            with storage.emptying():
                seed_catalog()
        else:
            store.init()
            store.require_current()
