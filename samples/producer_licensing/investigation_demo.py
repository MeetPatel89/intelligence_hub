"""Start the licensing sample with a team's agent files, to try an investigation from a file in Git to a cited answer.

A folder stands in for the team's repository on GitHub. The first start writes an agent, two skills and instructions
into it, and a file changed there is a new commit, which the next sync reads. The answers come from the chat model that
your settings name (`IHUB_CHAT_MODEL`): without one, everything but Run works. The catalog is made for this server and
goes with it, so your own is neither read nor changed.
"""
import argparse
import json
import os
from pathlib import Path
import tempfile

import uvicorn

NAME = "agent-files"
ENTRY = {"branch": "main", "tools": {"catalog/get_metric": "definition", "catalog/get_lineage": "lineage"}}


def prepare(folder: Path) -> Path:
    """The team's repository in `folder`. Where there is none yet, it gets the files of the evaluation of investigations."""
    from ihub_semantic.evaluate_investigations import CASES
    repository = folder / NAME
    if not repository.exists():
        for path, text in json.loads(CASES.read_text(encoding="utf-8"))["files"].items():
            (repository / path).parent.mkdir(parents=True, exist_ok=True)
            (repository / path).write_text(text, encoding="utf-8")
    return repository


def main():
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", type=Path, help="Keep the repository in this folder. Otherwise it goes when the server stops.")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="investigation-demo-") as temporary:
        # Only the chat model of your own settings is used. These take the place of what your .env says of the rest.
        os.environ.update(CATALOG_DATA_DIR=str(Path(temporary, "catalog")), CATALOG_PROFILE="licensing", CATALOG_SOURCE="sqlite",
                          CATALOG_STORE="sqlite", CATALOG_IDENTITY_MODE="demo", IHUB_EMBEDDING_MODEL="", EMBEDDING_MODEL="")
        from catalog_api import checking, testing  # they read the settings above, so not before them
        from ihub_semantic import seed, store
        folder = (args.folder or Path(temporary, "repositories")).resolve()
        repository = prepare(folder)
        testing.serve(folder, Path(temporary, "repositories.json"), {NAME: ENTRY})
        seed.ensure_seeded()
        checking.run(store.published_model(), ref="dataset:licenses")  # what finds a code that nobody explained
        print(f"The team's repository is the folder {repository}", flush=True)
        print(f"Sync it as a developer: http://127.0.0.1:{args.port}/#/assets", flush=True)
        uvicorn.run("catalog_api.app:app", host="127.0.0.1", port=args.port, log_level="warning")


if __name__ == "__main__":
    main()
