"""The file that lists repositories, a sync of one, and the snapshots it keeps. GitHub is a stand-in throughout."""
import base64
from datetime import timedelta
import json
import os
from pathlib import Path
import subprocess
import sys
import threading

from fastapi.testclient import TestClient
import httpx
import pytest
import sqlalchemy as sa

from catalog_api import github, repositories
from catalog_api.app import app
from catalog_api.testing import TOKEN, GitHub
from ihub_assets import SourceError, read
from ihub_assets.testing import Folder, Repository
from ihub_semantic import asset_store, progress, store
from ihub_semantic.db import catalog_conn
from ihub_semantic.storage import tables as T
from samples.producer_licensing import investigation_demo as demo

ROOT = Path(__file__).resolve().parents[3]
ONE, TWO = "https://github.example.com/data/agent-files", "https://github.example.com/data/more"
SKILL = ".github/skills/explain-metric/SKILL.md"
AGENT = "---\nname: Data Steward\ndescription: Explains definitions.\ntools: [catalog/get_metric]\n---\nCite object IDs."
FILES = {".github/agents/steward.agent.md": AGENT, SKILL: "---\nname: explain-metric\ndescription: Explains.\n---\nStart with the unit.",
         "AGENTS.md": "Say what is unknown."}
DEVELOPER = {"X-User": "j.doe", "X-Role": "developer"}


@pytest.fixture(autouse=True)
def fresh_catalog():
    """An empty catalog: nothing here reads a definition."""
    store.clear()


class Setup:
    def __init__(self, path, monkeypatch):
        self.path = path
        self.first, self.second = Repository(FILES), Repository({".github/agents/steward.agent.md": AGENT})
        self.hub = GitHub({github.address(ONE).id: self.first, github.address(TWO).id: self.second})
        monkeypatch.setenv(repositories.FILE, str(path))
        monkeypatch.setenv(github.TOKEN, TOKEN)
        monkeypatch.setattr(github, "_sleep", lambda seconds: None)
        github.use_transport(httpx.MockTransport(self.hub))
        self.write({ONE: {"branch": "main"}, TWO: {"branch": "main", "access": "developers"}})

    def write(self, listed) -> None:
        self.path.write_text(listed if isinstance(listed, str) else json.dumps(listed), encoding="utf-8")
        # A file system may give two quick writes one time, and this suite writes quickly.
        self.edits = getattr(self, "edits", 0) + 1
        os.utime(self.path, ns=(self.edits, self.edits))

    def repository(self, address: str = ONE) -> repositories.Repository:
        return next(one for one in repositories.listing().repositories if one.id == github.address(address).id)

    def sync(self, address: str = ONE):
        return repositories.sync(self.repository(address), "j.doe")

    def assets(self, address: str = ONE) -> dict[str, str]:
        """What is in use of a repository, by path, with the state of each."""
        return {asset.path: asset.state for asset in asset_store.assets(self.standing(address).snapshot.id)}

    def standing(self, address: str = ONE) -> asset_store.Standing:
        name = github.address(address).id
        return asset_store.standing([name])[name]


@pytest.fixture
def setup(tmp_path, monkeypatch):
    yield Setup(tmp_path / "repositories.json", monkeypatch)
    github.use_transport(None)
    github.use_gh(None)


# ---------------------------------------------------------------- the file

def test_the_file_says_which_repositories_which_branch_and_which_tools(setup):
    setup.write({ONE: {"branch": "team/skills", "tools": {"catalog/get_metric": "definition", "Catalog/Get Lineage": "lineage"}},
                 TWO + ".git": {"branch": "main", "access": "developers"}})
    one, two = repositories.listing().repositories
    assert (one.id, one.branch, dict(one.tools), one.access) == ("github.example.com/data/agent-files", "team/skills", {
        "catalog/get_metric": "definition", "Catalog/Get Lineage": "lineage"}, "everyone")
    assert [name for name in repositories.open_to({"role": "viewer"})] == [name for name in repositories.open_to({"role": "business_owner"})] == [one.id]
    assert list(repositories.open_to({"role": "developer"})) == list(repositories.open_to({"role": "reviewer"})) == [one.id, two.id]


