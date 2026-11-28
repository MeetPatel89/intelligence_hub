"""Synthetic licensing source data and the initial published catalog.

The source data deliberately contains the cases from the design handoff: a producer with several Ohio
licenses where only some cover Accident & Health, an Agency-only LOA code, producers with missing or
duplicate classification keys, and an unmapped status code. The initial catalog deliberately models
"covers product line" as Expand-only (a LEFT JOIN), which reproduces the LEFT-vs-INNER mistake that the
correction loop is meant to fix.
"""

from __future__ import annotations

import random
import sqlite3

from . import config, refs, store
from .sources import active_source
from .db import CATALOG_DB, DATA_DIR, SOURCE_DB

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

LICENSE_PRODUCT_LINES_SQL = """SELECT DISTINCT l.AGENT_AGENCY_LIC_ID_C AS license_id, m.ProductLine AS product_line
FROM PRODUCER_LICENSES l
JOIN PRODUCER_LOA loa ON loa.AGENT_AGENCY_LIC_ID_C = l.AGENT_AGENCY_LIC_ID_C
JOIN RegEd_LOA_Codes_Licenses m
  ON m.RegEd_LOA_Codes = loa.PROMPT_BUS_CODE
 AND m.State = l.LIC_JURIS_ID_C
 AND m.Producer_Type = CASE
       WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY pk
                    WHERE pk.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND pk.PRODUCER_IND_ID = '1001') THEN 'Agent'
       WHEN EXISTS (SELECT 1 FROM PRODUCER_KEY pk
                    WHERE pk.PRODUCER_USERID_C = l.PRODUCER_USERID_C AND pk.PRODUCER_IND_ID = '1002') THEN 'Agency'
     END"""


