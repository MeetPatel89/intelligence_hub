"""Published genetics catalog for the October 2026 ClinVar teaching sample."""

import csv

from .clinvar_fixture import BUNDLE

DOMAIN = "clinvar"
QUESTION = "Which variants have conflicting classifications for cystic fibrosis?"
P_LP = ["Pathogenic", "Likely pathogenic", "Pathogenic/Likely pathogenic"]
ONE_STAR = ["criteria provided, single submitter", "criteria provided, conflicting classifications"]

# A membership row looks up its interpretation and condition by primary key.
def lookup(table, key, column):
    return {"dialects": [{"dialect": "ANSI_SQL",
                          "expression": f"(SELECT x.{column} FROM {table} AS x WHERE x.{key} = t.{key})"}]}


def value(key, label, literals, *aliases):
    """One business value and the stored codes it stands for (expanded into a value mapping below)."""
    return {"label": label, "literals": literals, "aliases": list(aliases)}


def mapping(name, label, values):
    rows = [{"value": code, "label": v["label"], "synonyms": v["aliases"]} for v in values for code in v["literals"]]
    return "value_mapping", {"name": name, "domain": DOMAIN, "label": label, "values": rows}


def classifications(submitted):
    positive = P_LP if not submitted else ["Pathogenic", "Likely pathogenic", "pathogenic",
                                           "likely pathogenic", "Likely Pathogenic"]
    benign = ["Benign", "Likely benign", "likely benign", "Likely Benign"] if submitted else [
        "Benign", "Likely benign", "Benign/Likely benign"]
    values = [
        value("p_lp", "Pathogenic or likely pathogenic", positive, "P/LP"),
        value("b_lb", "Benign or likely benign", benign, "B/LB"),
        value("uncertain", "Uncertain significance", ["Uncertain significance"], "VUS"),
        value("drug_response", "Drug response", ["drug response"]),
        value("unspecified", "Classification not provided", ["not provided"]),
    ]
    if not submitted:
        values.append(value("conflicting", "Conflicting classifications", ["Conflicting classifications of pathogenicity"]))
    return values


def reviews(submitted):
    values = [
        value("one_star", "One-star review", ONE_STAR[:1] if submitted else ONE_STAR, "one star", "one-star"),
        value("expert_panel", "Expert panel review", ["reviewed by expert panel"], "three stars"),
        value("zero_stars", "Zero-star review", ["no assertion criteria provided", "no classification provided"]),
    ]
    if not submitted:
        values.append(value("two_stars", "Two-star review", ["criteria provided, multiple submitters, no conflicts"]))
    return values


def field(name, label=None, vocab=None):
    return {"name": name, "label": label or name.replace("_", " ").capitalize(), "expression": {"sql": name},
            "datatype": "String", "value_mapping": vocab}


def relationship(name, label, frm, to, column, *, join_type="left_outer"):
    """`frm` is the many side, as in Apache Ossie."""
    return ("relationship", {"name": name, "domain": DOMAIN, "label": label, "from": frm, "to": to,
                             "from_columns": [column], "to_columns": [column], "cardinality": "many_to_one",
                             "join_type": join_type})


def dataset(key, label, meaning, identity, fields, defaults, source=None, examples=()):
    return ("dataset", {"name": key, "label": label, "row_meaning": meaning, "primary_key": identity, "domain": DOMAIN,
                        "connection": DOMAIN, "fields": fields, "settings": {"default_columns": defaults},
                        "source": source or key, "ai_context": {"examples": list(examples)} if examples else None})


def example(key, question, ds, operations, count, keys=None):
    return ("test", {"name": key, "question": question, "domain": DOMAIN, "origin": "ClinVar 2026-10",
                     "expects": {"dataset": ds, "operations": operations, "row_count": count, "key_set": keys}})


