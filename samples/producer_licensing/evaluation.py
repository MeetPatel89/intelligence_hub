"""Independent Python expected counts and reference queries for the same questions."""
from collections import defaultdict

from .fixtures import DAY
from .reference import (
    AGENT, AGENT_IND, AGENT_STATUS, CONTRACT, FIRM, FIRM_STATUS, HEADER, IND, IND_ID, KEY, LIC, LICENSE_CODES,
    LINE, LOA, MAP, STATUS, USER, code_registry, contract_codes,
)


def cases(cfg, rows):
    tests = []
    def add(key, question, grain, expected, sql):
        tests.append(dict(id=key, input=question, expectedOutput=expected,
                          metadata=dict(grain=grain, reference_sql=sql)))

    for label in ("Terminated", "Rejected"):
        code = LICENSE_CODES[label]
        subset = [r for r in rows[LIC] if r[STATUS] == code]
        add(f"{label.lower()}_lines", f"How many license lines have exact status {label}?", "license line",
            len(subset), f"SELECT COUNT(*) FROM dbo.{LIC} WHERE {STATUS} = {code}")
        for table, grain, field, encoding in ((AGENT, "individual contract", AGENT_STATUS, cfg.agent_encoding),
                                              (FIRM, "agency contract header", FIRM_STATUS, cfg.firm_encoding)):
            value = contract_codes(encoding)[label]
            add(f"{label.lower()}_{table.lower()}", f"How many {grain}s have status {label}?", grain,
                sum(r[field] == value for r in rows[table]),
                f"SELECT COUNT(*) FROM dbo.{table} WHERE {field} = '{value}'")
        if label == "Terminated":
            add("terminated_producers", "How many distinct producers have a terminated license line?", "producer",
                len({r[USER] for r in subset}), f"SELECT COUNT(DISTINCT {USER}) FROM dbo.{LIC} WHERE {STATUS} = {code}")

    state = "AL" if "AL" in cfg.states else cfg.states[0]
    item = next(r for r in code_registry(cfg.states)["loa"] if r["state"] == state)
    description = item["description"]
    by_line = defaultdict(list)
    for r in rows[LOA]:
        by_line[r[LINE]].append(r)
    relevant = {r[LINE] for r in rows[LIC] if r["LIC_JURIS_ID_C"] == state}
    matching = [r for r in rows[LOA] if r[LINE] in relevant and r["PROMPT_BUS_CODE"] == item["code"]]
    # EXISTS keeps the association grain when a code maps to more than one product in the fanout profile.
    authority_join = (f" FROM dbo.{LOA} a JOIN dbo.{LIC} l ON l.{LINE} = a.{LINE}"
                      f" WHERE l.LIC_JURIS_ID_C = '{state}' AND EXISTS (SELECT 1 FROM dbo.{MAP} m"
                      " WHERE m.State = l.LIC_JURIS_ID_C AND m.RegEd_LOA_Codes = a.PROMPT_BUS_CODE"
                      f" AND m.RegEd_Line_Of_Authority = '{description}')")
    add("authority_history", f"How many {state} {description} LOA associations are recorded, including removed rows?",
        "LOA association", len(matching), "SELECT COUNT(*)" + authority_join)
    add("authority_lines", f"How many distinct {state} license lines have an unremoved {description} LOA?",
        "license line", len({r[LINE] for r in matching if r["END_DATE"] is None}),
        f"SELECT COUNT(DISTINCT a.{LINE})" + authority_join + " AND a.END_DATE IS NULL")
    exists = f"SELECT 1 FROM dbo.{LOA} a WHERE a.{LINE} = l.{LINE}"
    add("no_loa", "How many license lines have no recorded LOA associations?",
        "license line", sum(not by_line[r[LINE]] for r in rows[LIC]),
        f"SELECT COUNT(*) FROM dbo.{LIC} l WHERE NOT EXISTS ({exists})")
    add("only_removed", "How many license lines have LOA records, all of them removed?", "license line",
        sum(bool(rs) and all(r["END_DATE"] is not None for r in rs) for rs in by_line.values()),
        f"SELECT COUNT(*) FROM dbo.{LIC} l WHERE EXISTS ({exists}) AND NOT EXISTS ({exists} AND a.END_DATE IS NULL)")
    end = cfg.as_of + 30*DAY
    add("renewal_window", f"How many license lines have a license renewal date from {cfg.as_of} through {end}, inclusive?",
        "license line", sum(bool(r["RENEWAL_DATE_D"] and cfg.as_of <= r["RENEWAL_DATE_D"] <= end) for r in rows[LIC]),
        f"SELECT COUNT(*) FROM dbo.{LIC} WHERE RENEWAL_DATE_D BETWEEN '{cfg.as_of}' AND '{end}'")
    active_code = LICENSE_CODES["Active"]
    add("active_do_not_renew", "How many undeleted license lines with exact status Active are marked Do Not Renew?",
        "license line", sum(r[STATUS] == active_code and r["DO_NOT_RENEW_I"] == "Y" and r["END_Z"] is None for r in rows[LIC]),
        f"SELECT COUNT(*) FROM dbo.{LIC} WHERE {STATUS} = {active_code} AND DO_NOT_RENEW_I = 'Y' AND END_Z IS NULL")
    agency = rows[FIRM][0][USER]
    headers = {r[HEADER] for r in rows[FIRM] if r[USER] == agency}
    contracts = [r for r in rows[AGENT] if r[HEADER] in headers]
    link = (f" FROM dbo.{AGENT} a JOIN dbo.{FIRM} f ON f.{HEADER} = a.{HEADER}"
            f" WHERE f.{USER} = '{agency}'")
    add("agency_individuals", f"How many distinct individuals have a contract linked to any header of agency {agency}?",
        "individual producer", len({r[USER] for r in contracts}), f"SELECT COUNT(DISTINCT a.{USER})" + link)
    add("agency_contracts", f"How many individual contracts are linked to any header of agency {agency}?",
        "individual contract", len(contracts), f"SELECT COUNT(a.{CONTRACT})" + link)
    referenced = {r[HEADER] for r in rows[AGENT]}
    add("empty_headers", "How many agency contract headers have no linked individual contracts?", "agency contract header",
        sum(r[HEADER] not in referenced for r in rows[FIRM]),
        f"SELECT COUNT(*) FROM dbo.{FIRM} f WHERE NOT EXISTS (SELECT 1 FROM dbo.{AGENT} a WHERE a.{HEADER} = f.{HEADER})")

    members = {r[USER] for r in rows[KEY] if r[IND_ID] == AGENT_IND}
    open_lines = {r[LINE] for r in matching if r["END_DATE"] is None}
    licensed = {r[USER] for r in rows[LIC] if r[LINE] in open_lines and r[STATUS] == active_code and r["END_Z"] is None}
    completed = contract_codes(cfg.agent_encoding)["Completed"]
    all_headers = {r[HEADER] for r in rows[FIRM]}
    contracted = {r[USER] for r in rows[AGENT] if r[AGENT_STATUS] == completed and r[HEADER] in all_headers}
    add("indicator_licensed_contracted",
        f"How many agents have an undeleted {state} license line with exact "
        f"status Active and an unremoved {description} LOA on that line, plus a Completed individual contract "
        "linked to an agency contract header?", "producer", len(members & licensed & contracted),
        f"SELECT COUNT(*) FROM dbo.{KEY} k JOIN dbo.{IND} i ON i.{IND_ID} = k.{IND_ID} "
        f"WHERE i.{IND_ID} = {AGENT_IND} AND EXISTS (SELECT 1" + authority_join +
        f" AND a.END_DATE IS NULL AND l.END_Z IS NULL AND l.{STATUS} = {active_code} AND l.{USER} = k.{USER}) "
        f"AND EXISTS (SELECT 1 FROM dbo.{AGENT} a JOIN dbo.{FIRM} f ON f.{HEADER} = a.{HEADER} "
        f"WHERE a.{USER} = k.{USER} AND a.{AGENT_STATUS} = '{completed}')")
    return tests
