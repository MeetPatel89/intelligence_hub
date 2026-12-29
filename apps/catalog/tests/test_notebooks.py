"""The retrieval notebooks in docs/notebooks: each runs from a clean kernel without an error, and what is committed
was made from a sample catalog with the stand-in models.

The kernel starts with this process's environment, so it is a test process too: it reads no `.env` and can open
no store that was not made for tests. The notebooks need neither: `lab.open` keeps its state in a temporary
directory, and the stand-in models call no one. Skipped where the dev group's notebook tools are not installed.
"""
import ast
import importlib.util
import json
from pathlib import Path
import tempfile

import pytest

ROOT = Path(__file__).resolve().parents[3]
NOTEBOOKS = sorted((ROOT / "docs" / "notebooks").glob("*.ipynb"))


def _tool():
    spec = importlib.util.spec_from_file_location("notebooks_tool", ROOT / "tools" / "notebooks.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def _parameters(path: Path) -> dict[str, ast.expr]:
    cells = [cell for cell in json.loads(path.read_text(encoding="utf-8"))["cells"]
             if "parameters" in cell.get("metadata", {}).get("tags", [])]
    assert len(cells) == 1, f"{path.name} has {len(cells)} cells tagged parameters, not one"
    tree = ast.parse("".join(cells[0]["source"]))
    return {target.id: node.value for node in tree.body if isinstance(node, ast.Assign)
            for target in node.targets if isinstance(target, ast.Name)}


def test_there_are_notebooks():
    assert [path.name for path in NOTEBOOKS] == [
        "01_what_is_searched.ipynb", "02_one_question_step_by_step.ipynb", "03_from_hits_to_the_prompt.ipynb"]


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda path: path.stem)
def test_a_notebook_is_committed_as_run_on_a_sample_offline(path):
    """A refresh writes the outputs of whatever the parameter cell chose. Outputs of a real catalog, or of a real
    provider's models, must not be committed by accident."""
    parameters = _parameters(path)
    catalog = parameters.get("CATALOG")
    assert isinstance(catalog, ast.Constant) and str(catalog.value).startswith("sample:"), \
        f"{path.name}: CATALOG must name a sample catalog"
    models = parameters.get("USE_CONFIGURED_MODELS")
    assert isinstance(models, ast.Constant) and models.value is False, f"{path.name}: USE_CONFIGURED_MODELS must be False"
    saved = path.read_text(encoding="utf-8")
    for local in {str(Path.home()), tempfile.gettempdir()}:
        assert local not in saved, f"{path.name}: its outputs name a path of this machine"


@pytest.mark.parametrize("path", NOTEBOOKS, ids=lambda path: path.stem)
def test_a_notebook_runs_from_a_clean_kernel(path):
    for module in ("nbclient", "nbformat", "ipykernel"):
        pytest.importorskip(module)
    notebook = _tool().run(path, timeout=600)
    errors = [output for cell in notebook.cells for output in cell.get("outputs", [])
              if output.get("output_type") == "error"]
    assert not errors