def seed_elements():
    questions = [QUESTION, "Show P/LP interpretations", "Show one-star interpretations", "Show one-star submissions"]
    yield "domain", {"name": DOMAIN, "label": "ClinVar human genetics",
                     "description": "Germline classifications and their supporting submissions in six CFTR and PAH records.",
                     "owners": {"business": ["a.patel"], "developer": ["j.doe"], "reviewer": ["r.kim"]},
                     "identifier_default": {"field": "variants.vcv_accession", "pattern": r"VCV\d{9}",
                                            "example": "VCV000035839"}, "ai_context": {"examples": questions}}

    with (BUNDLE / "conditions.csv").open(encoding="utf-8", newline="") as stream:
        aliases = {"C0010674": ["CF"], "C0031485": ["PKU"]}
        conditions = [value(row["condition_id"].lower().replace(":", "_"), row["preferred_name"],
                            [row["condition_id"]], *aliases.get(row["condition_id"], []))
                      for row in csv.DictReader(stream)]
    for key, label, values in [
        ("clinvar_conditions", "Reported conditions", conditions),
        ("gene_symbols", "Selected genes", [value(x.lower(), x, [x]) for x in ("CFTR", "PAH")]),
        ("rcv_class", "Aggregate germline classification", classifications(False)),
        ("scv_class", "Submitted germline classification", classifications(True)),
        ("rcv_review", "Aggregate review status", reviews(False)), ("scv_review", "Submission review status", reviews(True)),
    ]:
        yield mapping(key, label, values)

    vid, rcv = field("variation_id", "Variation ID"), field("rcv_accession", "RCV accession")
    cid = field("condition_id", "Condition identifier", "clinvar_conditions")
    agg = [field("classification", vocab="rcv_class"), field("review_status", vocab="rcv_review")]
    yield dataset("variants", "Variants", "One ClinVar Variation ID", ["variation_id"],
                  [vid, field("vcv_accession", "VCV accession"), field("vcv_version"), field("gene", vocab="gene_symbols"),
                   field("preferred_name"), field("variant_type")], ["variation_id", "vcv_accession", "gene", "preferred_name"],
                  examples=["Which variants have conflicting classifications for a condition?",
                            "Which variants in CFTR are pathogenic?"])
    yield dataset("conditions", "Conditions", "One source-identified condition", ["condition_id"],
                  [cid, field("preferred_name")], ["condition_id", "preferred_name"])
    yield dataset("interpretations", "Interpretations", "One aggregate ClinVar condition record (RCV)", ["rcv_accession"],
                  [rcv, field("rcv_version"), vid, *agg], ["rcv_accession", "variation_id", "classification", "review_status"])
    yield dataset("submissions", "Submissions", "One submitted germline assertion (SCV)", ["scv_accession"],
                  [field("scv_accession", "SCV accession"), field("scv_version"), rcv, field("submitter"),
                   field("classification", vocab="scv_class"), field("review_status", vocab="scv_review")],
                  ["scv_accession", "rcv_accession", "submitter", "classification", "review_status"])
    looked_up = [{**field(name, label, vocab), "expression": lookup(table, key, column)}
                 for name, label, vocab, table, key, column in [
                     ("variation_id", "Variation ID", None, "interpretations", "rcv_accession", "variation_id"),
                     ("condition_name", None, None, "conditions", "condition_id", "preferred_name"),
                     ("classification", None, "rcv_class", "interpretations", "rcv_accession", "classification"),
                     ("review_status", None, "rcv_review", "interpretations", "rcv_accession", "review_status")]]
    yield dataset("interpretation_members", "Interpretations by condition",
                  "One aggregate interpretation and one member of its reported condition set",
                  ["rcv_accession", "condition_id"], [rcv, cid, *looked_up],
                  ["rcv_accession", "condition_id", "condition_name", "classification"], "interpretation_conditions")
    # One relationship per join; queries use it from either side.
    yield relationship("has_interpretation", "Interpretation for a listed condition", "interpretation_members",
                       "variants", "variation_id", join_type="inner")
    yield relationship("listed_in", "Interpretations listing this condition", "interpretation_members", "conditions",
                       "condition_id", join_type="inner")
    yield relationship("member_interpretation", "Parent interpretation", "interpretation_members", "interpretations",
                       "rcv_accession")
    yield relationship("variant", "Classified variant", "interpretations", "variants", "variation_id")
    yield relationship("submissions", "Linked germline submissions", "submissions", "interpretations", "rcv_accession",
                       join_type="inner")

    yield example("ex_cf_conflict", QUESTION, "variants", [{"related": {"relationship": "has_interpretation",
        "exists": True, "where": [
            {"field": "condition_id", "op": "in", "values": ["C0010674"]},
            {"field": "classification", "op": "in", "values": ["Conflicting classifications of pathogenicity"]}]}}],
        1, ["35839"])
    for key, question, ds, column, literals, count in [
        ("ex_p_lp", questions[1], "interpretations", "classification", P_LP, 19),
        ("ex_rcv_review", questions[2], "interpretations", "review_status", ONE_STAR, 15),
        ("ex_scv_review", questions[3], "submissions", "review_status", ONE_STAR[:1], 100),
    ]:
        yield example(key, question, ds, [{"filter": {"field": column, "op": "in", "values": literals}}], count)


def workbench_samples():
    match = """FROM interpretations AS i
  JOIN interpretation_conditions AS m ON m.rcv_accession = i.rcv_accession"""
    where = """m.condition_id = 'C0010674'
    AND i.classification = 'Conflicting classifications of pathogenicity'"""
    return [
        {"name": "Variants with a reported conflict for cystic fibrosis", "question": QUESTION, "dialect": "tsql",
         "sql": f"""SELECT v.variation_id, v.vcv_accession
FROM variants AS v
WHERE EXISTS (
  SELECT 1 {match}
  WHERE i.variation_id = v.variation_id AND {where}
)"""},
        {"name": "The submissions behind the same result", "question": QUESTION, "dialect": "tsql",
         "sql": f"""SELECT v.variation_id, v.vcv_accession, i.rcv_accession, s.scv_accession, s.submitter,
       s.classification AS submitted_classification
FROM variants AS v
JOIN interpretations AS i ON i.variation_id = v.variation_id
JOIN interpretation_conditions AS m ON m.rcv_accession = i.rcv_accession
JOIN submissions AS s ON s.rcv_accession = i.rcv_accession
WHERE {where}"""},
        {"name": "Conditions listed together on one interpretation",
         "question": "Which conditions are listed on RCV000763150?", "dialect": "tsql",
         "sql": """SELECT i.rcv_accession, c.condition_id, c.preferred_name, i.classification
FROM interpretations AS i
JOIN interpretation_conditions AS m ON m.rcv_accession = i.rcv_accession
JOIN conditions AS c ON c.condition_id = m.condition_id
WHERE i.rcv_accession = 'RCV000763150'
ORDER BY c.condition_id"""},
    ]
