from importlib.resources import files
import json


def test_wheel_resources():
    assets = files("ihub_semantic") / "assets"
    assert json.loads((assets / "clinvar" / "manifest.json").read_text(encoding="utf-8"))
    assert len(json.loads((assets / "modeling_tasks.json").read_text(encoding="utf-8"))) == 5
    assert len(json.loads((assets / "search_cases.json").read_text(encoding="utf-8"))["licensing"]) >= 25
