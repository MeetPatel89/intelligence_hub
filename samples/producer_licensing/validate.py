"""Validate physical column limits, logical joins, fixture policies and scenario coverage."""
from collections import Counter, defaultdict
from datetime import date, datetime

from .fixtures import DAY, agency_code
from .reference import (
    AGENT, AGENT_STATUS, CONTRACT, CONTRACT_WEIGHTS, FIRM, FIRM_STATUS, FLAGS, HEADER, IND,
    AGENT_IND, AGENCY_IND, PRODUCER_TYPES, IND_ID, KEY, LIC, LICENSE_CODES, LICENSE_WEIGHTS, LINE, LOA, MAP, SCHEMA, STATUS,
    TABLES, USER, code_registry, contract_codes, fields,
)


def require(condition, message):
    if not condition:
        raise ValueError(message)


def validate_columns(rows):
    require(set(rows) == set(TABLES), "Wrong target table set")
    for table, records in rows.items():
        columns = [c for c in SCHEMA[table] if c.name in fields(table)]
        names = {c.name for c in columns}
        for i, row in enumerate(records, 1):
            require(set(row) == names, f"{table} row {i}: missing/extra columns {names ^ set(row)}")
            for c in columns:
                v = row[c.name]
                if v is None:
                    valid = not c.required
                elif c.type in ("INT", "BIGINT"):
                    bits = 32 if c.type == "INT" else 64
                    valid = type(v) is int and -(2**(bits-1)) <= v < 2**(bits-1)
                elif c.type in ("VARCHAR", "CHAR"):
                    valid = isinstance(v, str) and v.isascii() and (c.length is None or len(v) <= c.length)
                elif c.type == "DATE":
                    valid = type(v) is date
                elif c.type == "DATETIME":
                    valid = type(v) is datetime and v.year >= 1753
                else:
                    raise ValueError(f"Unsupported DDL type {c.type}")
                require(valid, f"{table} row {i}: invalid {c.name} for {c.type}")
            if table != MAP:
                require(row["INSERTED_TIME"] <= row["MODIFIED_TIME"], f"{table} row {i}: audit date order")


def unique(records, *keys):
    found = set()
    for row in records:
        key = tuple(row[k] for k in keys)
        require(key not in found, f"Duplicate {keys}: {key}")
        found.add(key)
    return found


