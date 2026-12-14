"""A web app built on a class diagram recovered from a database stays traceable to the database tables.

The chain is: table (recovery trace) -> class (same element id) -> backend lines, and GUI table -> frontend page.
"""
import json
import pytest

from tests.utilities.web_modeling_editor.backend.test_db_import import SHOP, URL

TRACED_PROJECT = "/besser_api/traceability/generate-output-from-project"


@pytest.fixture(autouse=True)
def _isolate_cwd(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)


def _page(node):
    columns = [{"columnType": "field", "field": a["name"], "label": a["name"]} for a in node["data"]["attributes"]]
    table = {"type": "table", "attributes": {
        "id": f"table-{node['id']}", "chart-title": node["data"]["name"], "data-source": node["id"],
        "columns": json.dumps(columns), "action-buttons": "true"}}
    return {"id": f"page-{node['id']}", "name": node["data"]["name"],
            "frames": [{"component": {"type": "wrapper", "components": [{"tagName": "main", "components": [table]}]}}]}


def test_the_web_app_of_a_recovered_diagram_traces_back_to_the_tables(client):
    imported = client.post(URL, json={"kind": "ddl", "source": SHOP, "modelName": "shop"}).json()
    classes = [n for n in imported["model"]["nodes"]
               if n["type"] == "class" and not n["data"].get("stereotype")]
    project = {
        "id": "p1", "type": "Project", "name": "Shop", "createdAt": "2026-01-01T00:00:00Z",
        "currentDiagramType": "GUINoCodeDiagram",
        "diagrams": {
            "ClassDiagram": [{"id": "class-1", "title": "Shop", "model": imported["model"], "references": {}}],
            "GUINoCodeDiagram": [{"id": "gui-1", "title": "GUI", "references": {"ClassDiagram": "class-1"},
                                  "model": {"pages": [_page(n) for n in classes], "styles": []}}],
        },
        "settings": {"generator": "web_app", "config": {}},
    }
    response = client.post(TRACED_PROJECT, json={**project, "actorName": "t"})
    assert response.status_code == 200, response.text
    trace = response.json()["trace"]
    artifacts = {a["id"]: a for a in trace["artifacts"]}

    customer = next(n for n in classes if n["data"]["name"] == "customer")
    assert customer["id"] == "db:table:customer"  # the id the recovery trace's table link points at
    recovery = {a["id"]: a for a in imported["trace"]["artifacts"]}
    recovered_targets = {recovery[link["targetId"]].get("elementId") for link in imported["trace"]["traceLinks"]}
    assert customer["id"] in recovered_targets


    backend_files = {artifacts[link["targetId"]].get("path") for link in trace["traceLinks"]
                     if artifacts[link["sourceId"]].get("elementId") == customer["id"]}
    assert "backend/sql_alchemy.py" in backend_files
    gui_files = {artifacts[link["targetId"]].get("path") for link in trace["traceLinks"]
                 if artifacts[link["sourceId"]].get("elementId", "").startswith("table-")}
    assert "frontend/src/pages/Customer.tsx" in gui_files
