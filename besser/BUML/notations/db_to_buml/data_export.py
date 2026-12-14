"""The data of an imported database, ready to load into the application BESSER generates.

The generated schema is made in a scratch SQLite database, the rows go into it, and the result is delivered as
a ready SQLite file (``seed.db``) or as ``INSERT`` statements for MySQL or PostgreSQL (``seed.sql``). The user loads
the file when hosting the application; nothing of the data is kept anywhere else.

Rows come from a live database (:func:`besser.BUML.notations.db_to_buml.data_migration.migrate_data`: tables and
columns are matched by name, ignoring case) or from the ``INSERT`` statements of a ``.sql`` dump. What does not carry
over is a ``warnings`` entry, never a silent drop.
"""

from __future__ import annotations

__all__ = ["DataExport", "MAX_EXPORT_BYTES", "TARGET_DIALECTS", "export_data"]

import logging
import os
import sqlite3
import tempfile
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from sqlalchemy import Integer, MetaData, create_engine, func, insert, select
from sqlalchemy.dialects import mysql, postgresql
from sqlalchemy.exc import CompileError
from sqlglot import exp, parse
from sqlglot.errors import SqlglotError

from besser.BUML.notations.db_to_buml.data_migration import migrate_data
from besser.BUML.notations.db_to_buml.extractors.ddl import DDL_DIALECTS

logger = logging.getLogger(__name__)

TARGET_DIALECTS = ("sqlite", "mysql", "postgresql")
# The seed travels inside the generated ZIP, so it is bounded like it; a bigger database is loaded another way.
MAX_EXPORT_BYTES = 50_000_000
# How many failed statements are named; the rest are counted.
MAX_NAMED_FAILURES = 5
STATEMENT_TEXT_CHARS = 80
_DIALECT_OBJECTS = {"mysql": mysql.dialect(), "postgresql": postgresql.dialect()}


@dataclass
class DataExport:
    """The seed file (``file_name``, ``content``), rows per table and what did not carry over."""
    file_name: str
    content: bytes
    rows: Dict[str, int] = field(default_factory=dict)
    warnings: List[str] = field(default_factory=list)


def export_data(schema_sql: str, target_dialect: str, *, live_url: Optional[str] = None,
                dump: Optional[str] = None, dump_dialect: str = "mysql") -> DataExport:
    """The data of ``live_url`` (or of the ``INSERT`` statements of ``dump``) as a seed for ``schema_sql``.

    Args:
        schema_sql: SQLite DDL of the generated schema (what the SQL generator writes for ``sqlite``).
        target_dialect: ``sqlite`` for a ready database file, ``mysql`` or ``postgresql`` for ``INSERT`` statements.
        live_url: A database to read, or
        dump: the SQL text whose ``INSERT`` statements are read; exactly one of the two.
        dump_dialect: Dialect of ``dump``.

    Raises:
        ValueError: On a bad dialect, source or URL, or when the seed is bigger than :data:`MAX_EXPORT_BYTES`.
    """
    if target_dialect not in TARGET_DIALECTS:
        raise ValueError(f"Unknown target dialect {target_dialect!r}: expected one of {list(TARGET_DIALECTS)}.")
    if (live_url is None) == (dump is None):
        raise ValueError("Give either a live database or a dump with the data, not both.")
    with tempfile.TemporaryDirectory(prefix="besser_data_") as scratch:
        path = os.path.join(scratch, "seed.db")
        connection = sqlite3.connect(path)
        try:
            connection.executescript(schema_sql)
            connection.commit()
            warnings: List[str] = []
            if live_url is not None:
                connection.close()
                report = migrate_data(live_url, path)
                if report.error:
                    raise ValueError(report.error)
                warnings.extend(report.warnings)
            else:
                warnings.extend(_load_inserts(connection, dump or "", dump_dialect))
                connection.commit()
        finally:
            connection.close()
        rows = _row_counts(path)
        if target_dialect == "sqlite":
            with open(path, "rb") as handle:
                content = handle.read()
            name = "seed.db"
        else:
            content, skipped = _insert_statements(path, target_dialect)
            warnings.extend(skipped)
            name = "seed.sql"
    if len(content) > MAX_EXPORT_BYTES:
        raise ValueError(f"The data is bigger than {MAX_EXPORT_BYTES // 1_000_000} MB: it cannot go into the ZIP. "
                         "Copy it into the database directly instead.")
    return DataExport(name, content, rows, warnings)


