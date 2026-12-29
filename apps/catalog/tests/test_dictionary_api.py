"""Start a catalog from a file over HTTP: check, import, what is unreviewed, and a model's work on it."""
import io
import json
import time

from fastapi.testclient import TestClient
import pytest

from catalog_api import dictionary as dictionary_api, dictionary_files
from catalog_api.app import app
from ihub_core import ChatResponse, Message, Usage
from ihub_core.testing import FakeChatModel
from ihub_semantic import ai, config, dictionary, imports, store
from ihub_semantic.db import changed
from ihub_semantic.storage import fulltext

DEVELOPER = {"X-User": "j.doe", "X-Role": "developer"}
OWNER = {"X-User": "a.patel", "X-Role": "business_owner"}
VIEWER = {"X-User": "m.chen", "X-Role": "viewer"}
STREAM = {"Accept": "text/event-stream"}
DOMAIN = "producer_licensing"


@pytest.fixture
def http():
    """An empty catalog, as a project has it before its first import."""
    store.clear()
    fulltext.clear()
    changed(reset=True)
    return TestClient(app)


def upload(http, path, kind="xlsx", content=None, headers=DEVELOPER, name=None, **options):
    name, _, made = (name, None, content) if content is not None else dictionary_files.template(kind)
    return http.post(f"/api/dictionary/{path}", files={"file": (name, io.BytesIO(made))},
                     data={"options": json.dumps(options)}, headers=headers)


def writer():
    """A model that writes every text it is asked for."""
    def reply(request):
        asked = json.loads(request.messages[-1].text)

        def texts(entry):
            name = entry["name"].replace("_", " ").title()
            made = {"label": f"{name} (AI)", "description": f"What {name} holds, as a model read it.",
                    "row_meaning": f"One {name} record", "synonyms": [f"{name} alias".lower()]}
            return {attribute: made[attribute] for attribute in entry["write"]}
        out = {"dataset": texts(asked["dataset"]), "fields": {entry["name"]: texts(entry) for entry in asked["fields"]}}
        return ChatResponse(Message.from_text("assistant", json.dumps(out)), Usage(900, 120))
    return FakeChatModel(reply)


def ended(http, import_id):
    """Wait for a model's work on an import to end, as the page does by reading the record."""
    for _ in range(600):
        record = http.get(f"/api/dictionary/imports/{import_id}", headers=DEVELOPER).json()
        if record["fill_state"] in imports.ENDED:
            return record
        time.sleep(0.05)
    raise AssertionError(f"the fill-in is still {record['fill_state']}")


def frames(res):
    assert res.status_code == 200 and res.headers["content-type"].startswith("text/event-stream")
    out = []
    for block in res.text.split("\n\n"):
        lines = [line for line in block.split("\n") if line and not line.startswith(":")]
        if lines:
            event = next(line[7:] for line in lines if line.startswith("event: "))
            out.append((event, json.loads("".join(line[6:] for line in lines if line.startswith("data: ")))))
    return out


def test_the_page_says_what_a_file_may_be_and_who_may_publish_at_once(http):
    page = http.get("/api/dictionary", headers=DEVELOPER).json()
    assert page["formats"] == ["csv", "json", "xlsx"] and page["limit"] == config.DICTIONARY_MAX_DATASETS
    assert page["max_bytes"] == dictionary_files.MAX_BYTES and page["max_rows"] == config.DICTIONARY_MAX_ROWS
    assert [column["name"] for column in page["columns"]] == list(dictionary.COLUMNS)
    assert all(column["label"] for column in page["columns"])
    assert page["publish_now"] == {"allowed": True, "reason": None}
    assert page["fill"]["available"] is False and page["fill"]["budget"]["max_model_calls"] == 1000
    assert page["catalog"] == {"domains": 0, "datasets": 0} and page["imports"] == []
    assert page["source"]["vendor"] == "sqlite" and "state" in page["source"]["discovery"]
    owner = http.get("/api/dictionary", headers=OWNER).json()["publish_now"]
    assert owner["allowed"] is False and "developers and reviewers" in owner["reason"]
    assert http.get("/api/dictionary", headers=VIEWER).status_code == 403
    for kind, media in dictionary_files.FORMATS.items():
        got = http.get("/api/dictionary/template", params={"format": kind}, headers=DEVELOPER)
        assert got.status_code == 200 and got.headers["content-type"] == media
        assert got.headers["content-disposition"] == f'attachment; filename="data-dictionary-template.{kind}"'
        assert got.content == dictionary_files.template(kind)[2] or kind == "xlsx"  # a workbook carries when it was made
    assert http.get("/api/dictionary/template", params={"format": "pdf"}, headers=DEVELOPER).status_code == 422


