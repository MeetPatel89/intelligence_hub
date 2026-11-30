"""A catalog as a directory of files: deterministic export, offline validation, diff and apply."""

import subprocess
import sys

import pytest

from ihub_semantic import files, store
from ihub_semantic.yaml_io import ParseIssue, parse_documents


def test_export_is_deterministic_and_round_trips(tmp_path):
    model = store.published_model()
    first = files.write_tree(model, tmp_path)
    assert first["written"] and not first["unchanged"]
    assert "producer_licensing/domain.yaml" in first["written"]
    assert "producer_licensing/datasets/licenses.yaml" in first["written"]
    again = files.write_tree(store.published_model(), tmp_path)
    assert again["written"] == [] and sorted(again["unchanged"]) == sorted(first["written"])

    docs = files.read_tree(tmp_path)
    assert files.plan_apply(docs, model) == []
    rebuilt = files.model_from(docs)
    assert rebuilt.elements == model.elements


def test_edit_a_file_then_diff_and_apply(tmp_path):
    files.write_tree(store.published_model(), tmp_path)
    path = tmp_path / "producer_licensing/datasets/producers.yaml"
    path.write_text(path.read_text().replace("label: Producer name", "label: Producer full name"))
    (tmp_path / "producer_licensing/datasets/licenses.yaml").unlink()

    planned = files.plan_apply(files.read_tree(tmp_path), store.published_model())
    assert [(p["action"], p["id"]) for p in planned] == [("update", "producers")]
    pruned = files.plan_apply(files.read_tree(tmp_path), store.published_model(), prune=True)
    assert ("delete", "licenses") in [(p["action"], p["id"]) for p in pruned]

    result = files.apply(tmp_path, "j.doe")
    draft = store.get_model(result["change_set_id"])
    assert draft.field("producers", "name")["label"] == "Producer full name"
    assert draft.dataset("licenses") is not None, "files missing from the tree are not deleted without --prune"
    assert store.published_model().field("producers", "name")["label"] == "Producer name", "nothing is published"
    assert files.apply(tmp_path, "j.doe", cs_id=result["change_set_id"])["proposals"] == []


def test_read_tree_reports_errors_per_file(tmp_path):
    files.write_tree(store.published_model(), tmp_path)
    (tmp_path / "producer_licensing/datasets/producers.yaml").write_text("kind: Dataset\nid: producers\n")
    (tmp_path / "producer_licensing/vocab_extra.yaml").write_text("apiVersion: catalog/v9\nkind: Domain\n")
    with pytest.raises(ParseIssue) as e:
        files.read_tree(tmp_path)
    by_file = {err["file"] for err in e.value.errors}
    assert by_file == {"producer_licensing/datasets/producers.yaml", "producer_licensing/vocab_extra.yaml"}
    assert any("apiVersion" in err["message"] for err in e.value.errors)


def test_unsupported_api_version_is_rejected():
    with pytest.raises(ParseIssue, match="apiVersion"):
        parse_documents("apiVersion: other/v1\nkind: Domain\nid: x\nlabel: X\n")


def test_cli_validates_a_directory_without_a_source(tmp_path):
    files.write_tree(store.published_model(), tmp_path)
    run = subprocess.run([sys.executable, "-m", "catalog_api.cli", "validate", str(tmp_path)],
                         capture_output=True, text=True)
    assert run.returncode == 0, run.stderr
    assert " 0 errors" in run.stdout

    (tmp_path / "producer_licensing/datasets/producers.yaml").write_text(
        (tmp_path / "producer_licensing/datasets/producers.yaml").read_text().replace("- holder_key", "- missing"))
    run = subprocess.run([sys.executable, "-m", "catalog_api.cli", "validate", str(tmp_path)],
                         capture_output=True, text=True)
    assert run.returncode == 1 and "missing" in run.stderr


def test_catalog_v1_files_are_upgraded_on_import():
    import json
    from pathlib import Path

    import yaml

    names = {"domain": "Domain", "vocabulary": "Vocabulary", "dataset": "Dataset", "verified_example": "VerifiedExample",
             "convention": "Convention"}
    rows = json.loads((Path(__file__).parent / "fixtures" / "catalog_v1.json").read_text())["tables"]["elements"]
    docs = [{"apiVersion": "catalog/v1", "kind": names[r["kind"]], **json.loads(r["body"])}
            for r in rows if r["kind"] in names]
    # A v1 dataset whose source is a join cannot become a dataset: the upload says so instead of guessing.
    with pytest.raises(ParseIssue, match="license_product_lines cannot become a dataset .*verified query"):
        parse_documents(yaml.safe_dump_all(docs), "catalog-v1.yaml")
    parsed = parse_documents(yaml.safe_dump_all([d for d in docs if d.get("id") != "license_product_lines"]),
                             "catalog-v1.yaml")
    by_kind = {}
    for d in parsed:
        by_kind.setdefault(d["kind"], set()).add(d["id"])
    published = store.published_model()
    assert by_kind["dataset"] == set(published.elements["dataset"]) - {"license_product_lines"}
    assert by_kind["relationship"] == set(published.elements["relationship"])
    assert by_kind["value_mapping"] == set(published.elements["value_mapping"])
    assert by_kind["test"] == set(published.elements["test"])
    relationship = next(d["body"] for d in parsed if d["id"] == "covers_product_line")
    assert relationship == published.relationship("covers_product_line")


def test_ossie_export_and_import_through_the_cli(tmp_path):
    import json

    def cli(*args):
        return subprocess.run([sys.executable, "-m", "catalog_api.cli", "ossie", *args], capture_output=True, text=True)

    path = tmp_path / "licensing.ossie.yaml"
    run = cli("export", "--domain", "producer_licensing", "--out", str(path))
    assert run.returncode == 0, run.stderr
    assert path.read_text().startswith("version: 0.3.0.dev0\nname: producer_licensing\n")
    assert json.loads(run.stderr.splitlines()[-1])["domain"] == "producer_licensing"

    run = cli("import", str(path), "--dry-run")
    assert run.returncode == 0 and run.stdout == "", run.stdout + run.stderr  # a round trip changes nothing

    path.write_text(path.read_text().replace("label: License ID", "label: License identifier", 1))
    run = cli("import", str(path), "--dry-run")
    assert run.stdout.split() == ["update", "dataset:licenses"], run.stdout + run.stderr
    run = cli("import", str(path), "--title", "Ossie edit")
    assert run.returncode == 0, run.stderr
    cs = json.loads(run.stdout)["change_set_id"]
    assert store.get_model(cs).field("licenses", "license_id")["label"] == "License identifier"
    assert store.published_model().field("licenses", "license_id")["label"] == "License ID"

    every = cli("export", "--out", str(tmp_path / "all"))
    assert every.returncode == 0 and (tmp_path / "all/producer_licensing.ossie.yaml").exists(), every.stderr

    path.write_text("version: '0.1'\nname: x\ndatasets: []\n")
    bad = cli("import", str(path))
    assert bad.returncode == 1 and "version" in bad.stderr