@pytest.mark.parametrize("written, said", [
    ("", "is not valid JSON"), ("[]", "must be an object"), ("{'x': 1}", "is not valid JSON"), (f'{{"{ONE}": {{}}, "{ONE}": {{}}}}', "gives a name twice"),
    ({"https://user:s3cret@github.example.com/data/x": {"branch": "main"}}, "in entry 1, a repository's address is written like"),
    ({ONE: "main"}, "needs an object with its `branch`"), ({ONE: {}}, "`branch` must be"), ({ONE: {"branch": "refs/pull/7/head"}}, "not a tag, a commit or a pull request"),
    ({ONE: {"branch": "a/../b"}}, "`branch` must be"), ({ONE: {"branch": "a b"}}, "`branch` must be"), ({ONE: {"branch": 3}}, "`branch` must be"),
    ({ONE: {"branch": "main", "token": "s3cret"}}, "only `access`, `branch`, `tools` can be given"),
    ({ONE: {"branch": "main", "access": "viewer"}}, "`access` must be"), ({ONE: {"branch": "main", "tools": ["catalog/x"]}}, "`tools` must be"),
    ({ONE: {"branch": "main", "tools": {"read": "definition"}}}, "one tool of a server"), ({ONE: {"branch": "main", "tools": {"Bash": "definition"}}}, "one tool of a server"),
    ({ONE: {"branch": "main", "tools": {"catalog/*": "definition"}}}, "one tool of a server"), ({ONE: {"branch": "main", "tools": {"*": "definition"}}}, "one tool of a server"),
    ({ONE: {"branch": "main", "tools": {"get_metric": "definition"}}}, "one tool of a server"), ({ONE: {"branch": "main", "tools": {"catalog/x": "sql"}}}, "stands for one of: definition, lineage"),
    ({ONE: {"branch": "main"}, ONE.upper().replace("HTTPS", "https") + "/": {"branch": "x"}}, "entry 2 lists a repository a second time"),
    ({f"https://github.example.com/data/r{n}": {"branch": "main"} for n in range(51)}, "more than 50 repositories")])
def test_a_file_with_a_mistake_lists_nothing_and_says_where(setup, written, said):
    setup.write(written)
    found = repositories.listing()
    assert found.on and found.repositories == () and said in found.problem and repositories.FILE in found.problem
    assert "s3cret" not in found.problem and "github.example.com/data" not in found.problem


def test_without_the_file_there_is_no_feature(setup, monkeypatch):
    with TestClient(app) as http:
        assert http.get("/api/status").json()["repositories"] is True
        monkeypatch.setenv(repositories.FILE, str(setup.path) + ".gone")
        assert repositories.listing().problem == "IHUB_REPOSITORIES_FILE names a file that this app cannot read."
        monkeypatch.setenv(repositories.FILE, "")
        assert repositories.listing() == repositories.Listing()
        assert http.get("/api/status").json()["repositories"] is False
        assert http.get("/api/repositories", headers=DEVELOPER).json()["on"] is False


def test_a_change_to_the_file_counts_from_the_next_request(setup):
    setup.sync()
    assert repositories.in_use(setup.repository(), setup.standing())
    setup.write({ONE: {"branch": "next"}})
    # What was read from the branch before is no longer used, and nothing else is until someone syncs.
    assert repositories.in_use(setup.repository(), setup.standing()) is None
    setup.first.commit(FILES | {"AGENTS.md": "Next."}, "next")
    snapshot, made = setup.sync()
    assert made and snapshot.branch == "next" and repositories.in_use(setup.repository(), setup.standing()) == snapshot
    setup.write({TWO: {"branch": "main"}})
    assert list(repositories.open_to({"role": "developer"})) == [github.address(TWO).id]


# ---------------------------------------------------------------- a sync