def test_a_check_writes_nothing_and_an_import_publishes_what_it_showed(http):
    report = upload(http, "check").json()
    assert (report["file"]["title"], report["found"]["tables"], report["found"]["columns"]) == (
        "data-dictionary-template.xlsx", 3, 10)
    assert report["matched"]["tables"] == report["matched"]["of"] == 3 and report["blocked"] is None
    assert report["options"]["publish"] is True and report["publish_now"]["allowed"] is True
    assert (report["scopes"]["dictionary"]["datasets"], report["scopes"]["everything"]["catalog_datasets"]) == (3, 7)
    assert report["plan"]["create"]["dataset"] == 3 and report["plan"]["relationships"]["from_file"] == 2
    assert report["fill"]["available"] is False and "No chat model" in report["fill"]["reason"]
    assert store.published_version() == 0 and store.list_change_sets() == [] and imports.recent() == []

    done = upload(http, "import", token=report["token"]).json()
    record = done["import"]
    assert (done["version"], done["nothing"], done["held"]) == (1, False, 0) and done["staged"] > 0
    assert (record["kind"], record["title"], record["created_by"], record["version"]) == (
        "dictionary", "data-dictionary-template.xlsx", "j.doe", 1)
    assert record["summary"]["unreviewed"] == report["plan"]["unreviewed"] and "fill_error" not in done
    listed = http.get("/api/dictionary/imports", headers=DEVELOPER).json()["imports"]
    assert [one["id"] for one in listed] == [record["id"]]
    assert http.get(f"/api/dictionary/imports/{record['id']}", headers=DEVELOPER).json() == listed[0]
    assert http.get("/api/dictionary/imports/IMP-nope", headers=DEVELOPER).status_code == 404

    # Everything it published reads as unreviewed wherever certification is read, and the totals say how much.
    index = http.get("/api/model").json()
    producers = index["certifications"]["dataset:producers"]
    assert (producers["state"], producers["unreviewed"]["origin"], producers["unreviewed"]["import_id"]) == (
        "unreviewed", "dictionary", record["id"])
    assert producers["parts"] == {"total": 3, "certified": 0, "stale": 0, "unreviewed": 3}
    review = http.get("/api/review").json()
    assert review["unreviewed"] == review["total"] == report["plan"]["unreviewed"]
    (domain,) = review["domains"]
    assert (domain["name"], domain["label"], domain["datasets"]) == (DOMAIN, "Producer Licensing", {"total": 3, "unreviewed": 3})
    assert sum(review["origins"].values()) == review["unreviewed"] and set(review["origins"]) <= set(store.ORIGINS)

    # The same check again has nothing to do, and the check the person read no longer describes an import.
    again = upload(http, "check").json()
    assert again["plan"]["nothing"] is True and again["token"] != report["token"]
    stale = upload(http, "import", token=report["token"])
    assert stale.status_code == 409 and "Check the file again" in stale.json()["detail"]
    assert store.published_version() == 1


def test_marking_reviewed_clears_the_mark_and_counts_down(http):
    upload(http, "import")
    before = http.get("/api/review").json()
    refused = http.post("/api/review", json={"refs": ["dataset:producers"], "nested": True}, headers=VIEWER)
    assert refused.status_code == 403
    one = http.post("/api/review", json={"refs": ["dataset:producers/fields/home_state"]}, headers=OWNER).json()
    assert one["cleared"] == 1 and one["summary"]["unreviewed"] == before["unreviewed"] - 1
    whole = http.post("/api/review", json={"refs": ["dataset:producers"], "nested": True}, headers=OWNER).json()
    assert whole["cleared"] == 3 and whole["summary"]["domains"][0]["datasets"] == {"total": 3, "unreviewed": 2}
    states = http.post("/api/model/certifications", json={"refs": ["dataset:producers/fields/home_state"]}).json()
    assert states["dataset:producers/fields/home_state"]["state"] == "uncertified"
    assert http.get("/api/model").json()["certifications"]["dataset:producers"]["state"] == "uncertified"
    assert http.post("/api/review", json={"refs": []}, headers=OWNER).status_code == 422
    assert http.post("/api/review", json={"refs": ["producers"]}, headers=OWNER).status_code == 400