def seed_elements() -> list[tuple[str, dict]]:
    dom = "producer_licensing"
    return [
        ("domain", {
            "id": dom, "label": "Producer Licensing",
            "description": "Licenses held by producers, the lines of authority they cover, and producer classification.",
            "owners": {"business": ["a.patel"], "developer": ["j.doe"], "reviewer": ["r.kim"]},
            "identifier_default": {"field": "licenses.holder_key", "pattern": "[A-Z]\\d{7}", "example": "A2345678"},
            "example_questions": [
                "Get licenses for producer A9906586 in Ohio with accident and health",
                "Fetch me licenses for A2345678",
                "How many licenses by state",
                "Terminated licenses in Pennsylvania",
            ],
        }),
        ("vocabulary", {
            "id": "us_states", "label": "US states",
            "values": [
                {"id": "oh", "label": "Ohio", "literals": ["OH"]},
                {"id": "pa", "label": "Pennsylvania", "literals": ["PA"]},
                {"id": "ny", "label": "New York", "literals": ["NY"]},
                {"id": "ca", "label": "California", "literals": ["CA"]},
                {"id": "tx", "label": "Texas", "literals": ["TX"]},
            ],
        }),
        ("vocabulary", {
            "id": "license_status", "label": "License status",
            "description": "Business meaning of license status codes.",
            "values": [
                {"id": "active", "label": "Active", "literals": ["A"]},
                {"id": "pending", "label": "Pending", "literals": ["P"]},
                {"id": "inactive", "label": "Inactive", "literals": ["I"]},
                {"id": "terminated", "label": "Terminated", "literals": ["T"], "aliases": ["termed"]},
            ],
        }),
        ("vocabulary", {
            "id": "product_line", "label": "Product line",
            "values": [
                {"id": "ah", "label": "Accident & Health", "literals": ["AH"],
                 "aliases": ["accident and health", "a&h"]},
                {"id": "life", "label": "Life", "literals": ["LIFE"]},
                {"id": "pc", "label": "Property & Casualty", "literals": ["PC"],
                 "aliases": ["property and casualty", "p&c"]},
            ],
        }),
        ("dataset", {
            "id": "licenses", "label": "Licenses", "domain": dom,
            "description": "Producer licenses as recorded in the licensing system.",
            "source": {"connection": "demo", "table": "PRODUCER_LICENSES"},
            "row_meaning": "One published license record",
            "identity": ["license_id"],
            "fields": [
                {"id": "license_id", "label": "License ID", "source": "AGENT_AGENCY_LIC_ID_C",
                 "description": "Identifier of the license record"},
                {"id": "license_number", "label": "License number", "source": "LICENSE_NUMBER",
                 "description": "License number issued by the state"},
                {"id": "state", "label": "License state", "source": "LIC_JURIS_ID_C", "values": "us_states",
                 "description": "Jurisdiction of the license"},
                {"id": "status", "label": "Status", "source": "LIC_STATUS", "values": "license_status",
                 "description": "Current license status"},
                {"id": "termination_date", "label": "Termination date", "source": "TERMINATION_DATE"},
                {"id": "holder_key", "label": "Holder profile key", "source": "PRODUCER_USERID_C",
                 "description": "Profile key of the producer holding the license", "aliases": ["producer", "profile key"]},
                {"id": "holder_type", "label": "Holder producer type",
                 "description": "Individual if a 1001 key exists, else Agency if a 1002 key exists, else empty.",
                 "calculated": {"sql": HOLDER_TYPE_SQL, "output": ["Individual", "Agency"]}},
            ],
            "relationships": [
                {"id": "covers_product_line", "label": "License covers product line", "to": "license_product_lines",
                 "description": "Product lines the license's LOAs map to for its state and holder type.",
                 "match": [["license_id", "license_id"]], "uses": ["expand"], "cardinality": "one_to_many",
                 "keep_unmatched": True},
                {"id": "held_by", "label": "License held by producer", "to": "producers",
                 "match": [["holder_key", "holder_key"]], "uses": ["enrich", "qualify"],
                 "cardinality": "many_to_one", "keep_unmatched": True},
            ],
            "settings": {"default_columns": ["license_id", "license_number", "state", "status", "holder_key"]},
        }),
        ("dataset", {
            "id": "license_product_lines", "label": "License product lines", "domain": dom,
            "description": "Which product lines each license covers, derived from its LOAs through the RegEd codebook.",
            "source": {"connection": "demo", "sql": LICENSE_PRODUCT_LINES_SQL},
            "row_meaning": "One license and one product line it covers",
            "identity": ["license_id", "product_line"],
            "fields": [
                {"id": "license_id", "label": "License ID", "source": "license_id"},
                {"id": "product_line", "label": "Product line", "source": "product_line", "values": "product_line"},
            ],
            "settings": {"default_columns": ["license_id", "product_line"]},
        }),
        ("dataset", {
            "id": "producers", "label": "Producers", "domain": dom,
            "source": {"connection": "demo", "table": "PRODUCERS"},
            "row_meaning": "One producer profile",
            "identity": ["holder_key"],
            "fields": [
                {"id": "holder_key", "label": "Holder profile key", "source": "PRODUCER_USERID_C"},
                {"id": "name", "label": "Producer name", "source": "PRODUCER_NAME"},
                {"id": "home_state", "label": "Home state", "source": "HOME_STATE", "values": "us_states"},
            ],
            "settings": {"default_columns": ["holder_key", "name", "home_state"]},
        }),
        ("domain", {
            "id": "contracting", "label": "Agent Contracting",
            "description": "Contracts between the carrier and producers. A second domain, to show that datasets, "
                           "defaults and examples are scoped per domain while value sets and datasets can be shared.",
            "owners": {"business": ["a.patel"], "developer": ["j.doe"], "reviewer": ["r.kim"]},
            "identifier_default": {"field": "contracts.holder_key", "pattern": "[A-Z]\\d{7}", "example": "A2345678"},
            "example_questions": ["Contracts for A2345678", "How many contracts by contract type",
                                  "Terminated contracts"],
        }),
        ("vocabulary", {
            "id": "contract_status", "label": "Contract status",
            "values": [
                {"id": "active", "label": "Active", "literals": ["A"]},
                {"id": "terminated", "label": "Terminated", "literals": ["T"], "aliases": ["termed"]},
            ],
        }),
        ("dataset", {
            "id": "contracts", "label": "Contracts", "domain": "contracting",
            "description": "Agent contracts as recorded in the contracting system.",
            "source": {"connection": "demo", "table": "AGENT_CONTRACTS"},
            "row_meaning": "One contract between the carrier and a producer",
            "identity": ["contract_id"],
            "fields": [
                {"id": "contract_id", "label": "Contract ID", "source": "CONTRACT_ID"},
                {"id": "holder_key", "label": "Holder profile key", "source": "PRODUCER_USERID_C",
                 "aliases": ["producer"]},
                {"id": "contract_type", "label": "Contract type", "source": "CONTRACT_TYPE"},
                {"id": "status", "label": "Status", "source": "STATUS", "values": "contract_status"},
                {"id": "product_category", "label": "Product category", "source": "PRODUCT_CATEGORY"},
            ],
            "relationships": [
                {"id": "held_by", "label": "Contract held by producer", "to": "producers",
                 "description": "Crosses into the Producer Licensing domain, which owns Producers.",
                 "match": [["holder_key", "holder_key"]], "uses": ["enrich", "qualify"],
                 "cardinality": "many_to_one", "keep_unmatched": True},
            ],
            "settings": {"default_columns": ["contract_id", "holder_key", "contract_type", "status"]},
        }),
        ("verified_example", {
            "id": "ex_contracts_for_producer", "domain": "contracting", "question": "Contracts for A2345678",
            "expects": {"dataset": "contracts",
                        "operations": [{"filter": {"field": "holder_key", "value": "A2345678"}}], "row_count": 2},
            "origin": "seed",
        }),
        ("verified_example", {
            "id": "ex_pa_licenses", "domain": dom, "question": "Licenses in Pennsylvania",
            "expects": {"dataset": "licenses", "operations": [{"filter": {"field": "state", "value": "PA"}}]},
            "origin": "seed",
        }),
        ("verified_example", {
            "id": "ex_bare_identifier", "domain": dom, "question": "Fetch me licenses for A2345678",
            "expects": {"dataset": "licenses",
                        "operations": [{"filter": {"field": "holder_key", "value": "A2345678"}}],
                        "row_count": 3},
            "origin": "seed",
        }),
        ("convention", {
            "id": "qualify_vs_expand", "domain": dom,
            "text": "When a question asks for records that HAVE a related item, use Qualify (EXISTS). "
                    "Use Expand only when the user asks to see the related rows themselves.",
        }),
    ]


