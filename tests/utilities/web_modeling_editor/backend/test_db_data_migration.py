"""POST /besser_api/reverse/migrate-data: the rows of a live database copied into a generated one."""

from besser.utilities.web_modeling_editor.backend.settings import get_settings

URL = "/besser_api/reverse/migrate-data"
SOURCE = "mysql+pymysql://u:secret@db.example/shop"
TARGET = "postgresql+psycopg2://u:hunter2@db.example/shop"


def test_it_is_refused_unless_the_server_allows_live_databases(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "db_import_allow_live", False)
    response = client.post(URL, json={"source": SOURCE, "target": TARGET})
    assert response.status_code == 400 and "BESSER_DB_IMPORT_ALLOW_LIVE" in response.text
    assert "secret" not in response.text and "hunter2" not in response.text


def test_it_never_reads_or_writes_a_file_or_an_environment_variable_of_the_server(client, monkeypatch, tmp_path):
    monkeypatch.setattr(get_settings(), "db_import_allow_live", True)
    for bad in (str(tmp_path / "x.db"), f"sqlite:///{tmp_path / 'x.db'}", "env:HOME"):
        for body in ({"source": bad, "target": TARGET}, {"source": SOURCE, "target": bad}):
            response = client.post(URL, json=body)
            assert response.status_code == 400 and "URL of a database server" in response.text, body


def test_a_failed_connection_does_not_echo_either_url(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "db_import_allow_live", True)
    response = client.post(URL, json={"source": "mysql+pymysql://u:secret@127.0.0.1:1/shop",
                                      "target": "mysql+pymysql://u:hunter2@127.0.0.1:1/shop"})
    assert response.status_code == 400
    assert "secret" not in response.text and "hunter2" not in response.text


def test_the_report_is_returned_as_the_response(client, monkeypatch):
    from besser.BUML.notations.db_to_buml.data_migration import MigrationReport, TableCopy
    monkeypatch.setattr(get_settings(), "db_import_allow_live", True)
    report = MigrationReport(tables=[TableCopy("author", 3, 3, 3)], warnings=["Column book.x is left behind."])
    monkeypatch.setattr(
        "besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_data_migration.migrate_data",
        lambda source, target: report)
    body = client.post(URL, json={"source": SOURCE, "target": TARGET}).json()
    assert body == {"ok": True, "warnings": ["Column book.x is left behind."], "error": None,
                    "tables": [{"table": "author", "rowsSource": 3, "rowsCopied": 3, "rowsTarget": 3, "skipped": None}]}


def test_the_editor_can_ask_whether_live_databases_are_allowed(client, monkeypatch):
    for allowed in (True, False):
        monkeypatch.setattr(get_settings(), "db_import_allow_live", allowed)
        assert client.get("/besser_api/reverse/capabilities").json() == {"liveDatabase": allowed}


EXPORT_URL = "/besser_api/reverse/export-data"
SCHEMA = "CREATE TABLE author (id INT NOT NULL, name VARCHAR(50), PRIMARY KEY (id));"
DATA = "INSERT INTO author (id, name) VALUES (1, 'Ada'), (2, 'Alan');"


def _diagram(client):
    return client.post("/besser_api/reverse/db-to-domain-model", json={"kind": "ddl", "source": SCHEMA}).json()["model"]


def test_a_dump_s_data_comes_back_as_a_zip_with_a_seed_and_a_readme(client):
    import io
    import zipfile
    response = client.post(EXPORT_URL, json={"kind": "ddl", "source": DATA, "diagram": _diagram(client),
                                             "targetDialect": "mysql"})
    assert response.status_code == 200 and response.headers["X-Data-Warnings"] == "0"
    archive = zipfile.ZipFile(io.BytesIO(response.content))
    assert sorted(archive.namelist()) == ["data/README.txt", "data/seed.sql"]
    assert "'Ada'" in archive.read("data/seed.sql").decode()


def test_the_export_of_a_live_source_follows_the_same_rules_as_the_copy(client, monkeypatch):
    monkeypatch.setattr(get_settings(), "db_import_allow_live", False)
    body = {"kind": "live", "source": SOURCE, "diagram": _diagram(client)}
    response = client.post(EXPORT_URL, json=body)
    assert response.status_code == 400 and "secret" not in response.text
    monkeypatch.setattr(get_settings(), "db_import_allow_live", True)
    response = client.post(EXPORT_URL, json={**body, "source": "sqlite:///x.db"})
    assert response.status_code == 400 and "URL of a database server" in response.text