def test_who_may_not_publish_at_once_imports_for_review(http, monkeypatch):
    report = upload(http, "check", headers=OWNER).json()
    assert report["publish_now"]["allowed"] is False and report["options"]["publish"] is False
    assert report["plan"]["unreviewed"] == 0 and report["fill"]["available"] is False
    refused = upload(http, "import", headers=OWNER, publish="now")
    assert refused.status_code == 403 and store.list_change_sets() == []
    done = upload(http, "import", headers=OWNER, publish="review", token=report["token"]).json()
    assert done["version"] is None and done["staged"] > 0 and store.unreviewed() == {}
    change_set = store.get_change_set(done["change_set"])
    assert change_set["status"] == "open" and store.published_version() == 0
    # An operator may turn publishing at once off for everyone.
    monkeypatch.setattr(config, "QUICK_PUBLISH", False)
    off = upload(http, "check").json()
    assert off["publish_now"]["allowed"] is False and "CATALOG_QUICK_PUBLISH" in off["publish_now"]["reason"]
    assert upload(http, "import", publish="now").status_code == 403


def test_a_file_whose_headers_do_not_say_takes_a_persons_answer(http):
    content = b"Tbl,Col,Notes\r\nPRODUCERS,HOME_STATE,State the producer is based in\r\n"
    report = upload(http, "check", content=content, name="legacy.csv").json()
    assert report["needs"] and report["plan"] is None and "columns hold" in report["blocked"]
    assert [column["reads"] for column in report["file"]["sheets"][0]["columns"]] == [None, None, None]
    said = {"mapping": {"legacy": {"Tbl": "table", "Col": "column", "Notes": "description"}},
            "default_domain": "Producer Licensing"}
    report = upload(http, "check", content=content, name="legacy.csv", **said).json()
    assert report["needs"] == [] and report["blocked"] is None and report["plan"]["create"] == {
        "domain": 1, "dataset": 1, "field": 2}
    done = upload(http, "import", content=content, name="legacy.csv", token=report["token"], **said).json()
    assert done["version"] == 1
    assert store.published_model().field("producers", "home_state")["description"] == "State the producer is based in"


def test_what_cannot_be_read_or_chosen_is_refused_with_what_to_do(http, monkeypatch):
    old = upload(http, "check", content=b"\xd0\xcf\x11\xe0", name="dictionary.xls")
    assert old.status_code == 400 and "Save it as .xlsx or as CSV" in old.json()["detail"]
    assert upload(http, "check", scope="some").status_code == 422
    assert http.post("/api/dictionary/check", files={"file": ("d.csv", io.BytesIO(b"Table\r\nPRODUCERS\r\n"))},
                     data={"options": "{not json"}, headers=DEVELOPER).status_code == 422
    assert http.post("/api/dictionary/check", data={"options": "{}"}, headers=DEVELOPER).status_code == 422
    monkeypatch.setattr(config, "DICTIONARY_MAX_ROWS", 3)
    long = upload(http, "check")
    assert long.status_code == 413 and "more than 3 rows" in long.json()["detail"]
    monkeypatch.undo()
    monkeypatch.setattr(dictionary_files, "MAX_BYTES", 64)
    large = upload(http, "check")
    assert large.status_code == 400 and "at most" in large.json()["detail"]
    assert store.published_version() == 0 and store.list_change_sets() == []


def test_a_check_and_an_import_stream_their_steps(http):
    streamed = frames(upload(http, "check", headers={**DEVELOPER, **STREAM}))
    kinds = [kind for kind, _ in streamed]
    assert kinds[-1] == "result" and set(kinds[:-1]) == {"progress"}
    assert streamed[-1][1]["matched"]["tables"] == 3
    done = frames(upload(http, "import", headers={**DEVELOPER, **STREAM}, token=streamed[-1][1]["token"]))
    assert done[-1][0] == "result" and done[-1][1]["version"] == 1
    assert any("Writing the catalog" in json.dumps(event) for kind, event in done if kind == "progress")
    refused = frames(upload(http, "import", headers={**DEVELOPER, **STREAM}, token="another"))
    assert refused[-1] == ("error", {"status": 409, "detail": refused[-1][1]["detail"]})


