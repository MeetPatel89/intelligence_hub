"""Construct curated witnesses first and fill the remaining population with a seeded RNG."""
import calendar
import random
from datetime import date, datetime, time, timedelta

from .reference import (
    AGENT, AGENT_STATUS, CONTRACT, CONTRACT_WEIGHTS, FIRM, FIRM_STATUS, FLAGS, HEADER, IND,
    AGENT_IND, AGENCY_IND, PRODUCER_TYPES, IND_ID, KEY, LIC, LICENSE_CODES, LICENSE_WEIGHTS, LINE, LOA, MAP, STATUS, TABLES, USER,
    VOCAB, Config, code_registry, contract_codes,
)

DAY = timedelta(days=1)
LICENSE_CASES = {
    1: ("Active", "Active", "Terminated"),
    2: ("Terminated", "Terminated", "Rejected"),
    3: ("Active - Renewing", "Active-Perpetual", "Pending Termination"),
    4: ("Active", "Inactive", "Inactive - Renewing"),
    5: (None, "Pending", "Approved"),
    6: ("Suspended", "Withdrawn", "Terminated"),
    7: (),
}
AGENT_CASES = {
    1: ("Completed", "New", "Interview Complete"),
    2: ("Terminated", "Rejected", "Pending Signature"),
    3: ("BI Review", "BI Completed", "Signed Document Downloaded"),
    4: (None,), 7: (),
}


def agency_code(agency_user):
    return "SYN-OFFICE-" + agency_user


def weighted(rng, weights):
    if rng.random() < 0.04:
        return None
    return rng.choices(list(weights), weights=list(weights.values()))[0]


def audit(rng, as_of):
    inserted = datetime.combine(as_of - rng.randint(3, 100) * DAY,
                                time(rng.randrange(24), rng.randrange(60), rng.randrange(60)))
    return dict(INSERTED_TIME=inserted, MODIFIED_TIME=inserted + rng.randint(0, 2) * DAY,
                INSERTED_BY="SYN_IMPORT", MODIFIED_BY=rng.choice(("SYN_IMPORT", "SYN_REVIEW")))


def license_dates(rng, today, label):
    effective = today - rng.randint(40, 700) * DAY
    request = effective - rng.randint(1, 30) * DAY
    term = renewal = original = ce = None
    if label in ("Pending", "Approved", "Rejected", "Withdrawn", None):
        effective = None
        request = today - rng.randint(1, 35) * DAY
    elif label == "Terminated":
        term = effective + rng.randint(0, (today - effective).days) * DAY
    elif label == "Pending Termination":
        term = today + rng.randint(1, 29) * DAY
    elif label == "Active-Perpetual":
        ce = today + rng.randint(1, 365) * DAY
    elif label == "Active - Renewing":
        renewal = today + rng.randint(0, 30) * DAY
    elif label == "Active":
        renewal = today + rng.randint(0, 365) * DAY
    else:
        renewal = today - rng.randint(0, 30) * DAY
    if effective and (ce or rng.random() < 0.17):
        original = effective - rng.randint(1, 500) * DAY
        ce = today + rng.randint(1, 365) * DAY
    deleted = today if label == "Terminated" and rng.random() < 0.15 else None
    return dict(TRAN_EFT_DATE_D=effective, TRAN_REQ_DATE_D=request, LIC_TERM_DATE_D=term,
                RENEWAL_DATE_D=renewal, ORG_LIC_EFF_DATE_D=original, CE_RENEWAL_DATE_D=ce, END_Z=deleted)


