"""The data of an import, as a seed for the generated schema."""

import sqlite3

import pytest

from besser.BUML.notations.db_to_buml.data_export import export_data

SCHEMA = """
CREATE TABLE author (id INTEGER PRIMARY KEY AUTOINCREMENT, name TEXT NOT NULL);
CREATE TABLE book (id INTEGER PRIMARY KEY AUTOINCREMENT, title TEXT NOT NULL, author_id INTEGER REFERENCES author(id));
"""
DUMP = """
INSERT INTO `Author` (name) VALUES ('Ada'), ('Alan');
INSERT INTO book (title, author_id) VALUES ('Notes', 1), ('Machines', 2);
INSERT INTO nowhere (x) VALUES (1);
"""


def test_a_dump_becomes_a_ready_sqlite_database(tmp_path):
    seed = export_data(SCHEMA, "sqlite", dump=DUMP)
    path = tmp_path / seed.file_name
    path.write_bytes(seed.content)
    with sqlite3.connect(path) as connection:
        assert connection.execute("select title, name from book join author on author.id = author_id order by book.id"
                                  ).fetchall() == [("Notes", "Ada"), ("Machines", "Alan")]
    assert seed.rows == {"author": 2, "book": 2}
    assert seed.file_name == "seed.db"
    assert any("nowhere" in warning for warning in seed.warnings)  # the table the schema does not have is named


def test_mysql_and_postgresql_get_insert_statements_parents_first():
    mysql_seed = export_data(SCHEMA, "mysql", dump=DUMP)
    sql = mysql_seed.content.decode()
    assert mysql_seed.file_name == "seed.sql"
    assert sql.index("INTO author") < sql.index("INTO book") and "'Ada'" in sql
    assert "setval" in export_data(SCHEMA, "postgresql", dump=DUMP).content.decode()


def test_a_live_database_is_copied(tmp_path):
    source = tmp_path / "shop.db"
    with sqlite3.connect(source) as connection:
        connection.executescript(SCHEMA + "INSERT INTO author (name) VALUES ('Grace');")
    seed = export_data(SCHEMA, "mysql", live_url=str(source))
    assert "'Grace'" in seed.content.decode() and seed.rows["author"] == 1


def test_one_source_only_and_a_known_dialect():
    with pytest.raises(ValueError):
        export_data(SCHEMA, "sqlite")
    with pytest.raises(ValueError):
        export_data(SCHEMA, "oracle", dump=DUMP)