def test_a_model_fills_what_the_file_left_out_and_its_work_is_followed(http):
    with ai.use(ai.Services(chat=writer())):
        report = upload(http, "check", fill=True).json()
        estimate = report["fill"]
        assert estimate["available"] is True and estimate["model"] == "fake:chat"
        # The template describes two of its tables in full. The third has no row meaning, and a key column
        # with a label and no description: that is what a model is asked for, in one call.
        assert (estimate["datasets"], estimate["definitions"], estimate["attributes"], estimate["calls"]) == (1, 2, 3, 1)
        assert estimate["budget"]["max_model_calls"] == 1000 and estimate["goes"] == 1
        # Left for review, there is nothing published for a model to fill yet.
        later = upload(http, "check", fill=True, publish="review").json()["fill"]
        assert later["available"] is False and "Review first" in later["reason"]
        done = upload(http, "import", fill=True, token=report["token"]).json()
        assert done["import"]["fill_state"] in ("queued", "running", "done") and "fill_error" not in done
        record = ended(http, done["import"]["id"])
    fill = record["fill"]
    assert (record["fill_state"], fill["done"], fill["failed"], fill["left"]) == ("done", 1, 0, 0)
    assert fill["written"] == estimate["attributes"] and fill["calls"] == 1 and len(fill["versions"]) == 1
    loa = store.published_model().dataset("producer_loa")
    assert loa["row_meaning"] == "One Producer Loa record" and loa["description"] == "What each license allows its holder to sell."
    mark = store.unreviewed("dataset", "producer_loa")["dataset:producer_loa"]
    assert (mark["origin"], mark["written"]) == ("ai", ["row_meaning"])
    assert http.get("/api/review").json()["origins"]["ai"] > 0
    # Each dataset it described is a recorded run.
    runs = http.get("/api/runs", params={"agent": "describing"}, headers=DEVELOPER).json()
    assert runs["total"] == 1 and {run["status"] for run in runs["runs"]} == {"ok"}
    # Done is done: nothing to stop or continue, and asking again finds nothing missing.
    assert http.post(f"/api/dictionary/imports/{record['id']}/stop", headers=DEVELOPER).json()["fill_state"] == "done"
    with ai.use(ai.Services(chat=writer())):
        over = http.post(f"/api/dictionary/imports/{record['id']}/continue", headers=DEVELOPER)
        assert over.status_code == 400 and over.json()["detail"] == "This fill-in is done."
        again = http.post(f"/api/dictionary/imports/{record['id']}/fill", headers=DEVELOPER)
        assert again.status_code == 202 and again.json()["fill_state"] == "done" and again.json()["fill"]["total"] == 0
    assert http.post("/api/dictionary/imports/IMP-nope/stop", headers=DEVELOPER).status_code == 404


def test_without_a_model_the_import_stands_and_says_why_nothing_is_filled(http):
    done = upload(http, "import", fill=True).json()
    assert done["version"] == 1 and "No chat model" in done["fill_error"] and done["import"]["fill_state"] is None
    refused = http.post("/api/dictionary/describe", json={"domains": [DOMAIN]}, headers=DEVELOPER)
    assert refused.status_code == 400 and "No chat model" in refused.json()["detail"]
    estimate = http.post("/api/dictionary/describe/estimate", json={"domains": [DOMAIN]}, headers=DEVELOPER).json()
    assert estimate["available"] is False and estimate["datasets"] == 1 and "No chat model" in estimate["reason"]
    # The import can be filled later, once a model is there: the page shows what that takes before it starts.
    later = f"/api/dictionary/imports/{done['import']['id']}/fill"
    assert http.get(later, headers=DEVELOPER).json()["available"] is False
    with ai.use(ai.Services(chat=writer())):
        told = http.get(later, headers=DEVELOPER).json()
        assert (told["available"], told["datasets"], told["definitions"], told["attributes"], told["calls"]) == (True, 1, 2, 3, 1)
        assert told["publish"] is True and http.get(later, headers=OWNER).json()["publish"] is False
        started = http.post(later, headers=DEVELOPER)
        assert started.status_code == 202
        record = ended(http, done["import"]["id"])
    assert (record["fill_state"], record["fill"]["written"]) == ("done", told["attributes"])
    assert http.get("/api/dictionary/imports/IMP-nope/fill", headers=DEVELOPER).status_code == 404


