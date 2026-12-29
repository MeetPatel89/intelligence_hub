"""Every field name a stored typed query writes is read once: for what it depends on, and for a rename."""
import copy

from ihub_semantic import config, refs, rename, store
from ihub_semantic.compiler import compile_semantic
from ihub_semantic.db import catalog_conn
from ihub_semantic.deps import dependencies, dependents, query_names, query_refs
from ihub_semantic.models import normalize
from ihub_semantic.semantic_query import parse_query
from ihub_semantic.sources import active_source
from ihub_semantic.storage.tables import studio_releases
from ihub_semantic.studio import provenance

DOMAIN = "producer_licensing"
LISTED = {"type": "rows", "dataset": "licenses", "columns": ["license_id", "licenses.state"],
          "filters": [{"field": "status", "values": ["A"]}],
          "related": [{"relationship": "covers_product_line",
                       "where": [{"field": "license_product_lines.product_line", "values": ["AH"]}]}],
          "include": [{"relationship": "licenses_held_by", "columns": ["name"],
                       "where": [{"field": "licenses_held_by.home_state", "values": ["OH"]}]}],
          "order_by": [{"by": "producers.name"}, {"by": "licenses.license_id", "desc": True}]}
COUNTED = {"type": "rows", "dataset": "licenses",
           "count": {"group_by": ["state", "licenses_held_by.home_state", "producers.holder_key"]},
           "order_by": [{"by": "count"}, {"by": "producers.home_state", "desc": True}]}
MEASURED = {"type": "metric", "metrics": ["active_licenses"],
            "dimensions": ["producers.home_state", {"field": "termination_date", "grain": "month"}],
            "filters": [{"field": "licenses.state", "values": ["OH"]}],
            "order_by": [{"by": "termination_date_month"}, {"by": "active_licenses", "desc": True}]}
QUERIES = {"listed": LISTED, "counted": COUNTED, "measured": MEASURED}


def verified(name, query):
    return normalize("verified_query", {
        "name": name, "domain": DOMAIN, "connection": config.CONNECTION, "dialect": "sqlite", "status": "verified",
        "question": f"The {name} licenses", "sql": "SELECT COUNT(*) AS total FROM PRODUCER_LICENSES",
        "semantic_query": copy.deepcopy(query)})


def catalog():
    model = store.published_model().copy()
    for name, query in QUERIES.items():
        model.put("verified_query", name, verified(name, query))
    return model


def renamed(ref, new_id):
    """The three queries after a rename, each still a query the renamed catalog compiles."""
    model = rename.rewrite(catalog(), ref, new_id)
    queries = {name: model.get("verified_query", name)["semantic_query"] for name in QUERIES}
    for query in queries.values():
        compile_semantic(parse_query(copy.deepcopy(query)), model, "tsql")
    return queries


def test_a_query_depends_on_every_field_it_names():
    model = catalog()
    assert query_refs(model, LISTED) == [
        "dataset:licenses", "dataset:licenses/fields/license_id", "dataset:licenses/fields/state",
        "dataset:licenses/fields/status", "relationship:covers_product_line", "relationship:licenses_held_by",
        "dataset:license_product_lines/fields/product_line", "dataset:producers/fields/home_state",
        "dataset:producers/fields/name"]
    assert query_refs(model, COUNTED) == [
        "dataset:licenses", "dataset:licenses/fields/state", "relationship:licenses_held_by",
        "dataset:producers/fields/home_state", "dataset:producers/fields/holder_key"]
    measured = query_refs(model, MEASURED)
    assert measured[:2] == ["metric:active_licenses", "dataset:licenses"] and measured[-4:] == [
        "dataset:licenses/fields/state", "relationship:licenses_held_by", "dataset:producers/fields/home_state",
        "dataset:licenses/fields/termination_date"]
    # An order names a field the query shows by default; "count" and a metric's name are no field.
    assert query_refs(model, {"dataset": "licenses", "order_by": [{"by": "license_number"}]}) == [
        "dataset:licenses", "dataset:licenses/fields/license_number"]
    # So a field a query only filters a related dataset by, or groups by, has that query as a dependent.
    assert dependents(model, "dataset:producers/fields/home_state") == [
        "verified_query:listed", "verified_query:counted", "verified_query:measured"]
    assert "verified_query:listed" in dependents(model, "dataset:license_product_lines/fields/product_line")
    # The names as the walk read them: where each is written, whose field it is, and what it crosses.
    read = [(name.site, name.dataset, name.field, name.qualifier, name.crosses) for name in query_names(model, copy.deepcopy(COUNTED))]
    assert read == [("group_by", "licenses", "state", None, None),
                    ("group_by", "producers", "home_state", "licenses_held_by", "licenses_held_by"),
                    ("group_by", "producers", "holder_key", "producers", "licenses_held_by"),
                    ("order_by", "producers", "home_state", "producers", "licenses_held_by")]


