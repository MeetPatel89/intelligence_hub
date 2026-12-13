"""The same application contract runs in a fresh process for each source vendor."""

from collections import Counter
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
import subprocess
import sys

import pytest
import sqlalchemy as sa

from ihub_semantic.clinvar_fixture import BUNDLE, load_sample
from ihub_semantic.sources import SQLiteSource

from ihub_semantic.config import PATHS

ROOT = PATHS.home


def fixture_rows(table):
    with (BUNDLE / f"{table}.csv").open(encoding="utf-8", newline="") as stream:
        return list(csv.DictReader(stream))


def check_api():
    from fastapi.testclient import TestClient
    from ihub_semantic import store
    from catalog_api.app import app
    from ihub_semantic.runtime import example_from_answer, run_example
    from ihub_semantic.sources import active_source

    interpretations = fixture_rows("interpretations")
    submissions = fixture_rows("submissions")
    links = fixture_rows("interpretation_conditions")
    cf = {r["rcv_accession"] for r in links if r["condition_id"] == "C0010674"}
    conflicts = {r["rcv_accession"]: r["variation_id"] for r in interpretations
                 if r["rcv_accession"] in cf and r["classification"] == "Conflicting classifications of pathogenicity"}
    detail = Counter(conflicts[r["rcv_accession"]] for r in submissions if r["rcv_accession"] in conflicts)
    assert detail == {"35839": 9}
    with TestClient(app) as client:
        def post(path, body):
            response = client.post(path, json=body)
            assert response.status_code == 200, response.text
            result = response.json()
            assert not result.get("error"), result
            return result

        def ask_keys(question, field):
            result = post("/api/ask", {"question": question})
            i = [c["key"] for c in result["columns"]].index(field)
            return Counter(str(row[i]) for row in result["rows"])

        status = client.get("/api/status").json()
        assert status["profile"] == "clinvar" and status["source"] == os.environ["CATALOG_SOURCE"]
        schema = client.get("/api/technical/tables").json()["tables"]
        assert {t["name"]: t["row_count"] for t in schema} == {
            p.stem: len(fixture_rows(p.stem)) for p in BUNDLE.glob("*.csv")}
        bridge = client.get("/api/technical/tables/interpretation_conditions").json()
        assert [c["name"] for c in bridge["columns"] if c["pk"]] == ["rcv_accession", "condition_id"]
        assert {k["ref_table"] for k in bridge["foreign_keys"]} == {"interpretations", "conditions"}
        assert client.get("/api/technical/tables/submissions/sample").status_code == 200
        profile = post("/api/technical/profile", {"table": "submissions", "column": "classification"})
        assert profile["distinct"] == len({r["classification"] for r in submissions})
        assert all(ex.get("pending") for ex in client.get("/api/examples").json())  # nothing has run yet
        ran = post("/api/checks/run", {})
        assert ran["pending"] == [] and ran["checks"]["pending"] == 0
        assert client.get("/api/validate").json()["issues"] == []
        assert all(ex["passed"] for ex in client.get("/api/examples").json())

        samples = status["workbench_samples"]
        assert ask_keys(samples[0]["question"], "variation_id") == {v: 1 for v in conflicts.values()}
        for question, field, rows, accepted in [
            ("Show P/LP interpretations", "rcv_accession", interpretations,
             {"Pathogenic", "Likely pathogenic", "Pathogenic/Likely pathogenic"}),
            ("Show Likely pathogenic interpretations", "rcv_accession", interpretations, {"Likely pathogenic"}),
            ("Show P/LP submissions", "scv_accession", submissions,
             {"Pathogenic", "Likely pathogenic", "pathogenic", "likely pathogenic", "Likely Pathogenic"}),
            ("Show pathogenic submissions", "scv_accession", submissions, {"pathogenic"}),
        ]:
            assert ask_keys(question, field) == Counter(r[field] for r in rows if r["classification"] in accepted)
        for question, field, rows, statuses in [
            ("Show one-star interpretations", "rcv_accession", interpretations,
             {"criteria provided, single submitter", "criteria provided, conflicting classifications"}),
            ("Show one-star submissions", "scv_accession", submissions, {"criteria provided, single submitter"}),
        ]:
            assert ask_keys(question, field) == Counter(r[field] for r in rows if r["review_status"] in statuses)

        for sample, expected_rows in zip(samples, [len(set(conflicts.values())), sum(detail.values()), 4]):
            assert len(post("/api/extract/run", sample)["rows"]) == expected_rows
            extracted = post("/api/extract", sample)
            assert extracted["findings"] and not extracted["errors"]
        comparison = post("/api/extract/compare", {"queries": samples[:2]})
        case = comparison["instances"][0]
        assert case["differs"] and case["cells"][1]["keys"] == detail
        assert case["published"]["keys"] == {v: 1 for v in conflicts.values()}
        chosen = post("/api/extract/compare/tests", {"question": samples[0]["question"], "intended": "detail",
                      "dataset": "variants", "instances": [{"question": case["question"], "key_counts": detail}]})
        draft_model = store.get_model(chosen["change_set_id"])
        example = next(e for e in draft_model.all("test") if e["origin"] == "compare:detail")
        assert example["expects"]["row_count"] == 9 and example["expects"]["key_counts"] == detail
        assert not run_example(example, draft_model)["passed"]
        details_only = post("/api/extract/compare", {"queries": [samples[1], samples[1]]})
        assert details_only["instances"][0]["differs"]  # Same variant key, different multiplicity from the model.
        options = next(f["options"] for f in extracted["findings"] if f["kind"] == "save")
        assert [o["label"] for o in options] == ["Save as a draft verified query"]
        members = post("/api/technical/profile", {"dataset": "interpretation_members", "column": "condition_id"})
        assert members["rows"] == len(links)
        native = post("/api/extract/run", {"dialect": "tsql", "sql":
            "SELECT TOP 2 v.[variation_id] FROM [clinvar_sample].[variants] AS v ORDER BY v.[variation_id]"})
        assert native["rows"] == [[7199], [35839]]
        if status["source"] == "azure-sql":
            assert "TOP" in native["sql"] and "clinvar_sample" in native["sql"]
        for bad in ("SELECT * INTO altered FROM variants", "SELECT 1; SELECT 2", "SELECT * FROM other.variants"):
            assert client.post("/api/extract/run", json={"dialect": "tsql", "sql": bad}).status_code == 400

        model = store.published_model()
        saved = example_from_answer("Show P/LP interpretations", model, "test")
        del saved["expects"]["operations"][0]["filter"]["values"][-1]
        assert not run_example(saved, model)["passed"]
        saved = example_from_answer(samples[0]["question"], model, "test")
        saved["expects"]["operations"][0]["related"]["where"][0]["values"] = ["bad literal"]
        assert not run_example(saved, model)["passed"]

        from ihub_semantic.rename import references, rewrite
        ref = "dataset:interpretation_members/fields/condition_id"
        assert any(samples[0]["question"] in desc for desc in references(model, ref))
        renamed = rewrite(model, ref, "condition_key")
        assert run_example(renamed.get("test", "ex_cf_conflict"), renamed)["passed"]

        source = active_source()
        assert source.query("SELECT * FROM (SELECT 1 UNION SELECT 2) AS numbers ORDER BY 1")["rows"] == [[1], [2]]
        assert source.query("SELECT gene, COUNT(*) FROM variants GROUP BY 1 ORDER BY gene")["rows"] == [
            ["CFTR", 3], ["PAH", 3]]
        assert source.query("SELECT clinvar_sample.variants.gene FROM clinvar_sample.variants "
                            "WHERE variation_id = ?", (7199,))["rows"] == [["CFTR"]]
        bound = source.query("SELECT ? AS label FROM variants ORDER BY variation_id LIMIT ?", ("one", 1), trace=True)
        assert bound["rows"] == [["one"]]
        assert bound["params"] == ([1, "one"] if status["source"] == "azure-sql" else ["one", 1])
        bounded = source.query("SELECT * FROM submissions", max_rows=2)
        assert len(bounded["rows"]) == 2 and bounded["truncated"]
        assert client.post("/api/admin/reset").status_code == 200
        assert client.get("/api/technical/tables").json()["tables"] == schema


