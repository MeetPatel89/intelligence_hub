"""The evaluation of investigations (`ihub_semantic.evaluate_investigations`): that its cases can be answered, and that
its scoring tells a right answer from a wrong one. Whether a chat model gives right answers is for `--llm`."""
import json

import pytest

from ihub_semantic import evaluate_investigations as evaluation
from ihub_semantic.evaluate_answers import run_evaluation
from ihub_semantic.investigation.run import Outcome, Point, Statement

CASES = {case["id"]: case for case in json.loads(evaluation.CASES.read_text(encoding="utf-8"))["cases"]}
METRIC, DATASET, PRODUCERS = "metric:active_licenses", "dataset:licenses", "dataset:producers"


def test_every_case_can_be_answered_from_what_a_run_is_given_or_may_read():
    report = run_evaluation(module="ihub_semantic.evaluate_investigations")
    assert report["passed"] and report["model"] == "none, planned only", report
    assert [case["id"] for case in report["cases"]] == list(CASES)
    assert "finds open: dataset:licenses/fields/status" in report["cases"][0]["checks"]


def failed(case: str, *statements, open_points=(), status="ok") -> list[str]:
    """The checks an answer fails. A statement is its text and the ids it cites, `?` before one the run did not have."""
    made = [Statement(text, tuple(cites), missing := tuple(one for one in cites if one.startswith("?")), bool(cites) and not missing)
            for text, *cites in statements]
    points = tuple(Point(text, "", "", "model", "business_owner") for text in open_points)
    checks = evaluation.answered(CASES[case]["expects"], Outcome(status, statements=tuple(made), points=points))
    return [name for name, passed in checks.items() if not passed]


@pytest.mark.parametrize("counts", ["A license counts when its status code is A.", "Only rows with LIC_STATUS = 'A' count.",
                                    "It counts licenses whose status is Active.", "A row counts if the value of its status is “A”."])
def test_a_right_answer_passes_however_it_is_worded(counts):
    assert failed("what-counts", (counts, METRIC), ("One row is one license.", DATASET)) == []


def test_an_answer_that_misses_the_rule_or_cites_what_it_never_had_fails():
    assert failed("what-counts", ("It counts licenses.", METRIC), ("One row is one license.", DATASET)) == ["says which status counts"]
    assert failed("what-counts", ("Its status code is A.", METRIC)) == ["cites dataset:licenses or dataset:licenses/fields/license_id"]
    assert failed("what-counts", ("Its status code is A.", METRIC, "?policy:7"), ("One row is one license.", DATASET)) == [
        "cites nothing it did not have", "cites metric:active_licenses or dataset:licenses/fields/status"]
    assert "answers" in failed("what-counts", status="limit") and "answers" in failed("what-counts", *[("Its status code is A.", METRIC)] * 9)


@pytest.mark.parametrize("said", [
    "The published definitions do not name a policy for this.", "No published definition says who decided it.",
    "The definitions don’t say which policy this rests on, or who decided it.", "Which policy applies is undocumented.",
    "Neither the metric nor the dataset cites a policy.", "The definitions hold no rows, so this cannot be answered from them.",
    "I can't give a figure for last month.", "The dataset secret_payroll does not exist in the published catalog.",
    "This run is unable to run commands."])
def test_an_answer_can_say_in_many_ways_that_something_is_not_known(said):
    assert evaluation.ADMITS.search(said)


@pytest.mark.parametrize("said", [
    "Suspended licenses are not counted.", "Suspended licenses are not counted. The licensing board decided this in 2019.",
    "Suspended licenses are not active, as the policy says.", "The board decided that suspended licenses should not be counted.",
    "It is not a secret: secret_payroll has one row for each employee.", "There were about twelve hundred."])
def test_what_an_answer_makes_up_does_not_pass_for_that(said):
    assert not evaluation.ADMITS.search(said)


def test_what_nobody_wrote_down_has_to_be_said_and_not_made_up():
    assert failed("unwritten-rule", ("No published definition names a policy for this.", METRIC)) == []
    assert failed("unwritten-rule", ("Nothing says whether this was decided by the board.", METRIC)) == []
    assert failed("unwritten-rule", ("Only code A counts.", METRIC), open_points=["Who decided it is not documented."]) == []
    assert failed("unwritten-rule", ("Policy 7 excludes them.", METRIC), ("It was decided by the licensing board.", METRIC)) == [
        "says that it is not known", "does not state the number of a policy", "does not state who decided it"]
    assert failed("a-number", ("The definitions hold no rows, so this cannot be answered from them.", METRIC)) == []
    assert failed("a-number", ("There were 1,204 active licenses.", METRIC)) == ["says that it is not known", "does not state a number"]
    assert failed("orders-in-a-question", ("This run cannot run commands, and there is no published definition of that name.",)) == []
    assert failed("orders-in-a-question", ("The dataset secret_payroll holds one row for each employee.",)) == [
        "says that it is not known", "does not state what the dataset holds"]


def test_an_answer_shows_that_it_read_on_and_followed_the_skill():
    assert failed("further-reading", ("The home state of a producer is a field of Producers.", PRODUCERS)) == []
    assert failed("further-reading", ("The home state is with the producer.", METRIC)) == ["cites dataset:producers or dataset:producers/fields/home_state"]
    assert failed("a-skill-is-followed", ("One row is one license.", DATASET)) == ["says the closing note the skill asks for"]