def test_a_rename_reaches_every_place_a_query_writes_the_name():
    names = renamed("dataset:producers/fields/name", "producer_name")
    assert names["listed"]["include"][0]["columns"] == ["producer_name"]
    assert names["listed"]["order_by"][0] == {"by": "producers.producer_name"}
    # Nothing is added to a query: a metric query and a related step have no columns to gain.
    assert set(names["measured"]) == set(MEASURED) and set(names["listed"]["related"][0]) == {"relationship", "where"}
    assert names["counted"] == COUNTED and names["measured"] == MEASURED

    home = renamed("dataset:producers/fields/home_state", "base_state")
    assert home["listed"]["include"][0]["where"][0]["field"] == "licenses_held_by.base_state"
    assert home["counted"]["count"]["group_by"] == ["state", "licenses_held_by.base_state", "producers.holder_key"]
    assert home["counted"]["order_by"] == [{"by": "count"}, {"by": "producers.base_state", "desc": True}]
    assert home["measured"]["dimensions"][0] == "producers.base_state"

    state = renamed("dataset:licenses/fields/state", "jurisdiction")
    assert state["listed"]["columns"] == ["license_id", "licenses.jurisdiction"]
    assert state["counted"]["count"]["group_by"][0] == "jurisdiction"
    assert state["measured"]["filters"][0]["field"] == "licenses.jurisdiction"

    ended = renamed("dataset:licenses/fields/termination_date", "ended_on")
    assert ended["measured"]["dimensions"][1] == {"field": "ended_on", "grain": "month"}
    assert ended["measured"]["order_by"][0] == {"by": "ended_on_month"}

    held = renamed("relationship:licenses_held_by", "held_by")
    assert held["listed"]["include"][0]["relationship"] == "held_by"
    assert held["listed"]["include"][0]["where"][0]["field"] == "held_by.home_state"
    assert held["counted"]["count"]["group_by"] == ["state", "held_by.home_state", "producers.holder_key"]

    agents = renamed("dataset:producers", "agents")
    assert agents["listed"]["order_by"][0] == {"by": "agents.name"}
    assert agents["counted"]["count"]["group_by"] == ["state", "licenses_held_by.home_state", "agents.holder_key"]
    assert agents["counted"]["order_by"][1]["by"] == "agents.home_state" and agents["measured"]["dimensions"][0] == "agents.home_state"
    assert renamed("dataset:license_product_lines", "lines")["listed"]["related"][0]["where"][0]["field"] == "lines.product_line"
    assert renamed("dataset:licenses", "permits")["listed"]["columns"] == ["license_id", "permits.state"]

    in_force = renamed("metric:active_licenses", "in_force")
    assert in_force["measured"]["metrics"] == ["in_force"]
    assert in_force["measured"]["order_by"][1] == {"by": "in_force", "desc": True}


def test_an_approval_signed_before_every_name_was_a_dependency_is_accepted_once_and_re_signed():
    query = verified("listed", LISTED)
    cs = store.create_change_set("Listed licenses", "steward")["id"]
    store.add_proposal(cs, "verified_query", "listed", after=query, author="steward")
    for proposal in store.list_proposals(cs):
        store.decide_proposal(proposal["id"], "accept", "steward", "reviewer")
    version = store.publish_change_set(cs, "steward", waiver="test")
    model = store.published_model()
    query = model.get("verified_query", "listed")
    before, current = provenance.signature(model, query, earlier=True), provenance.signature(model, query)
    assert before != current
    # A query that names fields in its filters, columns and dimensions alone is signed as it was.
    plain = verified("plain", {"type": "rows", "dataset": "licenses", "columns": ["state"], "filters": LISTED["filters"],
                               "related": [{"relationship": "covers_product_line"}]})
    assert dependencies(model, "verified_query", plain) == dependencies(model, "verified_query", plain, earlier=True)
    with catalog_conn() as c:
        c.execute(studio_releases.insert().values(
            version=version, query_id="listed", signature=before, session_id="S-test",
            schema_hash=provenance.schema_signature(active_source().metadata({"PRODUCER_LICENSES"}))))
    assert provenance.receipt(model, query)["signature"] == current
    with catalog_conn() as c:
        assert c.column(studio_releases.select().with_only_columns(studio_releases.c.signature)) == [current]
    # What it covers is unchanged: an edit to a dataset it reads still leaves it without a receipt.
    edited = model.copy()
    edited.dataset("producers")["fields"][1]["expression"] = {"sql": "UPPER(NAME)"}
    assert provenance.receipt(edited, query, version) is None


def test_a_certification_given_before_is_read_against_what_it_relied_on_then():
    model = catalog()
    ref = "verified_query:listed"

    def kept(names):
        return {dep: refs.digest(refs.body_of(model, dep)) for dep in names if not dep.startswith("domain:")}

    before = kept(dependencies(model, "verified_query", model.get("verified_query", "listed"), earlier=True))
    assert refs.stale_reasons(before, refs.deps(model, ref, "implementation")) == [
        "dataset:license_product_lines/fields/product_line", "dataset:producers/fields/home_state", "dataset:producers/fields/name"]
    assert refs.stale_reasons(before, refs.deps(model, ref, "implementation", recorded=before)) == []
    edited = model.copy()
    edited.dataset("licenses")["fields"][2]["expression"] = {"sql": "UPPER(LIC_JURIS_ID_C)"}
    edited.dataset("producers")["fields"][2]["expression"] = {"sql": "UPPER(HOME_STATE)"}
    # It still goes stale for what it listed, and not for a field it never did.
    assert refs.stale_reasons(before, refs.deps(edited, ref, "implementation", recorded=before)) == [
        "dataset:licenses", "dataset:licenses/fields/state"]
    # One given now lists every field the query names, and goes stale for each.
    now = refs.deps(model, ref, "implementation")
    assert refs.stale_reasons(now, refs.deps(edited, ref, "implementation", recorded=now)) == [
        "dataset:licenses", "dataset:licenses/fields/state", "dataset:producers/fields/home_state"]