def test_describe_with_ai_is_asked_for_a_dataset_or_a_domain(http):
    upload(http, "import")
    store.mark_reviewed(["dataset:producer_loa"], "a.patel", nested=True)
    with ai.use(ai.Services(chat=writer())):
        estimate = http.post("/api/dictionary/describe/estimate", json={"datasets": ["producer_loa"]}, headers=DEVELOPER).json()
        assert (estimate["available"], estimate["datasets"], estimate["calls"], estimate["publish"]) == (True, 1, 1, True)
        started = http.post("/api/dictionary/describe", json={"datasets": ["producer_loa"]}, headers=DEVELOPER)
        assert started.status_code == 202 and started.json()["kind"] == "describe"
        record = ended(http, started.json()["id"])
        nothing = http.post("/api/dictionary/describe", json={}, headers=DEVELOPER)
        assert nothing.status_code == 400 and "Say which" in nothing.json()["detail"]
        unknown = http.post("/api/dictionary/describe", json={"datasets": ["nope"]}, headers=DEVELOPER)
        assert unknown.status_code == 400 and "no nope" in unknown.json()["detail"]
    # A person reviewed this dataset, so what the model wrote for it waits for a person.
    assert (record["fill_state"], record["fill"]["written"]) == ("done", 0) and record["fill"]["waiting"] > 0
    assert store.published_model().dataset("producer_loa")["row_meaning"] == ""
    pending = store.list_proposals(record["fill"]["held_change_set"])
    assert pending and {proposal["status"] for proposal in pending} == {"pending"}
    working = http.get("/api/dictionary/imports", params={"working": True}, headers=DEVELOPER).json()["imports"]
    assert working == []
    assert dictionary_api.publish_now({"role": "reviewer"})["allowed"] is True


def test_an_answer_says_which_definitions_nobody_reviewed(http):
    upload(http, "import")
    answer = http.post("/api/ask", json={"domain": DOMAIN, "query": {
        "dataset": "producers", "columns": ["producer_name", "home_state"],
        "filters": [{"field": "home_state", "op": "eq", "values": ["OH"]}]}}, headers=VIEWER).json()
    trust = answer["trust"]
    assert trust["state"] == "unreviewed" and trust["counts"] == {
        "used": 3, "unreviewed": 3, "stale": 0, "uncertified": 0, "certified": 0}
    assert [(one["ref"], one["kind"], one["label"], one["origin"]) for one in trust["definitions"]] == [
        ("dataset:producers", "dataset", "Producers", "dictionary"),
        ("dataset:producers/fields/home_state", "field", "Producers › Home state", "dictionary"),
        ("dataset:producers/fields/producer_name", "field", "Producers › Producer name", "dictionary")]
    assert trust["definitions"][0]["import_id"] == http.get("/api/dictionary/imports", headers=DEVELOPER).json()["imports"][0]["id"]
    assert trust["origins"] == {"dictionary": 3} and trust["more"] == 0
    run = http.get(f"/api/runs/{answer['run_id']}", headers=DEVELOPER).json()
    assert run["meta"]["facts"]["trust"] == {"status": "unreviewed", "used": 3, "unreviewed": 3, "stale": 0,
                                             "uncertified": 0, "certified": 0, "origins": {"dictionary": 3}}
    # Reviewed definitions leave the notice: what is left is uncertified, as any accepted definition is.
    http.post("/api/review", json={"refs": ["dataset:producers"], "nested": True}, headers=OWNER)
    later = http.post("/api/ask", json={"domain": DOMAIN, "query": answer["query"]}, headers=VIEWER).json()["trust"]
    assert later["state"] == "uncertified" and later["counts"]["unreviewed"] == 0 and later["origins"] == {}
    assert later["definitions"][0]["missing"] and "origin" not in later["definitions"][0]
    # A question the planner answers with the dataset's own columns used those fields too.
    asked = http.post("/api/ask", json={"domain": DOMAIN, "question": "Which producers are based in Ohio?"}, headers=VIEWER).json()
    assert asked["query"]["columns"] == [] and asked["trust"]["counts"]["used"] == 4
    assert http.post("/api/ask", json={"domain": DOMAIN, "query": {"dataset": "nope"}}, headers=VIEWER).json().get("trust") is None


