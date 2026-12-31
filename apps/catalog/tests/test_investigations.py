"""An investigation from a file in Git to a cited answer, on a stand-in for GitHub and a scripted chat model
(docs/investigations.md). No test here reaches GitHub, an MCP server or a real model."""
import base64
import hashlib
import json

from fastapi.testclient import TestClient
import httpx
import pytest

from catalog_api import checking
from catalog_api.app import app
from ihub_core import ChatResponse, Message, ToolCall
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, store

ADDRESS, REPOSITORY = "https://github.example.com/data/agent-files", "github.example.com/data/agent-files"
AGENT, SKILL = ".github/agents/data/steward.agent.md", ".github/skills/explain-metric/SKILL.md"
GENERAL, SQL = ".github/copilot-instructions.md", ".github/instructions/sql.instructions.md"
FILES = {
    AGENT: """---
name: Data Steward
description: Explain published metric definitions using evidence.
tools: ["catalog/get_metric", "catalog/get_lineage"]
---
Explain the metric at its published grain and cite object IDs.
""",
    GENERAL: "State which business rules are documented and which are unknown.\n",
    SQL: """---
applyTo: "**/*.sql"
---
Discuss join cardinality when a SQL file is in scope.
""",
    SKILL: """---
name: explain-metric
description: Explain the grain, filters and source lineage of a metric.
---
Start with the unit being counted. Identify the deduplication rule.
""",
    ".mcp.json": '{"mcpServers":{"catalog":{"type":"http","url":"https://catalog.invalid/mcp"}}}',
}
METRIC, DATASET = "metric:active_licenses", "dataset:licenses"
QUESTION = ("What counts as an active license, how is double counting prevented, and which datasets and source "
            "objects support the answer?")
DEVELOPER, ANALYST = {"X-User": "j.doe", "X-Role": "developer"}, {"X-User": "m.chen", "X-Role": "viewer"}


class GitHub:
    """One repository as GitHub's REST API serves it: the commit a branch is at, a commit's tree, a blob."""

    def __init__(self, files: dict[str, str]):
        self.commits, self.blobs, self.asked = {}, {}, []
        self.push(files)

    def push(self, files: dict[str, str]) -> str:
        tree = []
        for path, text in sorted(files.items()):
            data = text.encode()
            sha = hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()
            self.blobs[sha] = data
            tree.append({"path": path, "mode": "100644", "type": "blob", "sha": sha, "size": len(data)})
        self.head = hashlib.sha1(json.dumps(tree).encode()).hexdigest()
        self.commits[self.head] = tree
        return self.head

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.method == "GET" and request.url.host == "github.example.com"
        assert request.headers["Authorization"] == "Bearer github-token-fixture"
        path = request.url.path.removeprefix("/api/v3/repos/data/agent-files/")
        self.asked.append(path)
        kind, _, name = path.rpartition("/")
        if path == "commits/heads/main":
            return httpx.Response(200, text=self.head)
        if kind == "git/trees" and name in self.commits:
            return httpx.Response(200, json={"sha": name, "tree": self.commits[name], "truncated": False})
        if kind == "git/blobs" and name in self.blobs:
            return httpx.Response(200, json={"encoding": "base64", "size": len(self.blobs[name]),
                                             "content": base64.b64encode(self.blobs[name]).decode()})
        return httpx.Response(404, json={"message": "Not Found"})


def said(request) -> str:
    return "\n".join(message.text for message in request.messages)


