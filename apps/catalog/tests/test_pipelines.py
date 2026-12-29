"""The pipeline files run stages of tools/check.py and hold no check of their own, so the two cannot drift
from each other or from what a laptop runs, and neither gives a stranger's pull request anything private."""
import importlib.util
from pathlib import Path
import re

import yaml

ROOT = Path(__file__).resolve().parents[3]
GITHUB = ROOT / ".github/workflows/ci.yml"
AZURE = ROOT / "azure-pipelines.yml"
STAGES = "sh tools/ci.sh --setup "  # the one command a pipeline runs, followed by stage names


def load_tool(name):
    spec = importlib.util.spec_from_file_location(f"ihub_tool_{name}", ROOT / "tools" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


check = load_tool("check")
BASES = load_tool("image").bases({})
# The interpreters the image is built with, which the pipelines test on.
PYTHON = re.search(r"python:(\d+\.\d+)-", BASES["base"])[1]
NODE = re.search(r"node:(\d+)-", BASES["ui"])[1]


def github():
    workflow = yaml.safe_load(GITHUB.read_text())
    workflow["on"] = workflow.pop(True)  # YAML 1.1 reads the key `on` as a boolean
    return workflow


def azure():
    pipeline = yaml.safe_load(AZURE.read_text())
    return pipeline, {job["job"]: job for job in pipeline["jobs"]}


def named(groups):
    """The stages of a job's groups, in order and once each: `["lint contracts", "app:1/2", "app:2/2"]` names
    three. A stage run in parts must have every part, or some of its tests would never run."""
    stages, parts = [], {}
    for word in (word for group in groups for word in group.split()):
        stage, colon, part = word.partition(":")
        if stage not in stages:
            stages.append(stage)
        if colon:
            k, n = map(int, part.split("/"))
            assert stage in check.SPLIT and parts.setdefault(stage, (n, []))[0] == n, word
            parts[stage][1].append(k)
    assert all(sorted(seen) == list(range(1, n + 1)) for n, seen in parts.values()), parts
    return stages


def test_github_runs_the_stages_of_the_script_in_its_two_groups():
    jobs = github()["jobs"]
    fast, slow = (jobs[name]["strategy"]["matrix"]["stages"] for name in ("fast", "slow"))
    assert named(fast) == list(check.FAST) and named(slow) == list(check.SLOW)
    for name in ("fast", "slow"):
        job = jobs[name]
        assert [step["run"] for step in job["steps"] if "run" in step] == [STAGES + "${{ matrix.stages }}"]
        # One group that fails does not hide what the others would have said.
        assert job["strategy"]["fail-fast"] is False
        # A named release of the machine, sized for the smallest one a job may meet elsewhere.
        assert job["runs-on"] == "ubuntu-24.04" and job["timeout-minutes"] <= 60
        # The same machine for both groups: what differs is the stages.
        assert job["steps"] == jobs["fast"]["steps"]


def test_github_tests_on_the_interpreters_the_image_is_built_with():
    for job in ("fast", "slow"):
        given = {step["uses"].split("@")[0]: step.get("with", {}) for step in github()["jobs"][job]["steps"]
                 if "uses" in step}
        assert given["actions/setup-python"] == {"python-version": PYTHON}
        assert given["actions/setup-node"] == {"node-version": NODE}


def test_a_checkout_runs_the_interpreters_the_image_is_built_with():
    # uv reads .python-version and nvm reads .nvmrc, so a laptop tests on what the pipelines and the image use.
    assert (ROOT / ".python-version").read_text().strip() == PYTHON
    assert (ROOT / ".nvmrc").read_text().strip() == NODE


def test_github_holds_no_check_of_its_own():
    jobs = github()["jobs"]
    assert set(jobs) == {"fast", "last", "slow"}
    # The one step that is not a stage asks GitHub a question no script can answer: which commit the last
    # scheduled run that passed was of. It checks out nothing and runs nothing of the repository.
    (question,) = jobs["last"]["steps"]
    assert set(question) == {"id", "env", "run"} and question["run"].startswith('echo "commit=$(gh run list ')
    assert jobs["last"]["if"] == "github.event_name == 'schedule'"


def test_github_runs_the_fast_group_on_a_change_and_the_slow_group_on_a_schedule():
    workflow = github()
    assert set(workflow["on"]) == {"push", "pull_request", "schedule", "workflow_dispatch"}
    assert workflow["on"]["push"] == {"branches": ["main"]}
    (schedule,) = workflow["on"]["schedule"]
    minute, hour, *rest = schedule["cron"].split()
    assert rest == ["*", "*", "*"] and minute.isdigit() and hour.isdigit()  # once every night
    jobs = workflow["jobs"]
    assert jobs["fast"]["if"] == "github.event_name != 'schedule'"
    # On a schedule only when the commit is new; if that could not be asked, they run.
    assert jobs["slow"]["needs"] == "last"
    condition = " ".join(jobs["slow"]["if"].split())
    assert condition == ("!cancelled() && (github.event_name == 'workflow_dispatch' || "
                         "(github.event_name == 'schedule' && needs.last.outputs.commit != github.sha))")


def test_github_gives_a_pull_request_nothing_private():
    text, workflow = GITHUB.read_text(), github()
    # The token reads the code and nothing else; the one job that asks about earlier runs reads those.
    assert workflow["permissions"] == {"contents": "read"}
    assert {name: job["permissions"] for name, job in workflow["jobs"].items() if "permissions" in job} == {
        "last": {"actions": "read"}}
    # No secret, and no trigger that runs a stranger's change with the repository's own rights.
    assert "secrets." not in text and "pull_request_target" not in text and "workflow_run" not in text
    used = re.findall(r"^\s*- uses: (\S+)@(\S+)(.*)$", text, re.M)
    assert used and len(used) == text.count("uses:")
    for action, version, comment in used:
        # GitHub's own actions, each at one commit: a tag can be moved to other code, a commit cannot.
        assert action.startswith("actions/") and re.fullmatch(r"[0-9a-f]{40}", version), action
        assert re.fullmatch(r" # v\d+\.\d+\.\d+", comment), action
    for job in ("fast", "slow"):
        checkout = workflow["jobs"][job]["steps"][0]
        assert checkout["uses"].startswith("actions/checkout@") and checkout["with"] == {"persist-credentials": False}


def test_azure_runs_the_same_jobs_as_github():
    _, jobs = azure()
    assert set(jobs) == {"fast", "slow"}
    for name in ("fast", "slow"):
        legs = jobs[name]["strategy"]["matrix"]
        # The same groups of stages, in the same order: a job that exists on one exists on the other.
        assert [leg["stages"] for leg in legs.values()] == github()["jobs"][name]["strategy"]["matrix"]["stages"]
        # A leg's name is an identifier, which a stage's name with a hyphen is not.
        assert all(re.fullmatch(r"[a-z_0-9]+", leg) and set(values) == {"stages"} for leg, values in legs.items())
        assert jobs[name]["timeoutInMinutes"] <= 60
        assert jobs[name]["steps"] == jobs["fast"]["steps"]
    assert named(leg["stages"] for leg in jobs["fast"]["strategy"]["matrix"].values()) == list(check.FAST)
    assert named(leg["stages"] for leg in jobs["slow"]["strategy"]["matrix"].values()) == list(check.SLOW)


def test_azure_holds_no_check_of_its_own():
    _, jobs = azure()
    steps = jobs["fast"]["steps"]
    # Check out, two interpreters, the stages, and the report of what they ran.
    assert [next(iter(step)) for step in steps] == ["checkout", "task", "task", "script", "task"]
    assert [step["task"] for step in steps if "task" in step] == ["UsePythonVersion@0", "NodeTool@0",
                                                                  "PublishTestResults@2"]
    assert steps[0] == {"checkout": "self", "fetchDepth": 1, "persistCredentials": False}
    assert steps[1]["inputs"] == {"versionSpec": PYTHON} and steps[2]["inputs"] == {"versionSpec": f"{NODE}.x"}
    stages, reports = steps[3], steps[4]
    assert stages["script"] == STAGES + "$(stages)"
    # The reports are written outside the checkout, and published whether the stages passed or not.
    assert stages["env"] == {"IHUB_CHECK_REPORTS": "$(Agent.TempDirectory)/reports"}
    assert reports["condition"] == "succeededOrFailed()"
    assert reports["inputs"] == {"testResultsFormat": "JUnit", "testResultsFiles": "*.xml",
                                 "searchFolder": "$(Agent.TempDirectory)/reports"}


def test_azure_runs_the_fast_group_on_a_change_and_the_slow_group_on_a_schedule():
    pipeline, jobs = azure()
    main = {"branches": {"include": ["main"]}}
    assert pipeline["trigger"] == main and pipeline["pr"] == main
    (schedule,) = pipeline["schedules"]
    minute, hour, day, month, weekday = schedule["cron"].split()
    assert (day, month) == ("*", "*") and weekday.isdigit() and minute.isdigit() and hour.isdigit()  # once a week
    # Only when main changed since the last scheduled run that passed.
    assert schedule["always"] is False and schedule["branches"] == main["branches"]
    assert jobs["fast"]["condition"] == "ne(variables['Build.Reason'], 'Schedule')"
    assert jobs["slow"]["condition"] == ("or(eq(variables['Build.Reason'], 'Schedule'), "
                                         "${{ eq(parameters.slow, true) }})")
    assert pipeline["parameters"] == [{"name": "slow", "displayName": "Run the scheduled checks now",
                                       "type": "boolean", "default": False}]
    assert pipeline["pool"] == {"vmImage": "ubuntu-24.04"}


def test_azure_names_nothing_private():
    text, (pipeline, _) = AZURE.read_text(), azure()
    # No variable group, service connection, secret variable, or address: those are set where the pipeline
    # is created, never in a file of a public repository.
    assert set(pipeline) == {"trigger", "pr", "schedules", "parameters", "pool", "jobs"}
    assert not re.search(r"https?://|group:|[Ss]erviceConnection|endpoint|password|token", text)
    assert set(re.findall(r"\$\(([^)]+)\)", text)) == {"stages", "Agent.TempDirectory"}


def test_a_stage_run_in_parts_must_have_all_of_them():
    assert named(["suite", "stores-sqlserver:1/2 stores-sqlserver:2/2"]) == ["suite", "stores-sqlserver"]
    for groups in (["stores-sqlserver:1/2"], ["app:1/2", "app:2/3"], ["app:1/2", "app:1/2"], ["lint:1/1"]):
        try:
            named(groups)
        except AssertionError:
            continue
        raise AssertionError(f"{groups} was accepted")