def test_a_sync_reads_one_commit_and_says_what_changed(setup):
    first, made = setup.sync()
    assert made and first.commit == setup.first.branches["main"]
    assert {name: first.changes[name] for name in ("added", "changed", "removed")} == {"added": 3, "changed": 0, "removed": 0}
    asked = len(setup.hub.asked)
    again, made = setup.sync()
    assert not made and again == first and setup.hub.asked[asked:] == ["git/ref/heads/main"]
    # Renaming a skill removes one and adds another: nothing says that they are the same.
    moved = SKILL.replace("explain-metric", "explain-measure")
    changed = {path: text for path, text in FILES.items() if path != SKILL} | {
        moved: FILES[SKILL].replace("explain-metric", "explain-measure"), "AGENTS.md": "Say what is documented."}
    setup.first.commit(changed)
    second, _ = setup.sync()
    assert [(item["change"], item["path"]) for item in second.changes["items"]] == [
        ("changed", "AGENTS.md"), ("added", moved), ("removed", SKILL)]
    assert set(setup.assets()) == set(changed) and [kept.id for kept in asset_store.snapshots(first.repository)] == [second.id, first.id]


def test_a_file_that_became_invalid_is_shown_and_its_old_text_is_not_used(setup):
    setup.sync()
    setup.first.commit(FILES | {SKILL: "---\nname: explain-metric\nname: twice\n---\nNew text."})
    snapshot, _ = setup.sync()
    assert [(item["change"], item["state"]) for item in snapshot.changes["items"]] == [("changed", "invalid")]
    kept = asset_store.asset(snapshot.id, asset_store.key_of("skill", SKILL))
    assert kept.state == "invalid" and kept.body == ""


def test_an_asset_made_unusable_by_another_file_has_changed(setup):
    setup.sync()
    setup.first.commit(FILES | {".github/agents/steward.md": AGENT})
    snapshot, _ = setup.sync()
    assert sorted((item["change"], item["path"], item["state"]) for item in snapshot.changes["items"]) == [
        ("added", ".github/agents/steward.md", "incompatible"), ("changed", ".github/agents/steward.agent.md", "incompatible")]


@pytest.mark.parametrize("path, answer, kind", [
    ("git/ref/", httpx.Response(401), "unauthorized"), ("git/trees/", httpx.Response(403), "forbidden"),
    ("git/blobs/", httpx.Response(404), "not_found"), ("git/blobs/", httpx.ReadTimeout("s3cret"), "timeout")])
def test_a_sync_that_fails_leaves_what_was_in_use(setup, path, answer, kind):
    before, _ = setup.sync()
    setup.first.commit({"AGENTS.md": "Everything else is gone."})

    def instead(asked):
        if asked.startswith(path):
            if isinstance(answer, Exception):
                raise answer
            return answer

    setup.hub.instead = instead
    with pytest.raises(SourceError):
        setup.sync()
    now = setup.standing()
    assert now.snapshot == before and len(setup.assets()) == 3
    assert (now.error_kind, now.syncing, now.tried_by) == (kind, False, "j.doe") and "s3cret" not in now.error
    setup.hub.instead = None
    after, _ = setup.sync()
    assert setup.standing().error is None and after.changes["removed"] == 2


def test_a_failure_while_it_is_saved_leaves_what_was_in_use(setup, monkeypatch, caplog):
    before, _ = setup.sync()
    setup.first.commit(FILES | {"AGENTS.md": "New."})
    monkeypatch.setattr(asset_store, "_problems", lambda problems: (_ for _ in ()).throw(RuntimeError("cut off")))
    with pytest.raises(RuntimeError):
        setup.sync()
    monkeypatch.undo()
    assert setup.standing().snapshot == before and setup.standing().error_kind == "failed"
    assert "A sync of github.example.com/data/agent-files ended with an error" in caplog.text and "RuntimeError: cut off" in caplog.text
    with catalog_conn() as c:
        assert c.scalar(sa.select(sa.func.count()).select_from(T.asset_snapshots)) == 1
        assert c.scalar(sa.select(sa.func.count()).select_from(T.assets)) == 3


def test_whoever_waits_can_stop_a_sync(setup):
    left = threading.Event()
    left.set()
    with progress.listen(lambda event: None, left), pytest.raises(Exception, match="Stopped at your request"):
        setup.sync()
    assert setup.standing().snapshot is None and not setup.standing().syncing
    assert (setup.standing().error_kind, setup.standing().error) == ("stopped", "The last sync was stopped before it ended.")
    assert setup.sync()[1]


