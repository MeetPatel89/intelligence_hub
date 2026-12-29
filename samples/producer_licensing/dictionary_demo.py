"""Start an isolated app over the seven producer tables with an empty catalog, to try a data dictionary import."""
import argparse
import csv
import os
from pathlib import Path
import sqlite3
import tempfile

import uvicorn

HERE = Path(__file__).resolve().parent
DICTIONARY = HERE / "data_dictionary.csv"
AUDIT = "MODIFIED_TIME DATETIME, MODIFIED_BY VARCHAR(50), INSERTED_TIME DATETIME, INSERTED_BY VARCHAR(50)"
CONTRACT = """START_DATE DATE, TERMINATION_DATE DATE, PRODUCTS VARCHAR(4000), LINE_OF_BUSINESS VARCHAR(4000),
    PREFERRED_COMMUNICATION_METHOD VARCHAR(100), LAST_MODIFIED_BY VARCHAR(100), LAST_MODIFIED_DATE DATE,
    WRITING_COMPANY VARCHAR(100)"""
PRODUCER = "FOREIGN KEY (PRODUCER_USERID_C) REFERENCES PRODUCER_KEY (PRODUCER_USERID_C)"
# The seven dbo tables with their types, keys and foreign keys, in the order they load. The source
# declares no other key, so the three joins it leaves out are rows of the dictionary.
TABLES = {
    "PRODUCER_IND": f"""PRODUCER_IND_ID INTEGER PRIMARY KEY, {AUDIT}, PRODUCER_SHORT_NAME VARCHAR(20),
    PRODUCER_DESC VARCHAR(100)""",
    "PRODUCER_KEY": f"""PRODUCER_KEY_ID BIGINT NOT NULL, {AUDIT}, PRODUCER_USERID_C VARCHAR(50) NOT NULL PRIMARY KEY,
    PRODUCER_IND_ID INT NOT NULL""",
    "RegEd_LOA_Codes_Licenses": """ID INTEGER PRIMARY KEY, State VARCHAR(5), ProductLine VARCHAR(50),
    RegEd_LOA_Codes VARCHAR(50), RegEd_Line_Of_Authority VARCHAR(200), Producer_Type VARCHAR(20)""",
    "PRODUCER_LICENSES": f"""PRODUCER_LICENSES_ID BIGINT NOT NULL, {AUDIT}, PRODUCER_USERID_C VARCHAR(50) NOT NULL,
    AGENT_AGENCY_LIC_ID_C BIGINT NOT NULL, LIC_JURIS_ID_C VARCHAR(2), LICENSE_TYPE_C VARCHAR(50),
    LICENSE_NO_C VARCHAR(50), RESI_JURIS_I VARCHAR(1), TRAN_EFT_DATE_D DATE, LIC_STATUS_C INT, RENEWAL_DATE_D DATE,
    ORG_LIC_EFF_DATE_D DATE, CE_RENEWAL_DATE_D DATE, TRAN_REQ_DATE_D DATE, LIC_TERM_DATE_D DATE,
    LIC_NOTES VARCHAR(400), END_Z DATE, HOME_STATE_C CHAR(1), DO_NOT_RENEW_I CHAR(1),
    PRIMARY KEY (PRODUCER_USERID_C, AGENT_AGENCY_LIC_ID_C), {PRODUCER}""",
    "PRODUCER_LOA": f"""PRODUCER_LOA_ID BIGINT NOT NULL, {AUDIT}, AGENT_AGENCY_LIC_ID_C BIGINT,
    AGENT_AGENCY_APPOINTMENT_ID_C BIGINT, PROMPT_BUS_CODE VARCHAR(30), END_DATE DATE""",
    "AGENCY_CONTRACTS": f"""AGENCY_CONTRACTING_ID BIGINT NOT NULL, {AUDIT}, PRODUCER_USERID_C VARCHAR(50) NOT NULL,
    AGENCY_CONTRACT_ID VARCHAR(100) NOT NULL, CONTRACT_TYPE VARCHAR(100), FIRM_CONTRACT_STATUS VARCHAR(100),
    {CONTRACT}, CONTRACT_TYPE_CUST2 VARCHAR(50), {PRODUCER}""",
    "AGENT_CONTRACTS": f"""AGENT_CONTRACTS_ID BIGINT NOT NULL, {AUDIT}, PRODUCER_USERID_C VARCHAR(50) NOT NULL,
    AGENCY_INTERNAL_CODE_C VARCHAR(30), AGENCY_CONTRACT_ID VARCHAR(100), INDIVIDUAL_CONTRACT_ID VARCHAR(100),
    INDIVIDUAL_CONTRACT_STATUS VARCHAR(100), TYPE VARCHAR(100), PRINCIPAL_YN CHAR(3), TITLE_C VARCHAR(50),
    {CONTRACT}, CONTRACT_TYPE VARCHAR(50), CONTRACT_COMMENTS TEXT, {PRODUCER}""",
}


def prepare(directory: Path) -> Path:
    """The seven tables with the rows of the baseline, made once in `directory`."""
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "producer-licensing.sqlite"
    with sqlite3.connect(path) as db:
        db.execute("BEGIN IMMEDIATE")
        if db.execute("SELECT count(*) FROM sqlite_master WHERE type='table'").fetchone()[0]:
            return path
        for table, columns in TABLES.items():
            db.execute(f"CREATE TABLE [{table}] ({columns})")
            with (HERE / "baseline" / f"{table}.csv").open(encoding="utf-8", newline="") as file:
                rows = csv.reader(file)
                named = next(rows)
                # The database numbers a row itself in the one column the file leaves out, as SQL Server does.
                numbered = [row[1] for row in db.execute(f"PRAGMA table_info([{table}])") if row[1] not in named]
                db.executemany(
                    f"INSERT INTO [{table}] ({', '.join(f'[{name}]' for name in numbered + named)}) "
                    f"VALUES ({', '.join('?' for _ in numbered + named)})",
                    ([number] * len(numbered) + [None if cell == r"\N" else cell for cell in row]
                     for number, row in enumerate(rows, 1)))
    return path


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--directory", type=Path, help="Keep the tables and the catalog here.")
    parser.add_argument("--port", type=int, default=8000)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="dictionary-demo-") as temporary:
        directory = (args.directory or Path(temporary)).resolve()
        source = prepare(directory)
        os.environ.update(CATALOG_HOME=str(directory), CATALOG_DATA_DIR=str(directory / "catalog"),
                          CATALOG_PROFILE="local", CATALOG_SOURCE="sqlite", CATALOG_SQLITE_PATH=str(source))
        print(f"Start from a data dictionary: http://127.0.0.1:{args.port}/#/dictionary", flush=True)
        print(f"The file to choose there: {DICTIONARY}", flush=True)
        uvicorn.run("catalog_api.app:app", host="127.0.0.1", port=args.port)


if __name__ == "__main__":
    main()