def make_licenses(cfg, rng, rows, registry, agents):
    first_state = "AL" if "AL" in cfg.states else cfg.states[0]
    second_state = next((s for s in cfg.states if s != first_state), first_state)
    types = {s: [r["code"] for r in registry["ltp"] if r["state"] == s] for s in cfg.states}
    codes = {s: [r["code"] for r in registry["loa"] if r["state"] == s] for s in cfg.states}
    yes, no = FLAGS["Yes"], FLAGS["No"]
    for i, user in enumerate(agents, 1):
        resident = first_state if i == 1 else rng.choice(cfg.states)
        labels = LICENSE_CASES.get(i)
        if labels is None:
            n = rng.choices(range(6), weights=(11, 25, 31, 22, 8, 3))[0]
            labels = [weighted(rng, LICENSE_WEIGHTS) for _ in range(n)]
        for j, label in enumerate(labels, 1):
            state = resident if rng.random() < 0.55 else rng.choice(cfg.states)
            if i == 1:
                state = first_state if j < 3 else second_state
            line = 8000000001 + len(rows[LIC])
            number = f"SYN-{state}-{line - 8000000000:08d}" if rng.random() > 0.08 else None
            res_flag = yes if state == resident else no
            dates = license_dates(rng, cfg.as_of, label)
            if (i, j) in ((1, 1), (1, 2), (4, 1)):
                dates["RENEWAL_DATE_D"] = cfg.as_of + {(1, 1): 0, (1, 2): 30, (4, 1): 31}[i, j] * DAY
            if (i, j) == (1, 3):
                dates["END_Z"] = None
            if (i, j) == (6, 3):
                dates["END_Z"] = cfg.as_of
                dates["LIC_TERM_DATE_D"] = cfg.as_of - DAY
            if (i, j) == (3, 2):
                year = cfg.as_of.year
                while not calendar.isleap(year) or date(year, 2, 29) > cfg.as_of:
                    year -= 1
                effective = date(year, 2, 29)
                dates.update(TRAN_EFT_DATE_D=effective, TRAN_REQ_DATE_D=effective - DAY,
                             ORG_LIC_EFF_DATE_D=effective - 365 * DAY)
            row = {**audit(rng, cfg.as_of), USER: user, LINE: line, STATUS: LICENSE_CODES.get(label),
                   "LIC_JURIS_ID_C": state, "LICENSE_TYPE_C": rng.choice(types[state]) if rng.random() > .06 else None,
                   "LICENSE_NO_C": number, "RESI_JURIS_I": res_flag, "HOME_STATE_C": res_flag,
                   "DO_NOT_RENEW_I": yes if rng.random() < .08 else no, **dates,
                   "LIC_NOTES": rng.choice(("Synthetic import", "Renewal reviewed", None, None))}
            if i == 1 and j < 3:
                row.update(LICENSE_TYPE_C=types[state][0], LICENSE_NO_C="00000172")
            if (i, j) == (1, 1):
                row.update(DO_NOT_RENEW_I=yes, LIC_NOTES="Producer's synthetic review")
            if (i, j) == (5, 1) or (i > 7 and rng.random() < .08):
                row.update(HOME_STATE_C=None, DO_NOT_RENEW_I=None)
            rows[LIC].append(row)

            selected = rng.sample(codes[state], rng.choices(range(4), weights=(18, 42, 29, 11))[0])
            if (i, j) == (1, 1):
                selected = codes[state][:2]
            if (i, j) in ((1, 2), (5, 1)):
                selected = []
            if (i, j) in ((1, 3), (2, 1)):
                selected = codes[state][:1]
            for pos, code in enumerate(selected):
                removed = rng.random() < .19
                if i == 1:
                    removed = False
                if (i, j) == (2, 1):
                    removed = True
                earliest = row["TRAN_EFT_DATE_D"] or row["TRAN_REQ_DATE_D"]
                removal_date = cfg.as_of - rng.randint(0, (cfg.as_of - earliest).days) * DAY
                ends = [removal_date if removed else None]
                if (i, j, pos) == (1, 1, 0):
                    ends.append(removal_date)
                for end in ends:
                    rows[LOA].append({**audit(rng, cfg.as_of), LINE: line, "AGENT_AGENCY_APPOINTMENT_ID_C": None,
                                      "PROMPT_BUS_CODE": code, "END_DATE": end})


def contract_fields(cfg, rng, label, parent=None):
    start = term = None
    if label in ("Completed", "Terminated"):
        earliest = (parent and parent["START_DATE"]) or cfg.as_of - 1000 * DAY
        latest = (parent and parent["TERMINATION_DATE"]) or cfg.as_of
        start = earliest + rng.randint(0, (latest - earliest).days) * DAY
        if label == "Terminated":
            term = start + rng.randint(0, (latest - start).days) * DAY
    event = term or start or cfg.as_of - 100 * DAY
    return dict(**audit(rng, cfg.as_of), START_DATE=start, TERMINATION_DATE=term,
                LAST_MODIFIED_DATE=event + rng.randint(0, (cfg.as_of - event).days) * DAY,
                LAST_MODIFIED_BY=rng.choice(("SYN_SOURCE", "SYN_TEAM", None)),
                PRODUCTS=parent["PRODUCTS"] if parent else rng.choice(VOCAB["products"]),
                LINE_OF_BUSINESS=parent["LINE_OF_BUSINESS"] if parent else rng.choice(VOCAB["business_lines"]),
                WRITING_COMPANY=parent["WRITING_COMPANY"] if parent else rng.choice(VOCAB["companies"]),
                PREFERRED_COMMUNICATION_METHOD=rng.choice([*VOCAB["communication"], None]))