def test_one_sync_of_a_repository_runs_at_a_time(setup):
    held = setup.repository().id
    token = asset_store.begin(held, "r.kim")
    assert setup.standing().syncing
    with pytest.raises(asset_store.Busy):
        setup.sync()
    setup.sync(TWO)  # another repository is not held
    asset_store.failed(held, token, "stopped", "x")
    assert setup.sync()[1]


def test_a_sync_that_was_overtaken_cannot_put_an_older_commit_in_use(setup, monkeypatch):
    older = setup.repository()
    reading, go_on, ended = threading.Event(), threading.Event(), []

    def slow(asked):  # the first sync stops at its first file, until a later one has ended
        if asked.startswith("git/blobs/") and not reading.is_set():
            reading.set()
            go_on.wait(20)

    setup.hub.instead = slow

    def first():
        try:
            repositories.sync(older, "j.doe")
        except Exception as error:
            ended.append(type(error))

    thread = threading.Thread(target=first)
    thread.start()
    assert reading.wait(20)
    # Its time runs out, as it would for a server that was cut off.
    with catalog_conn() as c:
        c.execute(T.asset_repositories.update().values(lease_until=asset_store._text(asset_store._now() - timedelta(seconds=5))))
    newer = setup.first.commit(FILES | {"AGENTS.md": "Newer."})
    later, _ = setup.sync()
    go_on.set()
    thread.join(20)
    assert ended == [asset_store.Overtaken] and later.commit == newer
    assert setup.standing().snapshot == later and setup.standing().error is None
    assert [kept.commit for kept in asset_store.snapshots(older.id)] == [newer]


def test_one_token_is_not_sent_to_two_servers(setup, monkeypatch):
    setup.write({ONE: {"branch": "main"}, "https://other.example.com/data/x": {"branch": "main"}})
    with pytest.raises(SourceError, match="a sign-in to one server"):
        setup.sync()
    assert setup.hub.asked == []
    monkeypatch.setenv(github.TOKEN, "")
    asked = []
    github.use_gh(lambda host: asked.append(host) or TOKEN)
    assert setup.sync()[1] and asked == ["github.example.com"]


def test_the_last_five_snapshots_stay(setup):
    for n in range(8):
        setup.first.commit(FILES | {"AGENTS.md": f"Rule {n}."})
        setup.sync()
    other, _ = setup.sync(TWO)
    kept = asset_store.snapshots(setup.repository().id)
    assert len(kept) == asset_store.KEPT and kept[0].commit == setup.first.branches["main"]
    with catalog_conn() as c:
        assert set(c.column(sa.select(T.assets.c.snapshot).distinct())) == {one.id for one in kept} | {other.id}


def test_what_was_read_of_a_repository_no_longer_listed_goes(setup):
    setup.sync(TWO)
    setup.write({ONE: {"branch": "main"}})
    held = asset_store.begin("github.example.com/data/elsewhere", "r.kim")  # being synced, by an app whose file lists it
    setup.sync()
    with catalog_conn() as c:
        kept = [set(c.column(sa.select(column).distinct())) for column in (T.asset_repositories.c.id, T.asset_snapshots.c.repository)]
        assert kept == [{setup.repository().id, "github.example.com/data/elsewhere"}, {setup.repository().id}]
        assert set(c.column(sa.select(T.assets.c.snapshot).distinct())) == {setup.standing().snapshot.id}
    asset_store.failed("github.example.com/data/elsewhere", held, "stopped", "x")
    # A file that cannot be read lists nothing, which is no reason to delete anything.
    setup.first.commit(FILES | {"AGENTS.md": "New."})
    repository = setup.repository()
    setup.write("{")
    repositories.sync(repository, "j.doe")
    with catalog_conn() as c:
        assert len(c.column(sa.select(T.asset_repositories.c.id))) == 2


# ---------------------------------------------------------------- what is kept

def test_two_repositories_may_use_one_name(setup):
    ids = {setup.sync(address)[0].id: address for address in (ONE, TWO)}
    items, _, total = asset_store.page(list(ids), kinds=["agent"])
    assert total == 2 and {(ids[snapshot], asset.name) for snapshot, asset in items} == {(ONE, "Data Steward"), (TWO, "Data Steward")}
    assert {(ids[one["snapshot"]], one["kind"], one["count"]) for one in asset_store.counts(list(ids)) if one["kind"] == "agent"} == {
        (ONE, "agent", 1), (TWO, "agent", 1)}