@pytest.mark.parametrize("vendor", ["sqlite", "azure-sql"])
def test_sample_profile(tmp_path, vendor):
    # A second workspace keeps its state in files of its own, whatever store the suite runs on.
    env = dict(os.environ, CATALOG_PROFILE="clinvar", CATALOG_SOURCE=vendor, CATALOG_DATA_DIR=str(tmp_path),
               CATALOG_STORE="sqlite")
    if vendor == "azure-sql":
        for target in ("CATALOG_SOURCE_DSN", "CATALOG_LOAD_DSN"):
            test_dsn = os.environ.get(target.replace("CATALOG_", "CATALOG_TEST_"))
            if not test_dsn:
                pytest.skip("Set CATALOG_TEST_SOURCE_DSN and CATALOG_TEST_LOAD_DSN for an integration database")
            env[target] = test_dsn
    for i in range(2):
        run = subprocess.run([sys.executable, "-m", "catalog_api.cli", "load-sample"], cwd=ROOT, env=env,
                             capture_output=True, text=True, timeout=90, check=True)
        status = json.loads(run.stdout)["status"]
        assert status in (("verified",) if i else ("loaded", "verified"))
    env.pop("CATALOG_LOAD_DSN", None)
    subprocess.run([sys.executable, __file__], cwd=ROOT, env=env, timeout=180, check=True)
    assert (tmp_path / "clinvar" / "catalog.db").exists()
    assert not (tmp_path / "catalog.db").exists()


