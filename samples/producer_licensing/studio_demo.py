"""Start an isolated Studio with synthetic edge-case data for the two reference queries."""
import argparse
import os
from pathlib import Path
import sqlite3
import tempfile

import uvicorn


def prepare(directory: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "studio-fixture.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]:
            return path
        db.execute("""CREATE TABLE PRODUCER_LICENSES(PRODUCER_USERID_C TEXT, LIC_JURIS_ID_C TEXT, LIC_STATUS_C TEXT,
                   LIC_TERM_DATE_D TEXT, RENEWAL_DATE_D TEXT, TRAN_EFT_DATE_D TEXT, AGENT_AGENCY_LIC_ID_C TEXT, AUDIT TEXT)""")
        db.execute("CREATE TABLE PRODUCER_KEY(PRODUCER_USERID_C TEXT, PRODUCER_IND_ID TEXT)")
        db.execute("CREATE TABLE PRODUCER_LOA(AGENT_AGENCY_LIC_ID_C TEXT, PROMPT_BUS_CODE TEXT)")
        db.execute("CREATE TABLE RegEd_LOA_Codes_Licenses(RegEd_LOA_Codes TEXT, State TEXT, Producer_Type TEXT, ProductLine TEXT, Classification TEXT)")
        db.executemany("INSERT INTO PRODUCER_LICENSES VALUES('A3225170','GA',?,NULL,'2024','2023',?,?)",
                       [("7010", "L1", "old"), ("7010", "L2", "new"), ("7013", "L1", "new")])
        db.executemany("INSERT INTO PRODUCER_LICENSES VALUES('T501','FL','7011','2024',NULL,NULL,?,?)",
                       [("T1", "first"), ("T1", "second"), (None, "missing identifier")])
        db.executemany("INSERT INTO PRODUCER_KEY VALUES('A3225170',?)", [("1001",), ("1001",), ("1002",), ("other",)])
        db.executemany("INSERT INTO PRODUCER_LOA VALUES(?, '42')", [("L1",), ("L2",)])
        db.executemany("INSERT INTO RegEd_LOA_Codes_Licenses VALUES('42',?,?, 'AH',?)",
                       [("GA", "Agent", "Georgia agent"), ("GA", "Agency", "Georgia agency"),
                        ("GA", "Agent", "Georgia agent"), ("FL", "Agent", "Florida agent")])
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, help="Persist the synthetic source and authoring history here.")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--agent-files", type=Path, metavar="FOLDER", help="List two repositories of agents and skills, which are the "
                        "folders agent-files and drafts of this one and not GitHub. A file changed there is a new commit.")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="studio-demo-") as temporary:
        directory = (args.directory or Path(temporary)).resolve()
        source = prepare(directory)
        os.environ.update(CATALOG_HOME=str(directory), CATALOG_DATA_DIR=str(directory / "catalog"),
                          CATALOG_PROFILE="local", CATALOG_SOURCE="sqlite", CATALOG_SQLITE_PATH=str(source))
        if args.agent_files:
            from catalog_api.testing import serve  # reads the settings above, so not before them
            serve(args.agent_files.resolve(), directory / "repositories.json", {
                "agent-files": {"branch": "main", "tools": {"catalog/get_metric": "definition"}},
                "drafts": {"branch": "main", "access": "developers"}})
        print(f"Knowledge Studio: http://127.0.0.1:{args.port}/#/studio", flush=True)
        uvicorn.run("catalog_api.app:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