@pytest.mark.xfail(strict=True, reason="Built by the commits that follow (docs/investigations.md)")
def test_a_skill_changed_in_git_changes_the_next_run_and_not_the_last(monkeypatch, tmp_path):
    from catalog_api import github

    listed = tmp_path / "repositories.json"
    listed.write_text(json.dumps({ADDRESS: {"branch": "main", "tools": {"catalog/get_metric": "definition"}}}))
    monkeypatch.setenv("IHUB_REPOSITORIES_FILE", str(listed))
    monkeypatch.setenv("CATALOG_GITHUB_TOKEN", "github-token-fixture")
    hub = GitHub(FILES)
    first = hub.head
    github.use_transport(httpx.MockTransport(hub))
    # What the data holds is known from the checks someone ran, not from the run itself.
    checking.run(store.published_model(), ref=DATASET)

    def answer(request):
        if not any(message.role == "tool" for message in request.messages):
            return ChatResponse(Message("assistant", tool_calls=(
                ToolCall("read-1", "read_definition", json.dumps({"id": "dataset:producers"})),)))
        return ChatResponse(Message.from_text("assistant", json.dumps({"statements": [
            {"text": "A license counts when its status code is A.", "cites": [METRIC]},
            {"text": "One row is one license, so a license is counted once.", "cites": [DATASET]},
            {"text": "Each license belongs to one producer.", "cites": ["dataset:producers"]},
            {"text": "Suspended licenses are excluded by policy 7.", "cites": ["policy:7"]}], "open_points": []})))

    model = FakeChatModel(answer)
    with ai.use(ai.Services(chat=model)), TestClient(app) as http:
        # A developer syncs what the file names. A person who only reads the catalog cannot.
        assert http.post("/api/repositories/sync", json={"repository": REPOSITORY}, headers=ANALYST).status_code == 403
        synced = http.post("/api/repositories/sync", json={"repository": REPOSITORY}, headers=DEVELOPER).json()
        assert synced["commit"] == first and synced["changes"]["added"] == 5
        listed = http.get("/api/assets", params={"repository": REPOSITORY}, headers=DEVELOPER).json()
        assert {(asset["kind"], asset["name"]) for asset in listed["items"]} == {
            ("agent", "Data Steward"), ("skill", "explain-metric"), ("instruction", "copilot-instructions.md"),
            ("instruction", "sql.instructions.md"), ("mcp_server", "catalog")}

        # The analyst starts from the metric, and sees what a run would use before anything runs.
        offered = http.get("/api/investigations/choices", params={"ref": METRIC}, headers=ANALYST).json()
        agent, = offered["agents"]
        skill, = offered["skills"]
        assert (agent["id"], agent["name"], skill["name"]) == ("data--steward", "Data Steward", "explain-metric")
        asked = {"ref": METRIC, "repository": REPOSITORY, "agent": agent["path"], "skills": [skill["path"]],
                 "question": QUESTION}
        plan = http.post("/api/investigations/preview", json=asked, headers=ANALYST).json()
        assert not plan["blocking"] and plan["repository"]["commit"] == first
        assert [file["path"] for file in plan["files"]] == [AGENT, GENERAL, SKILL]
        assert [left["path"] for left in plan["excluded"]] == [SQL]
        assert [tool["name"] for tool in plan["tools"]["allowed"]] == ["read_definition"]
        assert [denied["selector"] for denied in plan["tools"]["denied"]] == ["catalog/get_lineage"]
        assert {METRIC, DATASET} <= {item["id"] for item in plan["evidence"]}
        gap = next(gap for gap in plan["gaps"] if gap["about"] == f"{DATASET}/fields/status")
        assert "S" in gap["text"].split() and model.requests == []

        # With a SQL file in scope its instruction applies too.
        wider = http.post("/api/investigations/preview", json=asked | {"targets": ["reports/licenses.sql"]},
                          headers=ANALYST).json()
        assert [file["path"] for file in wider["files"]] == [AGENT, GENERAL, SQL, SKILL]

        # The run sends what was previewed, once each, and checks what comes back.
        earlier = http.post("/api/investigations", headers=ANALYST,
                            json=asked | {"fingerprint": plan["fingerprint"], "key": "one"}).json()
        opening = said(model.requests[0])
        for text in ("Explain the metric at its published grain", "State which business rules are documented",
                     "Identify the deduplication rule", QUESTION):
            assert opening.count(text) == 1
        assert "Discuss join cardinality" not in opening and "catalog.invalid" not in opening
        assert [tool.name for tool in model.requests[0].tools] == ["read_definition"]
        assert [(s["cites"], s["verified"]) for s in earlier["statements"]] == [
            ([METRIC], True), ([DATASET], True), (["dataset:producers"], True), (["policy:7"], False)]
        assert any(point["about"] == f"{DATASET}/fields/status" for point in earlier["open_points"])

        # Someone changes the skill in Git, and only the skill. After a sync the old preview no longer holds.
        second = hub.push(FILES | {SKILL: FILES[SKILL] + "End with a reconciliation note.\n"})
        synced = http.post("/api/repositories/sync", json={"repository": REPOSITORY}, headers=DEVELOPER).json()
        assert synced["commit"] == second and synced["changes"] == {"added": 0, "changed": 1, "removed": 0}
        sent = len(model.requests)
        stale = http.post("/api/investigations", headers=ANALYST,
                          json=asked | {"fingerprint": plan["fingerprint"], "key": "two"})
        assert stale.status_code == 409 and len(model.requests) == sent
        plan = http.post("/api/investigations/preview", json=asked, headers=ANALYST).json()
        later = http.post("/api/investigations", headers=ANALYST,
                          json=asked | {"fingerprint": plan["fingerprint"], "key": "three"}).json()
        assert said(model.requests[sent]).count("End with a reconciliation note.") == 1
        assert "reconciliation" not in opening

        # Each run names the commit its files came from, and links to them there.
        def source(run_id: str) -> tuple[str, str]:
            run = http.get(f"/api/investigations/{run_id}", headers=ANALYST).json()
            used = next(file for file in run["files"] if file["path"] == SKILL)
            return used["commit"], used["link"]

        assert source(earlier["id"]) == (first, f"{ADDRESS}/blob/{first}/{SKILL}")
        assert source(later["id"]) == (second, f"{ADDRESS}/blob/{second}/{SKILL}")
        assert "catalog.invalid" not in json.dumps([listed, plan, later])
