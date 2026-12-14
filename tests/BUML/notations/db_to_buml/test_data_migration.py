"""Tests for the one-off data copy between two live databases (SQLite files, so CI needs no server)."""

import sqlite3

import pytest

from besser.BUML.notations.db_to_buml.data_migration import migrate_data

SOURCE_SCHEMA = """
CREATE TABLE author (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL, email VARCHAR(100));
CREATE TABLE book (id INTEGER PRIMARY KEY, title VARCHAR(150) NOT NULL, pages INTEGER,
                   author_id INTEGER NOT NULL REFERENCES author (id));
"""
SOURCE_DATA = """
INSERT INTO author VALUES (1, 'Ada', 'ada@x.org'), (2, 'Bob', NULL);
INSERT INTO book VALUES (10, 'Notes', 120, 1), (11, 'More notes', NULL, 2), (12, 'Third', 5, 1);
"""


def _database(path, *scripts):
    connection = sqlite3.connect(path)
    for script in scripts:
        connection.executescript(script)
    connection.commit()
    connection.close()
    return str(path)


def _rows(path, sql):
    connection = sqlite3.connect(path)
    try:
        return connection.execute(sql).fetchall()
    finally:
        connection.close()


@pytest.fixture
def source(tmp_path):
    return _database(tmp_path / "source.db", SOURCE_SCHEMA, SOURCE_DATA)


def test_copies_every_row_parents_before_children(tmp_path, source):
    # The child table is declared first in the target: the order must still come from the foreign keys.
    target = _database(tmp_path / "target.db", """
        CREATE TABLE book (id INTEGER PRIMARY KEY, title VARCHAR(150) NOT NULL, pages INTEGER,
                           author_id INTEGER NOT NULL REFERENCES author (id));
        CREATE TABLE author (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL, email VARCHAR(100));
    """)
    report = migrate_data(source, target)
    assert report.ok, report
    assert {t.table: t.rows_copied for t in report.tables} == {"author": 2, "book": 3}
    assert report.warnings == []
    assert _rows(target, "SELECT id, name, email FROM author ORDER BY id") == [(1, "Ada", "ada@x.org"), (2, "Bob", None)]
    assert _rows(target, "SELECT id, title, pages, author_id FROM book ORDER BY id")[1] == (11, "More notes", None, 2)


def test_a_missing_column_and_a_short_text_are_warnings_not_failures(tmp_path, source):
    target = _database(tmp_path / "target.db", """
        CREATE TABLE author (id INTEGER PRIMARY KEY, name VARCHAR(2) NOT NULL);
        CREATE TABLE book (id INTEGER PRIMARY KEY, title VARCHAR(150) NOT NULL, pages INTEGER,
                           author_id INTEGER NOT NULL REFERENCES author (id));
    """)
    report = migrate_data(source, target)
    assert report.ok, report
    assert any("author.email is not in the target" in w for w in report.warnings)
    assert any("2 texts were cut" in w or "texts were cut" in w for w in report.warnings)
    assert _rows(target, "SELECT name FROM author ORDER BY id") == [("Ad",), ("Bo",)]


def test_a_table_that_already_holds_rows_is_left_alone(tmp_path, source):
    target = _database(tmp_path / "target.db", SOURCE_SCHEMA, "INSERT INTO author VALUES (9, 'Old', NULL);")
    report = migrate_data(source, target)
    skipped = {t.table: t.skipped for t in report.tables}
    assert skipped["author"] and "already holds 1 rows" in skipped["author"]
    assert not report.ok
    assert _rows(target, "SELECT id FROM author") == [(9,)]


def test_a_failure_rolls_every_table_back(tmp_path, source):
    # Books must reference an author, but this target has a stricter column the source rows violate.
    target = _database(tmp_path / "target.db", """
        CREATE TABLE author (id INTEGER PRIMARY KEY, name VARCHAR(100) NOT NULL, email VARCHAR(100));
        CREATE TABLE book (id INTEGER PRIMARY KEY, title VARCHAR(150) NOT NULL, pages INTEGER NOT NULL,
                           author_id INTEGER NOT NULL REFERENCES author (id));
    """)
    report = migrate_data(source, target)
    assert report.error and "Rolled back" in report.error
    assert not report.ok
    assert _rows(target, "SELECT COUNT(*) FROM author") == [(0,)]  # the parent copied first is undone too


def test_a_source_table_missing_from_the_target_is_reported(tmp_path, source):
    target = _database(tmp_path / "target.db", "CREATE TABLE author (id INTEGER PRIMARY KEY, name TEXT NOT NULL, email TEXT);")
    report = migrate_data(source, target)
    assert any("Table book is not in the target" in w for w in report.warnings)
    assert [t.table for t in report.tables] == ["author"]


def test_a_bad_url_does_not_echo_a_password():
    with pytest.raises(ValueError) as error:
        migrate_data("mysql+nodriver://root:s3cret@localhost/db", "x.db")
    assert "s3cret" not in str(error.value)
