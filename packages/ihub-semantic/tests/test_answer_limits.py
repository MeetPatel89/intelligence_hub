"""How many rows an answer returns: 200 unless its plan says, 50,000 at most, and a deployment may lower both."""
import os
import subprocess
import sys

import pytest

from ihub_semantic import config
from ihub_semantic.semantic_query import OPTIONAL_RULES, MetricQuery, RowsQuery

READ = ("from ihub_semantic.semantic_query import OPTIONAL_RULES, RowsQuery, MetricQuery\n"
        "print(RowsQuery(dataset='d').limit, MetricQuery(metrics=['m']).limit, OPTIONAL_RULES)\n"
        "RowsQuery(dataset='d', limit=1000)\n"
        "RowsQuery(dataset='d', limit=1001)\n")


def started(**settings):
    """A process started with `settings`: they are read once, when the library is first imported."""
    return subprocess.run([sys.executable, "-c", READ], env={**os.environ, **settings}, capture_output=True, text=True)


def test_an_answer_has_200_rows_unless_its_plan_says_and_50000_at_most():
    assert (config.ANSWER_ROWS, config.ANSWER_MAX_ROWS) == (200, 50_000)
    assert RowsQuery(dataset="d").limit == MetricQuery(metrics=["m"]).limit == 200
    assert RowsQuery(dataset="d", limit=50_000).limit == 50_000
    with pytest.raises(ValueError, match="less than or equal to 50000"):
        RowsQuery(dataset="d", limit=50_001)
    # The planner is told the limits it is held to.
    assert OPTIONAL_RULES.endswith("a whole number from 1 to 50000, 200 when left out.")


def test_a_deployment_lowers_the_rows_of_an_answer_and_the_planner_is_told():
    lowered = started(CATALOG_ANSWER_ROWS="50", CATALOG_ANSWER_MAX_ROWS="1000")
    assert lowered.stdout.startswith("50 50 ") and "from 1 to 1000, 50 when left out." in lowered.stdout
    assert lowered.returncode != 0 and "less than or equal to 1000" in lowered.stderr


@pytest.mark.parametrize("settings, reason", [
    ({"CATALOG_ANSWER_MAX_ROWS": "50001"}, "CATALOG_ANSWER_MAX_ROWS must be between 1 and 50000."),
    ({"CATALOG_ANSWER_ROWS": "0"}, "CATALOG_ANSWER_ROWS must be between 1 and 50000."),
    ({"CATALOG_ANSWER_ROWS": "many"}, "CATALOG_ANSWER_ROWS must be a number between 1 and 50000."),
    ({"CATALOG_ANSWER_ROWS": "500", "CATALOG_ANSWER_MAX_ROWS": "100"}, "CATALOG_ANSWER_ROWS must be at most CATALOG_ANSWER_MAX_ROWS."),
])
def test_limits_that_cannot_hold_stop_startup(settings, reason):
    refused = started(**settings)
    assert refused.returncode != 0 and reason in refused.stderr