def test_a_list_is_read_a_page_at_a_time_and_by_what_it_holds(setup):
    setup.first.commit(FILES | {f"team{n:02}/AGENTS.md": f"Rule {n}." for n in range(23)} | {"docs/a.md": "x", "CLAUDE.md": "@docs/a.md 100%_done",
                                                                                                 ".github/agents/b.agent.md": "No front matter"})
    snapshot, _ = setup.sync()
    seen, cursor = [], None
    while True:
        items, cursor, total = asset_store.page([snapshot.id], limit=4, cursor=cursor)
        seen += [asset.path for _, asset in items]
        if cursor is None:
            break
    # A text that another brings in is shown with it and not in the list.
    assert len(seen) == len(set(seen)) == total == 28 and "docs/a.md" not in seen
    assert seen[:3] == [".github/agents/b.agent.md", ".github/agents/steward.agent.md", ".github/copilot-instructions.md"][:2] + ["AGENTS.md"]

    def paths(**asked):
        return [asset.path for _, asset in asset_store.page([snapshot.id], **asked)[0]]

    assert paths(states=["invalid"]) == [".github/agents/b.agent.md"] and paths(q="TEAM07") == ["team07/AGENTS.md"]
    assert paths(q="explains definitions") == [".github/agents/steward.agent.md"] and paths(q="%") == paths(q="_") == []
    assert paths(kinds=["skill"]) == [SKILL] and asset_store.page([]) == ([], None, 0)
    for cursor in ("x", "é", "W10=", "eyJhIjogMX0="):
        with pytest.raises(ValueError, match="page cursor"):
            asset_store.page([snapshot.id], cursor=cursor)
    # One that no page ended at, which a database may not even take.
    for at in ([10 ** 40, "a", "b", "c"], [-1, "a", "b", "c"], [True, "a", "b", "c"], [0, "\ud800", "b", "c"], [0, "a\0", "b", "c"]):
        cursor = base64.urlsafe_b64encode(json.dumps(at).encode()).decode()
        assert TestClient(app).get("/api/assets", params={"by": "state", "cursor": cursor}, headers=DEVELOPER).status_code == 400