def _load_inserts(connection: sqlite3.Connection, dump: str, dialect: str) -> List[str]:
    """Run the ``INSERT`` statements of a dump (read in its dialect, written for SQLite); the failures as warnings."""
    read = DDL_DIALECTS.get(dialect.lower())
    if read is None:
        raise ValueError(f"Unknown SQL dialect {dialect!r}: expected one of {sorted(set(DDL_DIALECTS))}.")
    try:
        statements = parse(dump, read=read)
    except SqlglotError as exc:
        raise ValueError(f"The data file could not be read: {str(exc)[:200]}") from exc
    failed: List[str] = []
    total = 0
    for statement in statements:
        if not isinstance(statement, exp.Insert):
            continue
        total += 1
        try:
            connection.execute(statement.sql(dialect="sqlite"))
        except sqlite3.Error as exc:
            failed.append(f"{statement.sql(dialect='sqlite')[:STATEMENT_TEXT_CHARS]}...: {exc}")
    warnings = [f"INSERT not loaded: {message}" for message in failed[:MAX_NAMED_FAILURES]]
    if len(failed) > MAX_NAMED_FAILURES:
        warnings.append(f"{len(failed) - MAX_NAMED_FAILURES} more INSERT statements were not loaded.")
    if total == 0:
        warnings.append("The data file holds no INSERT statements.")
    return warnings


def _row_counts(path: str) -> Dict[str, int]:
    engine = create_engine(f"sqlite:///{path}")
    try:
        metadata = MetaData()
        metadata.reflect(engine)
        with engine.connect() as connection:
            return {t.name: connection.execute(select(func.count()).select_from(t)).scalar_one()
                    for t in metadata.sorted_tables}
    finally:
        engine.dispose()


def _insert_statements(path: str, target_dialect: str):
    """The rows of the scratch database as ``INSERT`` statements of ``target_dialect`` (parents first)."""
    dialect = _DIALECT_OBJECTS[target_dialect]
    engine = create_engine(f"sqlite:///{path}")
    lines: List[str] = []
    skipped: List[str] = []
    try:
        metadata = MetaData()
        metadata.reflect(engine)
        with engine.connect() as connection:
            for table in metadata.sorted_tables:
                for row in connection.execute(select(table)).mappings():
                    try:
                        statement = insert(table).values(dict(row))
                        lines.append(str(statement.compile(dialect=dialect, compile_kwargs={"literal_binds": True})) + ";")
                    except (CompileError, NotImplementedError):
                        skipped.append(f"A row of {table.name} holds a value this dialect cannot write as text: skipped.")
            if target_dialect == "postgresql":
                lines.extend(_sequence_resets(metadata))
    finally:
        engine.dispose()
    return ("\n".join(lines) + "\n").encode("utf-8"), skipped[:MAX_NAMED_FAILURES]


def _sequence_resets(metadata: MetaData) -> List[str]:
    """After explicit ids, PostgreSQL's sequences must move past them, or the next insert collides."""
    resets = []
    for table in metadata.sorted_tables:
        keys = list(table.primary_key.columns)
        if len(keys) == 1 and isinstance(keys[0].type, Integer):
            resets.append(f"SELECT setval(pg_get_serial_sequence('\"{table.name}\"', '{keys[0].name}'), "
                          f"COALESCE(MAX(\"{keys[0].name}\"), 1), MAX(\"{keys[0].name}\") IS NOT NULL) "
                          f"FROM \"{table.name}\";")
    return resets