def coverage(cfg, rows):
    """Count every matching witness and retain a few business keys to inspect in SQL."""
    licenses, loas, firms, agents = (rows[t] for t in (LIC, LOA, FIRM, AGENT))
    by_line, by_number, by_person, by_header, contracts = (defaultdict(list) for _ in range(5))
    for row in loas:
        by_line[row[LINE]].append(row)
    for row in licenses:
        by_person[row[USER]].append(row)
        if row["LICENSE_NO_C"]:
            by_number[row[USER], row["LIC_JURIS_ID_C"], row["LICENSE_NO_C"]].append(row[LINE])
    for row in agents:
        by_header[row[HEADER]].append(row)
        contracts[row[USER]].append(row)
    scenarios = {}
    def case(id_, description, values, applicable=True):
        values = list(values)
        if applicable:
            require(values, f"Missing scenario {id_}: {description}")
        scenarios.setdefault(id_, []).append(dict(condition=description, count=len(values), witnesses=values[:3],
                                                  applicable=applicable))

    def lines(label):
        return [r for r in licenses if r[STATUS] == LICENSE_CODES[label]]

    agent_codes = contract_codes(cfg.agent_encoding)
    case("S01", "Exact Active, undeleted with LOA", (r[LINE] for r in lines("Active") if not r["END_Z"] and by_line[r[LINE]]))
    for id_, label in (("S02", "Terminated"), ("S03", "Rejected")):
        people = {r[USER] for r in lines(label)}
        case(id_, f"Producer with both {label} license and individual contract",
             sorted({r[USER] for r in agents if r[USER] in people and r[AGENT_STATUS] == agent_codes[label]}))
    for label in ("Active - Renewing", "Active-Perpetual", "Pending Termination"):
        case("S04", label, (r[LINE] for r in lines(label)))
    case("S05", "Multiple license lines per producer", (p for p, rs in by_person.items() if len(rs) > 1))
    case("S05", "Multiple distinct LOA codes per license", (k for k, rs in by_line.items() if len({r["PROMPT_BUS_CODE"] for r in rs}) > 1))
    case("S06", "Shared license number within producer and state", (ids for ids in by_number.values() if len(ids) > 1))
    case("S07", "License without LOA", (r[LINE] for r in licenses if not by_line[r[LINE]]))
    case("S07", "Individual without licenses", (r[USER] for r in rows[KEY] if r[IND_ID] == AGENT_IND and r[USER] not in by_person))
    open_codes = {(r[LINE], r["PROMPT_BUS_CODE"]) for r in loas if r["END_DATE"] is None}
    case("S08", "Removed and open association for same code and line",
         ((r[LINE], r["PROMPT_BUS_CODE"]) for r in loas if r["END_DATE"] and (r[LINE], r["PROMPT_BUS_CODE"]) in open_codes))
    case("S09", "Terminated, still on profile, with unremoved LOA",
         (r[LINE] for r in lines("Terminated") if not r["END_Z"] and any(a["END_DATE"] is None for a in by_line[r[LINE]])))
    case("S09", "Deleted on a different day than termination", (r[LINE] for r in licenses if r["END_Z"] and r["END_Z"] != r["LIC_TERM_DATE_D"]))
    case("S09", "Exact Active marked do not renew", (r[LINE] for r in lines("Active") if r["DO_NOT_RENEW_I"] == FLAGS["Yes"]))
    for flag in FLAGS.values():
        case("S10", f"Resident flag {flag}", (r[LINE] for r in licenses if r["RESI_JURIS_I"] == flag),
             applicable=flag == FLAGS["Yes"] or len(cfg.states) > 1)
    for offset in (0, 30, 31):
        case("S11", f"Renewal at as-of + {offset} days", (r[LINE] for r in licenses if r["RENEWAL_DATE_D"] == cfg.as_of + offset*DAY))
    case("S11", "CE renewal only", (r[LINE] for r in licenses if r["CE_RENEWAL_DATE_D"] and not r["RENEWAL_DATE_D"]))
    case("S12", "Header with multiple distinct individuals", (k for k, rs in by_header.items() if k and len({r[USER] for r in rs}) > 1))
    case("S12", "Multiple individual contracts", (k for k, rs in contracts.items() if len(rs) > 1))
    case("S13", "Header without individual contracts", (r[HEADER] for r in firms if not by_header[r[HEADER]]))
    case("S13", "Standalone individual contract", (r[CONTRACT] for r in agents if r[HEADER] is None))
    for label in ("Completed", "Pending Signature", "Terminated"):
        case("S14", label, (r[CONTRACT] for r in agents if r[AGENT_STATUS] == agent_codes[label]))
    for col in (STATUS, "HOME_STATE_C", "DO_NOT_RENEW_I"):
        case("S15", f"Missing {col}", (r[LINE] for r in licenses if r[col] is None))
    case("S15", "Numeric-looking license number with leading zeros", (r[LINE] for r in licenses if (r["LICENSE_NO_C"] or "").startswith("0")))
    case("S15", "Apostrophe in note", (r[LINE] for r in licenses if "'" in (r["LIC_NOTES"] or "")))
    reg = code_registry(cfg.states)
    doc_types = {item["code"] for item in reg["ltp"] if item["origin"] == "DOC"}
    doc_codes = {item["code"] for item in reg["loa"] if item["origin"] == "DOC"}
    case("S16", "Documented AL license type and LOA on the same line",
         (r[LINE] for r in licenses if r["LICENSE_TYPE_C"] in doc_types and
          any(a["PROMPT_BUS_CODE"] in doc_codes for a in by_line[r[LINE]])), applicable="AL" in cfg.states)
    maps = Counter((r["State"], r["RegEd_LOA_Codes"]) for r in rows[MAP])
    case("S17", "Multiple mappings per state/code", (k for k, n in maps.items() if n > 1), applicable=cfg.profile == "fanout")
    for table, field, key, encoding in ((AGENT, AGENT_STATUS, CONTRACT, cfg.agent_encoding), (FIRM, FIRM_STATUS, HEADER, cfg.firm_encoding)):
        case("S18", f"Description-encoded {field}", (r[key] for r in rows[table] if r[field] in CONTRACT_WEIGHTS),
             applicable=encoding == "description")
    return scenarios


