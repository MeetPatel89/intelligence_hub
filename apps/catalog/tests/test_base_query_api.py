"""Creating a base query from a SELECT: read its output columns, propose fields, save, then query it with filters."""

from fastapi.testclient import TestClient

from catalog_api.app import app
from ihub_semantic import config

DEV = {"X-User": "j.doe", "X-Role": "developer"}
VIEWER = {"X-User": "v.lee", "X-Role": "viewer"}
SQL = """SELECT l.AGENT_AGENCY_LIC_ID_C AS license_id, l.LIC_JURIS_ID_C AS state,
       CASE WHEN k.PRODUCER_IND_ID = '1001' THEN 'Individual' ELSE 'Agency' END AS producer_type,
       c.PROMPT_BUS_CODE, c.LOA_ID
FROM PRODUCER_LICENSES l
JOIN PRODUCER_KEY k ON l.PRODUCER_USERID_C = k.PRODUCER_USERID_C
JOIN PRODUCER_LOA c ON l.AGENT_AGENCY_LIC_ID_C = c.AGENT_AGENCY_LIC_ID_C"""


def columns(client, sql, **extra):
    response = client.post("/api/base_query/columns", json={"sql": sql, "dialect": "sqlite", **extra}, headers=DEV)
    assert response.status_code == 200, response.text
    return response.json()


def test_output_columns_become_proposed_fields():
    with TestClient(app) as client:
        draft = columns(client, SQL)
        assert draft["checked"] and draft["problems"] == []
        fields = {c["column"]: c["field"] for c in draft["columns"]}
        assert list(fields) == ["license_id", "state", "producer_type", "PROMPT_BUS_CODE", "LOA_ID"]
        assert fields["PROMPT_BUS_CODE"] == {"name": "prompt_bus_code", "label": "Prompt bus code",
                                             "expression": {"sql": "PROMPT_BUS_CODE"}, "datatype": "String"}
        assert fields["LOA_ID"]["datatype"] == "Integer"
        loa = next(c for c in draft["columns"] if c["column"] == "LOA_ID")
        assert len(loa["samples"]) == 3 and loa["unique_in_sample"] is False  # LOA rows repeat per producer key
        assert client.post("/api/base_query/columns", json={"sql": SQL}, headers=VIEWER).status_code == 403


def test_what_stops_a_select_being_a_base_query_is_reported():
    with TestClient(app) as client:
        unnamed = columns(client, "SELECT LIC_JURIS_ID_C, COUNT(*) FROM PRODUCER_LICENSES GROUP BY LIC_JURIS_ID_C")
        assert any("Output column 2 (COUNT(*)) needs a name" in p for p in unnamed["problems"])
        assert not unnamed["checked"]
        ordered = columns(client, "SELECT LIC_JURIS_ID_C AS state FROM PRODUCER_LICENSES ORDER BY 1")
        assert any("ORDER BY" in p for p in ordered["problems"])
        twice = columns(client, "SELECT LIC_STATUS AS s, LIC_JURIS_ID_C AS S FROM PRODUCER_LICENSES")
        assert any("Two output columns are called S" in p for p in twice["problems"])
        failing = columns(client, "SELECT NOPE AS x FROM PRODUCER_LICENSES")
        assert any("source rejected" in p for p in failing["problems"])
        star = columns(client, "SELECT * FROM PRODUCER_KEY")
        assert [c["column"] for c in star["columns"]] == ["PRODUCER_USERID_C", "PRODUCER_IND_ID"]
        assert client.post("/api/base_query/columns", json={"sql": "DELETE FROM PRODUCER_KEY", "dialect": "sqlite"},
                           headers=DEV).status_code == 400


def test_verified_query_parameters_take_their_reviewed_values():
    with TestClient(app) as client:
        placeholder = columns(client, "SELECT LICENSE_NUMBER AS n FROM PRODUCER_LICENSES WHERE LIC_JURIS_ID_C = :state")
        assert any("no parameters" in p for p in placeholder["problems"])
        draft = columns(client, "SELECT LICENSE_NUMBER AS n FROM PRODUCER_LICENSES WHERE LIC_JURIS_ID_C = :state",
                        parameters=[{"name": "state", "datatype": "String", "default": "GA"}])
        assert draft["problems"] == [] and draft["sql"].endswith("LIC_JURIS_ID_C = 'GA'")
        assert "state = 'GA'" in draft["notes"][0]


def test_a_saved_base_query_validates_and_answers_filtered_rows_queries():
    with TestClient(app) as client:
        draft = columns(client, SQL)
        fields = [c["field"] for c in draft["columns"]]
        body = {"name": "license_lines", "domain": "producer_licensing", "label": "License lines of authority",
                "row_meaning": "One line of authority on a license", "connection": config.CONNECTION,
                "source": draft["sql"], "dialect": "sqlite", "primary_key": [], "fields": fields}
        saved = client.post("/api/edit", json={"kind": "base_query", "element_id": "license_lines", "after": body},
                            headers=DEV)
        assert saved.status_code == 200, saved.text
        cs = saved.json()["change_set_id"]
        issues = client.get("/api/validate", params={"cs": cs}, headers=DEV).json()
        assert not [i for i in issues if i["element"].startswith("base_query:license_lines")
                    and i["level"] == "error"]
        answer = client.post("/api/ask", json={"cs_id": cs, "query": {
            "type": "rows", "dataset": "license_lines", "count": {"group_by": ["state"]},
            "filters": [{"field": "producer_type", "op": "eq", "values": ["Individual"]}]}}, headers=DEV).json()
        assert "error" not in answer, answer
        assert answer["rows"] and all(row[-1] > 0 for row in answer["rows"])