def test_the_command_line_checks_and_imports_a_file(http, tmp_path, monkeypatch, capsys):
    from catalog_api import cli

    def run(*args, code=None):
        monkeypatch.setattr("sys.argv", ["catalog", "dictionary", *args])
        if code is None:
            cli.main()
        else:
            with pytest.raises(SystemExit) as stopped:
                cli.main()
            assert stopped.value.code == code
        said = capsys.readouterr()
        return said.out + said.err

    path = tmp_path / "licensing.csv"
    assert run("template", "--format", "csv", "--out", str(path)).strip() == str(path)
    assert path.read_bytes() == dictionary_files.template("csv")[2]
    said = run("check", str(path), code=0)
    assert "licensing.csv: 17 rows in 1 sheet" in said and "In source  3 of 3 tables, 10 of 10 columns" in said
    assert "Scope *    only what the file describes: 3 new datasets, 10 new fields; the catalog would hold 3 datasets" in said
    assert "Would add  1 domain, 3 datasets, 10 fields, 2 relationships, 1 query example kept as evidence" in said
    assert "17 definitions published at once and marked unreviewed" in said and "Problems   0 errors, 0 warnings" in said
    assert json.loads(run("check", str(path), "--scope", "everything", "--json", code=0))["scopes"]["everything"]["datasets"] == 7
    assert store.published_version() == 0
    # Left for review by someone who may not publish at once, then published at once by a developer.
    refused = run("import", str(path), "--role", "business_owner", code=1)
    assert "Only a developer or a reviewer" in refused and store.published_version() == 0
    staged = json.loads(run("import", str(path), "--review", "--user", "a.patel", "--role", "business_owner"))
    assert staged["version"] is None and staged["proposals"] > 0 and staged["unreviewed"] == 0
    store.abandon_change_set(staged["change_set"], "a.patel", "business_owner", "Imported at once instead")
    done = json.loads(run("import", str(path), "--user", "j.doe"))
    assert (done["version"], done["unreviewed"], done["held"]) == (1, 17, 0) and "fill" not in done
    listed = run("imports").splitlines()
    assert len(listed) == 2 and done["import"] in listed[0] and "v1" in listed[0] and "licensing.csv" in listed[0]
    assert "Nothing to do: the catalog already holds what this file describes." in run("check", str(path), code=0)
    # What cannot be imported says why, and writes nothing.
    assert "The file has no domain nope. Its domains are producer_licensing." in run("import", str(path), "--domain", "nope", code=1)
    assert "No such file" in run("check", str(tmp_path / "nope.csv"), code=1)
    assert store.published_version() == 1 and len(imports.recent()) == 2
    # With --fill the configured model writes what is missing, in this process, and the outcome is printed.
    services = ai.Services(chat=writer())
    monkeypatch.setattr("catalog_api.wiring.open_services", lambda: ai.use(services))
    store.clear()
    fulltext.clear()
    changed(reset=True)
    filled = json.loads(run("import", str(path), "--fill"))
    assert filled["fill"]["state"] == "done" and filled["fill"]["written"] == 3 and filled["fill"]["calls"] == 1
    monkeypatch.setattr("catalog_api.wiring.open_services", lambda: ai.use(ai.Services()))
    assert "No chat model" in json.loads(run("import", str(path), "--fill"))["fill"]["reason"]


def test_what_a_fill_in_may_spend_is_read_from_the_environment(tmp_path):
    from catalog_api.settings import Settings
    from catalog_api.wiring import open_services
    from ihub_semantic.budgets import DescribingBudget

    assert Settings.from_env({}).describing == DescribingBudget(max_model_calls=1000, max_cost_micro_usd=None)
    with pytest.raises(ValueError, match="DESCRIBING_MAX_MODEL_CALLS"):
        Settings.from_env({"DESCRIBING_MAX_MODEL_CALLS": "0"})
    # A limit on cost needs the model's price, as every other cost limit does, and is found out at startup.
    path = tmp_path / "models.json"
    env = {"IHUB_CHAT_MODEL": "openai:an-alias", "IHUB_MODEL_PROFILES_FILE": str(path), "DESCRIBING_MAX_MODEL_CALLS": " 40 ",
           "DESCRIBING_MAX_RUN_COST_USD": "2.50", "OPENAI_BASE_URL": "https://models.invalid/v1", "OPENAI_API_KEY": "synthetic"}
    path.write_text(json.dumps({"openai:an-alias": {}}))
    with pytest.raises(ValueError, match="DESCRIBING_MAX_RUN_COST_USD requires configured prices for openai:an-alias"):
        Settings.from_env(env)
    path.write_text(json.dumps({"openai:an-alias": {"prices": {"input": 2, "output": 8}}}))
    settings = Settings.from_env(env)
    assert settings.describing == DescribingBudget(max_model_calls=40, max_cost_micro_usd=2_500_000)
    with open_services(settings, directory=tmp_path) as services:
        assert services.describing == settings.describing