def seed_catalog() -> None:
    if CATALOG_DB.exists():
        CATALOG_DB.unlink()
    store.init()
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
        p = store.add_proposal(cs["id"], kind, body["id"], after=body, channel="upload", author="system")
        store.decide_proposal(p["id"], "accept", "system", "reviewer")
    store.publish_change_set(cs["id"], "system")
    if config.PROFILE == "clinvar":
        return
    # Certification is per element and aspect. Producers is fully certified; Licenses only in part, and its
    # "covers product line" relationship (the seeded mistake) is deliberately left uncertified.
    model = store.published_model()
    who = {"meaning": ("a.patel", "business_owner"), "contract": ("r.kim", "reviewer"),
           "implementation": ("j.doe", "developer")}
    full = [r for r in refs.all_refs(model) if r.startswith(("dataset:producers", "dataset:contracts"))]
    part = ["dataset:licenses/fields/license_id", "dataset:licenses/fields/state", "dataset:licenses/fields/status",
            "dataset:licenses/fields/holder_key", "dataset:licenses/relationships/held_by",
            "vocabulary:us_states", "vocabulary:license_status"]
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


def reset() -> None:
    _prepare_source(reset_local=True)
    seed_catalog()


def ensure_seeded() -> None:
    _prepare_source()
    if not CATALOG_DB.exists():
        seed_catalog()
    else:
        store.init()
