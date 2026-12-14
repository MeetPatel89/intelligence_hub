"""Run the notebooks of docs/notebooks from a clean kernel, and fail on any error.

    uv run tools/notebooks.py            run every notebook
    uv run tools/notebooks.py --write    run them and save their outputs into the files

The kernel is this interpreter, named in a kernel spec of its own, so a kernel installed elsewhere on the machine
is never the one that runs them. It starts with this process's environment: under pytest it therefore may not
read `.env` or open a store that was not made for tests, which the notebooks do not need (`lab.open` keeps its
state in a temporary directory). The suite runs them in `apps/catalog/tests/test_notebooks.py`.
"""
from __future__ import annotations

import argparse
from contextlib import contextmanager
import json
import os
from pathlib import Path
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NOTEBOOKS = ROOT / "docs" / "notebooks"
KERNEL = "ihub-notebooks"
# How the files name their kernel, so they open with the kernel of whoever opens them.
KERNELSPEC = {"display_name": "Python 3 (ipykernel)", "language": "python", "name": "python3"}


def notebooks() -> list[Path]:
    return sorted(NOTEBOOKS.glob("*.ipynb"))


@contextmanager
def _kernel():
    """A kernel spec for this interpreter, found first while the block runs."""
    with tempfile.TemporaryDirectory(prefix="ihub-kernels-") as home:
        spec = Path(home) / "kernels" / KERNEL
        spec.mkdir(parents=True)
        (spec / "kernel.json").write_text(json.dumps({
            "argv": [sys.executable, "-m", "ipykernel_launcher", "-f", "{connection_file}"],
            "display_name": "ihub notebooks", "language": "python"}), encoding="utf-8")
        saved = {key: os.environ.get(key) for key in ("JUPYTER_PATH", "JUPYTER_PLATFORM_DIRS")}
        os.environ["JUPYTER_PATH"] = home + (os.pathsep + saved["JUPYTER_PATH"] if saved["JUPYTER_PATH"] else "")
        os.environ["JUPYTER_PLATFORM_DIRS"] = "1"
        try:
            yield KERNEL
        finally:
            for key, value in saved.items():
                if value is None:
                    os.environ.pop(key, None)
                else:
                    os.environ[key] = value


def run(path: Path, *, timeout: int = 900):
    """The notebook at `path`, executed from its own folder. Raises `nbclient.exceptions.CellExecutionError`
    with the failing cell and its traceback."""
    import nbformat
    from nbclient import NotebookClient
    notebook = nbformat.read(path, as_version=4)
    with _kernel() as kernel:
        NotebookClient(notebook, timeout=timeout, kernel_name=kernel, record_timing=False,
                       resources={"metadata": {"path": str(path.parent)}}).execute()
    notebook.metadata["kernelspec"] = dict(KERNELSPEC)
    notebook.metadata.get("language_info", {}).pop("version", None)
    return notebook


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--write", action="store_true", help="save the outputs into the notebooks")
    parser.add_argument("names", nargs="*", help="notebooks to run, by file name; all when none is named")
    args = parser.parse_args(argv)
    import nbformat
    for path in notebooks():
        if args.names and path.name not in args.names:
            continue
        print(f"Running {path.relative_to(ROOT)}", flush=True)
        notebook = run(path)
        if args.write:
            nbformat.write(notebook, path)


if __name__ == "__main__":
    main()