def test_failed_load_rolls_back_ddl_and_rows(tmp_path, monkeypatch):
    source = SQLiteSource(tmp_path / "fixture.db")
    engine = source.make_engine(write=True)

    @sa.event.listens_for(engine, "before_cursor_execute")
    def interrupt(conn, cursor, statement, parameters, context, many):
        if statement.startswith("INSERT INTO interpretations"):
            raise RuntimeError("interrupted load")

    with monkeypatch.context() as m:
        m.setattr(source, "make_engine", lambda *, write: engine)
        with pytest.raises(RuntimeError, match="interrupted"):
            load_sample(source)
    assert source.discover() == []
    with ThreadPoolExecutor(max_workers=2) as pool:
        states = list(pool.map(lambda _: load_sample(source)["status"], range(2)))
    assert sorted(states) == ["loaded", "verified"]


def test_loader_rejects_existing_data_or_schema_drift(tmp_path):
    source = SQLiteSource(tmp_path / "fixture.db")
    load_sample(source)
    with source.load_transaction() as c:
        c.exec_driver_sql("UPDATE variants SET gene='changed' WHERE variation_id=7199")
    with pytest.raises(ValueError, match="Data conflict in variants"):
        load_sample(source)
    assert source.query("SELECT gene FROM variants WHERE variation_id=7199")["rows"] == [["changed"]]
    with source.load_transaction() as c:
        c.exec_driver_sql("ALTER TABLE conditions ADD COLUMN extra TEXT")
    with pytest.raises(ValueError, match="Schema conflict in conditions"):
        load_sample(source)


def test_llm_plan_uses_catalog_mappings(monkeypatch):
    from ihub_core import ChatCapabilities, ChatResponse, Message
    from ihub_core.testing import FakeChatModel
    from ihub_semantic import ai
    from ihub_semantic.clinvar_model import P_LP, seed_elements
    from ihub_semantic.model import Model
    from ihub_semantic.models import KIND_MODELS
    from ihub_semantic.planner import plan_llm

    model = Model()
    for kind, record in seed_elements():
        model.put(kind, record["name"], KIND_MODELS[kind].model_validate(record).model_dump(by_alias=True))
    # Exercise normalization even when the optional planner emits a partial group,
    # or the whole group when the user explicitly named just one raw code.
    def planned(question, generated):
        proposal = {"dataset": "interpretations", "filters": [{"field": "classification", "values": generated}]}
        caps = ChatCapabilities(json_output=True, system_prompt=False, multi_turn=False)
        fake = FakeChatModel([ChatResponse(Message.from_text("assistant", json.dumps(proposal)))], capabilities=caps)
        with ai.use(ai.Services(chat=fake)):
            planned = plan_llm(question, model, "clinvar", [])["query"]
        assert fake.requests[0].json_output and [m.role for m in fake.requests[0].messages] == ["user"]
        return planned.filters[0].values

    from ihub_semantic import config
    monkeypatch.setattr(config, "CONNECTION", "clinvar")
    assert planned("Show P/LP interpretations", ["Pathogenic"]) == P_LP
    assert planned("Show Likely pathogenic interpretations", P_LP) == ["Likely pathogenic"]


if __name__ == "__main__":
    check_api()