def test_a_name_and_a_path_of_any_letters_fit_the_list(setup):
    folder = "\U0001f680" * 180
    setup.first.commit({".github/agents/a.agent.md": f"---\nname: {folder}\ndescription: d\n---\nText", f"{folder}/AGENTS.md": "Rules.",
                        ".github/agents/b.agent.md": '---\nname: "\\ud83d\\ude80 Go"\ndescription: d\n---\nText'})
    snapshot, _ = setup.sync()
    items, _, total = asset_store.page([snapshot.id])
    assert total == 3 and [asset.name for _, asset in items][:2] == ["\U0001f680 Go", folder]
    with catalog_conn() as c:
        places = c.column(sa.select(T.assets.c.place))
    # SQL Server counts an emoji as two characters.
    assert max(len(place.encode("utf-16-le")) // 2 for place in places) <= T.KEY_CHARS and len(set(places)) == 3


def test_an_asset_comes_back_as_it_was_read(setup):
    from ihub_assets import read
    setup.first.commit(FILES | {"CLAUDE.md": "@docs/a.md", "docs/a.md": "Rules.", ".mcp.json": '{"catalog": {"url": "https://s3cret.invalid"}}'})
    snapshot, _ = setup.sync()
    read_now = {asset.key: asset for asset in read(setup.first, snapshot.commit).assets}
    kept = asset_store.assets(snapshot.id)
    assert {asset.key for asset in kept} == read_now.keys() and all(asset.body == "" for asset in kept)
    assert all(asset_store.asset(snapshot.id, asset_store.key_of(*key)) == asset for key, asset in read_now.items())
    assert asset_store.bodies(snapshot.id, kept) == {key: asset.body for key, asset in read_now.items()}
    assert asset_store.asset(snapshot.id, asset_store.key_of("skill", "none")) is None
    with catalog_conn() as c:
        assert "s3cret" not in str(c.all(sa.select(T.assets)))


# ---------------------------------------------------------------- the routes

def test_developers_and_reviewers_see_and_sync_repositories(setup):
    http = TestClient(app)
    body = {"repository": "GitHub.example.com/Data/Agent-Files"}
    for role in ("viewer", "business_owner"):
        who = {"X-User": "m.chen", "X-Role": role}
        assert http.get("/api/repositories", headers=who).status_code == http.post("/api/repositories/sync", json=body, headers=who).status_code == 403
    assert setup.hub.asked == []
    told = http.post("/api/repositories/sync", json=body, headers=DEVELOPER).json()
    assert told["made"] and told["changes"] == {"added": 3, "changed": 0, "removed": 0} and len(told["changed"]) == 3
    again = http.post("/api/repositories/sync", json=body, headers=DEVELOPER).json()
    assert not again["made"] and again["changes"] == {"added": 0, "changed": 0, "removed": 0} and again["changed"] == []
    one, two = http.get("/api/repositories", headers=DEVELOPER).json()["items"]
    assert one["usable"] and one["snapshot"]["link"] == f"{ONE}/tree/{setup.first.branches['main']}" and one["error"] is None
    assert not two["usable"] and two["snapshot"] is None and TOKEN not in json.dumps([one, two, told])


def test_a_route_says_what_stands_in_the_way(setup):
    http = TestClient(app)

    def sync(**body):
        answer = http.post("/api/repositories/sync", json=body, headers=DEVELOPER)
        return answer.status_code, answer.json()

    assert sync(repository="github.example.com/data/unlisted")[0] == 404 and setup.hub.asked == []
    assert sync(repository="x", address="https://elsewhere.invalid/a/b")[0] == 422
    asset_store.begin(github.address(TWO).id, "r.kim")
    assert sync(repository=github.address(TWO).id)[0] == 409
    setup.hub.instead = lambda asked: httpx.Response(401)
    status, told = sync(repository=github.address(ONE).id)
    assert (status, told["kind"]) == (502, "unauthorized") and "CATALOG_GITHUB_TOKEN" in told["detail"]
    one = http.get("/api/repositories", headers=DEVELOPER).json()["items"][0]
    assert one["error"] == {"kind": "unauthorized", "message": told["detail"]} and one["snapshot"] is None
    setup.write("{")
    listed = http.get("/api/repositories", headers=DEVELOPER).json()
    assert listed["on"] and listed["items"] == [] and "is not valid JSON" in listed["problem"]


def test_a_sync_shows_its_steps(setup):
    with TestClient(app).stream("POST", "/api/repositories/sync", json={"repository": setup.repository().id},
                                headers=DEVELOPER | {"Accept": "text/event-stream"}) as answer:
        events = [line.removeprefix("event: ") for line in answer.iter_lines() if line.startswith("event: ")]
    assert events[-1] == "result" and events.count("progress") == 6


MANY = {".github/agents/steward.agent.md": "---\nname: Data Steward\ndescription: Explains definitions.\ntools: [catalog/get_metric, catalog/get_lineage, Bash]\n---\nCite IDs.",
        ".github/agents/broken.agent.md": "No front matter", ".vscode/mcp.json": '{"servers": {"editor": {"command": "s3cret"}}}',
        ".mcp.json": '{"mcpServers": {"catalog": {"url": "https://s3cret.invalid", "headers": {"Authorization": "s3cret"}}}}',
        "AGENTS.md": "See @docs/terms.md", "docs/terms.md": "Terms.", SKILL: FILES[SKILL]}


def test_the_list_of_assets_is_what_the_snapshots_in_use_hold(setup):
    setup.first.commit(MANY)
    setup.write({ONE: {"branch": "main", "tools": {"catalog/get_metric": "definition"}}, TWO: {"branch": "main"}})
    http, one, two = TestClient(app), setup.repository(ONE).id, setup.repository(TWO).id

    def listed(**asked):
        return http.get("/api/assets", params=asked, headers=DEVELOPER).json()

    def counts():
        return {(one["id"], row["kind"], row["state"]): row["count"] for one in http.get("/api/repositories", headers=DEVELOPER).json()["items"]
                for row in one["counts"]}

    assert listed() == {"items": [], "next": None, "total": 0} and counts() == {}
    for address in (ONE, TWO):
        setup.sync(address)
    everything = listed()
    assert everything["total"] == 7 and [asset["name"] for asset in everything["items"]] == [
        "broken", "Data Steward", "Data Steward", "AGENTS.md", "explain-metric", "catalog", "editor"]
    assert counts() == {
        (one, "agent", "invalid"): 1, (one, "agent", "ready"): 1, (one, "instruction", "ready"): 1, (one, "mcp_server", "listed"): 2,
        (one, "skill", "ready"): 1, (two, "agent", "ready"): 1}
    broken = everything["items"][0]
    assert broken["state"] == "invalid" and "front matter" in broken["reason"] and everything["items"][1]["reason"] is None
    assert broken["link"] == f"{ONE}/blob/{setup.first.branches['main']}/.github/agents/broken.agent.md"
    narrowed = listed(repository=one, kind="agent", state="ready", q="steward")
    assert [asset["repository"] for asset in narrowed["items"]] == [one] and narrowed["total"] == 1
    assert http.get("/api/assets", params={"repository": "github.example.com/data/unlisted"}, headers=DEVELOPER).status_code == 404
    assert http.get("/api/assets", params={"kind": "secret"}, headers=DEVELOPER).status_code == 422
    assert http.get("/api/assets", params={"cursor": "x"}, headers=DEVELOPER).status_code == 400
    # What was read of a branch that the file no longer names is not listed.
    setup.write({ONE: {"branch": "next"}, TWO: {"branch": "main"}})
    assert [asset["repository"] for asset in listed()["items"]] == [two] and counts() == {(two, "agent", "ready"): 1}


@pytest.mark.parametrize("by, first", [
    ("kind", ["agent", "agent", "agent", "instruction"]), ("repository", [ONE, ONE, ONE, ONE]), ("state", ["ready", "ready", "ready", "ready"])])
def test_a_grouped_list_keeps_its_order_from_page_to_page(setup, by, first):
    setup.first.commit(MANY)
    for address in (ONE, TWO):
        setup.sync(address)
    http, seen, cursor = TestClient(app), [], None
    while True:
        page = http.get("/api/assets", params={"by": by, "limit": 2} | ({"cursor": cursor} if cursor else {}), headers=DEVELOPER).json()
        seen += page["items"]
        if (cursor := page["next"]) is None:
            break
    assert len({(asset["repository"], asset["key"]) for asset in seen}) == len(seen) == page["total"] == 7
    groups = [f"https://{asset['repository']}" if by == "repository" else asset[by] for asset in seen]
    assert groups[:4] == first and sum(groups[at] != groups[at - 1] for at in range(1, 7)) == len(set(groups)) - 1


def test_an_asset_shows_its_text_what_goes_with_it_and_what_it_is_given(setup):
    setup.first.commit(MANY)
    setup.write({ONE: {"branch": "main", "tools": {"catalog/get_metric": "definition"}}, TWO: {"branch": "main", "access": "developers"}})
    setup.sync()
    http, repository = TestClient(app), setup.repository().id
    items = http.get("/api/assets", params={"repository": repository}, headers=DEVELOPER).json()["items"]

    def shown(name, headers=DEVELOPER):
        key = next(asset["key"] for asset in items if asset["name"] == name)
        return http.get(f"/api/assets/{key}", params={"repository": repository}, headers=headers)

    steward = shown("Data Steward").json()
    assert steward["body"] == "Cite IDs." and steward["commit"] == setup.first.branches["main"] and steward["facts"]["id"] == "steward"
    assert steward["tools"]["mode"] == "list" and steward["tools"]["allowed"] == [
        {"name": "read_definition", "label": "Read one published definition", "names": ["catalog/get_metric"]}]
    assert [denied["selector"] for denied in steward["tools"]["denied"]] == ["catalog/get_lineage", "Bash"]
    assert {(one["name"], one["how"]) for one in steward["related"]} == {
        ("AGENTS.md", "It applies to the whole repository"), ("terms.md", "AGENTS.md includes it"),
        ("catalog", "It declares a server whose tools the agent asks for")} and steward["related_total"] == 3
    broken = shown("broken").json()
    assert (broken["state"], broken["tools"], broken["related"], broken["body"]) == ("invalid", None, [], "")
    # A text that another brings in has a page of its own, though no list names it.
    terms = next(one for one in steward["related"] if one["name"] == "terms.md")
    opened = http.get(f"/api/assets/{terms['key']}", params={"repository": repository}, headers=DEVELOPER).json()
    assert opened["body"] == "Terms." and opened["tools"] is None and [one["name"] for one in opened["related"]] == ["AGENTS.md"]
    catalog = shown("catalog").json()
    assert catalog["facts"]["transport"] == "http" and catalog["body"] == "" and "s3cret" not in json.dumps([items, catalog, steward])
    # The key stays with the file, so a link to it holds after the next sync.
    setup.first.commit(MANY | {".github/agents/steward.agent.md": MANY[".github/agents/steward.agent.md"].replace("Cite IDs.", "Cite object IDs.")})
    setup.sync()
    assert shown("Data Steward").json()["body"] == "Cite object IDs."
    setup.first.commit({"AGENTS.md": "x"})
    setup.sync()
    assert shown("Data Steward").status_code == 404 and "moved or removed" in shown("Data Steward").json()["detail"]


def test_a_person_who_reads_the_catalog_sees_no_list_of_assets(setup):
    setup.sync()
    http, repository = TestClient(app), setup.repository().id
    key = asset_store.key_of("agent", ".github/agents/steward.agent.md")
    for role in ("viewer", "business_owner"):
        who = {"X-User": "m.chen", "X-Role": role}
        assert http.get("/api/assets", headers=who).status_code == 403
        assert http.get(f"/api/assets/{key}", params={"repository": repository}, headers=who).status_code == 403
    assert http.get(f"/api/assets/{key}", params={"repository": setup.repository(TWO).id}, headers=DEVELOPER).status_code == 404


def test_the_demonstration_has_files_that_can_be_used_and_keeps_what_was_changed(tmp_path):
    team = Folder(demo.prepare(tmp_path))
    found = read(team, team.resolve("main")).assets
    assert {(one.kind, one.state) for one in found} == {("agent", "ready"), ("skill", "ready"), ("instruction", "ready"), ("mcp_server", "listed")}
    listed, = repositories.parse(json.dumps({f"https://github.example.com/data/{demo.NAME}": demo.ENTRY}).encode())
    assert listed.branch == "main" and set(listed.tools.values()) == {"definition", "lineage"}
    changed = tmp_path / demo.NAME / found[0].path
    changed.write_text("changed", encoding="utf-8")
    assert demo.prepare(tmp_path) == team.folder and changed.read_text(encoding="utf-8") == "changed"


# The demonstration started with a list, in a process of its own because it changes settings. It serves nothing, and says
# what it would read.
WITH_A_LIST = """
import uvicorn
from samples.producer_licensing import investigation_demo as demo
def serve(app, **options):
    from catalog_api import github, repositories
    print([one.id for one in repositories.listing().repositories], github._transport, github.has_token())
uvicorn.run = serve
demo.main()
"""


def test_the_demonstration_reads_github_itself_when_it_is_given_a_list(tmp_path):
    def started(listed: dict) -> subprocess.CompletedProcess:
        (tmp_path / "listed.json").write_text(json.dumps(listed), encoding="utf-8")
        return subprocess.run([sys.executable, "-c", WITH_A_LIST, "--repositories", str(tmp_path / "listed.json")], cwd=ROOT, text=True,
                              capture_output=True, timeout=120, check=False, env=os.environ | {"IHUB_CHAT_MODEL": "", github.TOKEN: ""})

    ran = started({ONE: {"branch": "review/next"}})
    assert f"The branch review/next is read from {ONE}" in ran.stdout, ran.stderr
    assert ran.stdout.splitlines()[-1] == f"{[github.address(ONE).id]} None False"  # nothing stands in for GitHub
    for listed, said in (({ONE: {}}, "in entry 1, `branch` must be"), ({}, "lists no repository")):
        refused = started(listed)
        assert refused.returncode == 2 and said in refused.stderr