def make_contracts(cfg, rng, rows, agents, agencies):
    firm_literals, agent_literals = contract_codes(cfg.firm_encoding), contract_codes(cfg.agent_encoding)
    targeted = list(CONTRACT_WEIGHTS)
    for i, user in enumerate(agencies, 1):
        n = 3 if i <= 3 else 0 if i == 4 else rng.randrange(4)
        for j in range(n):
            label = targeted[(i - 1) * 3 + j] if i <= 3 else weighted(rng, CONTRACT_WEIGHTS)
            rows[FIRM].append({**contract_fields(cfg, rng, label), USER: user,
                               HEADER: f"SYN-FIRM-{i:06d}-{j+1:03d}", FIRM_STATUS: firm_literals.get(label),
                               "CONTRACT_TYPE": rng.choice(VOCAB["firm_types"]),
                               "CONTRACT_TYPE_CUST2": rng.choice(VOCAB["contract_types"])})
    # Reserve one orphan-free, unreferenced header even when random bulk rows are added.
    available = rows[FIRM][:-1]
    for i, user in enumerate(agents, 1):
        labels = AGENT_CASES.get(i)
        if labels is None:
            labels = [weighted(rng, CONTRACT_WEIGHTS) for _ in range(rng.randrange(4))]
        for j, label in enumerate(labels, 1):
            header = rng.choice(available) if rng.random() > .12 else None
            if i in (1, 2) and j == 1:
                header = available[0]
            if i == 1 and j == 2:
                header = None
            if i == 1 and j == 3:
                header = available[1]
            flag = rng.choices([FLAGS["Yes"], FLAGS["No"], None], weights=(17, 75, 8))[0]
            rows[AGENT].append({**contract_fields(cfg, rng, label, header), USER: user,
                                CONTRACT: f"SYN-CTR-{i:06d}-{j:03d}", AGENT_STATUS: agent_literals.get(label),
                                HEADER: header[HEADER] if header else None,
                                "AGENCY_INTERNAL_CODE_C": agency_code(header[USER]) if header else None,
                                "PRINCIPAL_YN": FLAGS["Yes"] if (i, j) == (1, 1) else flag,
                                "TYPE": rng.choice(VOCAB["agent_types"]), "TITLE_C": rng.choice(VOCAB["titles"]),
                                "CONTRACT_TYPE": rng.choice(VOCAB["contract_types"]),
                                "CONTRACT_COMMENTS": rng.choice(("Agent's synthetic file", "Reviewed", None))})


def generate(cfg: Config):
    rng = random.Random(cfg.seed)
    rows = {table: [] for table in TABLES}
    registry = code_registry(cfg.states)
    for label, indicator in PRODUCER_TYPES.items():
        rows[IND].append({**audit(rng, cfg.as_of), IND_ID: indicator, "PRODUCER_SHORT_NAME": label,
                          "PRODUCER_DESC": label})
    # Both roles draw from a common sequence of digit-only VARCHAR identifiers.
    codes = [str(10000001 + i) for i in range(cfg.individuals + cfg.agencies)]
    rng.shuffle(codes)
    agents, agencies = codes[:cfg.individuals], codes[cfg.individuals:]
    for indicator, users in ((AGENT_IND, agents), (AGENCY_IND, agencies)):
        for user in users:
            rows[KEY].append({**audit(rng, cfg.as_of), USER: user, IND_ID: indicator})
    for item in registry["loa"]:
        product = "HEALTH" if item["origin"] == "DOC" else item["code"].rsplit("_", 1)[1]
        rows[MAP].append(dict(State=item["state"], RegEd_LOA_Codes=item["code"],
                              RegEd_Line_Of_Authority=item["description"], ProductLine="SYN_" + product,
                              Producer_Type="SYN_INDIVIDUAL"))
    if cfg.profile == "fanout":
        state = "AL" if "AL" in cfg.states else cfg.states[0]
        witness = next(row for row in rows[MAP] if row["State"] == state)
        rows[MAP].append({**witness, "ProductLine": "SYN_SPECIALTY"})
    make_licenses(cfg, rng, rows, registry, agents)
    make_contracts(cfg, rng, rows, agents, agencies)
    return rows