def validate(cfg, rows):
    validate_columns(rows)
    unique(rows[IND], IND_ID)
    unique(rows[IND], "PRODUCER_SHORT_NAME")
    unique(rows[KEY], USER)
    unique(rows[LIC], USER, LINE)
    unique(rows[LIC], LINE)
    unique(rows[LOA], LINE, "AGENT_AGENCY_APPOINTMENT_ID_C", "PROMPT_BUS_CODE", "END_DATE")
    unique(rows[MAP], "State", "RegEd_LOA_Codes", "ProductLine", "Producer_Type")
    unique(rows[FIRM], HEADER)
    unique(rows[AGENT], CONTRACT)
    require({r["PRODUCER_SHORT_NAME"]: r[IND_ID] for r in rows[IND]} == PRODUCER_TYPES,
            "Incorrect Agent/Agency indicator mapping")
    for r in rows[KEY]:
        require(r[IND_ID] in PRODUCER_TYPES.values(), f"Orphan producer indicator for {r[USER]}")
        require(r[USER].isascii() and r[USER].isdigit(), f"Expected numeric producer user ID: {r[USER]}")
    people = {r[USER] for r in rows[KEY] if r[IND_ID] == AGENT_IND}
    agencies = {r[USER] for r in rows[KEY] if r[IND_ID] == AGENCY_IND}
    require((len(people), len(agencies)) == (cfg.individuals, cfg.agencies), "Incorrect Agent/Agency counts")
    registry = code_registry(cfg.states)
    pairs = {(r["state"], r["code"]): r["description"] for r in registry["loa"]}
    lookup = Counter((r["State"], r["RegEd_LOA_Codes"]) for r in rows[MAP])
    require(set(lookup) == pairs.keys(), "LOA mapping domain differs from registry")
    require(sum(n-1 for n in lookup.values()) == int(cfg.profile == "fanout"), "Wrong state/code mapping cardinality")
    for r in rows[MAP]:
        require(r["RegEd_Line_Of_Authority"] == pairs[r["State"], r["RegEd_LOA_Codes"]], "LOA description mismatch")
    types = {(r["state"], r["code"]) for r in registry["ltp"]}
    lines = {r[LINE]: r for r in rows[LIC]}
    allowed = {LICENSE_CODES[label] for label in LICENSE_WEIGHTS}
    require(allowed == {r[STATUS] for r in rows[LIC] if r[STATUS] is not None}, "License status domain or coverage mismatch")
    for r in rows[LIC]:
        require(r[USER] in people and 0 < r[LINE] < 10**10, f"Invalid license producer or line ID {r[LINE]}")
        state = r["LIC_JURIS_ID_C"]
        require(state in cfg.states and (r["LICENSE_TYPE_C"] is None or (state, r["LICENSE_TYPE_C"]) in types),
                f"License type/state mismatch for {r[LINE]}")
        for col in ("RESI_JURIS_I", "HOME_STATE_C", "DO_NOT_RENEW_I"):
            require(r[col] in (*FLAGS.values(), None), f"Invalid {col} on {r[LINE]}")
        eff, term, renewal, deleted = (r[k] for k in ("TRAN_EFT_DATE_D", "LIC_TERM_DATE_D", "RENEWAL_DATE_D", "END_Z"))
        orig, request = r["ORG_LIC_EFF_DATE_D"], r["TRAN_REQ_DATE_D"]
        ok = (not eff or not request or request <= eff) and (not orig or (eff and orig <= eff))
        ok = ok and (not deleted or (deleted <= cfg.as_of and (not eff or eff <= deleted)))
        if r[STATUS] == LICENSE_CODES["Terminated"]:
            ok = ok and eff and term and eff <= term <= cfg.as_of
        elif r[STATUS] == LICENSE_CODES["Pending Termination"]:
            ok = ok and eff and eff <= cfg.as_of and (not term or term > cfg.as_of)
        elif r[STATUS] in (LICENSE_CODES["Active"], LICENSE_CODES["Active - Renewing"], LICENSE_CODES["Active-Perpetual"]):
            ok = ok and eff and eff <= cfg.as_of and not term and not deleted and (not renewal or renewal >= cfg.as_of)
            if r[STATUS] == LICENSE_CODES["Active - Renewing"]:
                ok = ok and renewal and renewal <= cfg.as_of + 30*DAY
        require(ok, f"License date policy failed on {r[LINE]}")
    for r in rows[LOA]:
        parent = lines.get(r[LINE])
        require(parent and r["AGENT_AGENCY_APPOINTMENT_ID_C"] is None, f"Orphan LOA or appointment on {r[LINE]}")
        require((parent["LIC_JURIS_ID_C"], r["PROMPT_BUS_CODE"]) in lookup, f"LOA code/state mismatch for {r[LINE]}")
        end, eff = r["END_DATE"], parent["TRAN_EFT_DATE_D"]
        require(not end or (end <= cfg.as_of and (not eff or eff <= end)), f"Invalid removal date for {r[LINE]}")
    headers = {r[HEADER]: r for r in rows[FIRM]}
    for table, key, field, role, encoding in ((FIRM, HEADER, FIRM_STATUS, agencies, cfg.firm_encoding),
                                              (AGENT, CONTRACT, AGENT_STATUS, people, cfg.agent_encoding)):
        codes = contract_codes(encoding)
        require(set(codes.values()) == {r[field] for r in rows[table] if r[field] is not None},
                f"{table} status domain or coverage mismatch")
        for r in rows[table]:
            require(r[USER] in role and r[key], f"{table} producer or identifier mismatch")
            start, end, modified = r["START_DATE"], r["TERMINATION_DATE"], r["LAST_MODIFIED_DATE"]
            require(modified and modified <= cfg.as_of and (not start or start <= modified)
                    and (not end or (start and start <= end <= modified)), f"Contract date order on {r[key]}")
            if r[field] == codes["Completed"]:
                require(start and not end, f"Completed contract dates on {r[key]}")
            if r[field] == codes["Terminated"]:
                require(start and end, f"Terminated contract dates on {r[key]}")
            if table == AGENT:
                parent = headers.get(r[HEADER])
                require(r[HEADER] is None or parent, f"Orphan agency contract on {r[key]}")
                require(r["AGENCY_INTERNAL_CODE_C"] == (agency_code(parent[USER]) if parent else None), f"Wrong agency code on {r[key]}")
                require(r["PRINCIPAL_YN"] in (*FLAGS.values(), None) and len(r["CONTRACT_COMMENTS"] or "") <= 4000,
                        f"Invalid principal flag or comment on {r[key]}")
                if parent:
                    require(not start or not parent["START_DATE"] or start >= parent["START_DATE"], f"Contract predates header on {r[key]}")
                    require(not end or not parent["TERMINATION_DATE"] or end <= parent["TERMINATION_DATE"], f"Contract ends after header on {r[key]}")
    return coverage(cfg, rows)
