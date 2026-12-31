"""Which reads of the catalog an agent is given: what it asks for and the deployment binds, and nothing else."""
import pytest

from ihub_assets import ToolRequest
from ihub_semantic.investigation import tools

METRIC, LINEAGE = "catalog/get_metric", "catalog/get_lineage"
BOTH = {METRIC: "definition", LINEAGE: "lineage"}


def given(bindings, *selectors, mode="list"):
    allowed, denied = tools.grants(ToolRequest(mode, selectors), bindings)
    return {one.read: one.names for one in allowed}, [one.selector for one in denied]


def test_an_agent_is_given_what_it_asks_for_and_the_deployment_binds():
    assert given(BOTH, METRIC, LINEAGE) == ({"definition": (METRIC,), "lineage": (LINEAGE,)}, [])
    # Bound and not asked for, asked for and not bound: neither is given.
    assert given(BOTH, METRIC) == ({"definition": (METRIC,)}, [])
    assert given({METRIC: "definition"}, METRIC, LINEAGE) == ({"definition": (METRIC,)}, [LINEAGE])
    assert given({}, METRIC, LINEAGE) == ({}, [METRIC, LINEAGE])


def test_the_four_ways_to_ask_stay_apart():
    everything = {"definition": (METRIC,), "lineage": (LINEAGE,)}
    assert given(BOTH, mode="omitted") == given(BOTH, "*", mode="all") == (everything, ["*"])
    assert given(BOTH, "catalog/*") == (everything, [])
    assert given(BOTH, mode="none") == ({}, []) and given({}, mode="omitted") == ({}, ["*"])


@pytest.mark.parametrize("selector", ["read", "Read", "search", "execute", "Bash", "shell", "edit", "web", "agent", "todo", "get_metric", "definition",
                                      "read_definition", "other/get_metric", "other/*", "catalog", "catalog/", "catalog/get", "Catalog/get_metric", "*/get_metric"])
def test_no_other_name_stands_for_a_read(selector):
    allowed, denied = tools.grants(ToolRequest("list", (selector,)), BOTH)
    assert allowed == [] and [one.selector for one in denied] == [selector] and denied[0].reason


def test_several_names_may_stand_for_one_read():
    assert given({METRIC: "definition", "catalog/get_dataset": "definition"}, "catalog/*") == (
        {"definition": ("catalog/get_dataset", METRIC)}, [])
