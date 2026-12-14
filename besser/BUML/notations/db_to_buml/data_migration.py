"""Copy the rows of one live database into another whose schema BESSER generated (one-off, not a sync).

Typical use: a MySQL database was imported (:func:`read_live`), the model was reviewed, a schema was generated
for the new database (PostgreSQL, SQLite, ...), and now the data moves across. Source and target are read through
SQLAlchemy reflection, so no model is needed: a table and a column are matched by name, ignoring case.

Rules:

* **Warn, do not reject.** What cannot be carried over exactly is carried over as well as it can be and counted in
  :attr:`MigrationReport.warnings`: a column the target lacks (its data is left behind), a text cut to the target's
  length, a zero date (``0000-00-00``) that becomes NULL, a missing NOT NULL value that makes the insert fail.
* **All or nothing.** The copy is one transaction on the target; a failure rolls every table back.
* **Never into data.** A target table that already holds rows is skipped and reported, so a second run cannot
  duplicate rows.
* **Parents first.** Tables are copied in foreign-key order. A cycle is reported (the order inside it is arbitrary).
* **Verified.** The report compares the row count of each table in both databases.
* PostgreSQL sequences are moved past the copied ids, or the first new row of the deployed app would collide.

The URLs are credentials (see :mod:`besser.BUML.notations.db_to_buml.extractors.live`): they are never logged, and a
driver error is redacted before it is raised.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from typing import Dict, List, Optional

from sqlalchemy import Boolean, Date, DateTime, Integer, MetaData, String, Table, create_engine, func, select, text
from sqlalchemy.engine import URL, Connection, Engine
from sqlalchemy.exc import ArgumentError, NoSuchModuleError, SQLAlchemyError
from sqlalchemy.pool import NullPool

from besser.BUML.notations.db_to_buml.extractors.live import _as_url, _open_read_only, public_uri
from besser.utilities.secret_redaction import redact_text

__all__ = ["migrate_data", "MigrationReport", "TableCopy"]

logger = logging.getLogger(__name__)

# Rows read and written per round trip: keeps memory flat on a large table.
BATCH_SIZE = 1000
# MySQL's value for a date it could not store; PostgreSQL and SQLite refuse it.
ZERO_DATE_PREFIX = "0000-00-00"


@dataclass
class TableCopy:
    """What happened to one table."""
    table: str
    rows_source: int = 0
    rows_copied: int = 0
    rows_target: int = 0
    skipped: Optional[str] = None  # why nothing was copied, if so


@dataclass
class MigrationReport:
    """The outcome of :func:`migrate_data`."""
    tables: List[TableCopy] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    error: Optional[str] = None  # set when the copy was rolled back

    @property
    def ok(self) -> bool:
        """True when nothing failed and every copied table has as many rows in the target as in the source."""
        return self.error is None and all(t.skipped is None and t.rows_source == t.rows_target for t in self.tables)


def _engine(source: "str | os.PathLike[str]", *, read_only: bool) -> tuple[Engine, str, list]:
    try:
        parsed: URL = _as_url(source)
    except ArgumentError:
        raise ValueError("Not a database URL: expected dialect+driver://user:password@host/database.") from None
    secrets = [parsed.password] if parsed.password else []
    try:
        engine = create_engine(_open_read_only(parsed) if read_only else parsed, poolclass=NullPool)
    except (NoSuchModuleError, ModuleNotFoundError) as exc:
        message, _ = redact_text(str(exc), env_style=False, secrets=secrets)
        raise ValueError(f"No driver for {public_uri(parsed)} ({message}).") from None
    return engine, public_uri(parsed), secrets


def _reflect(engine: Engine, uri: str, secrets: list) -> MetaData:
    metadata = MetaData()
    try:
        metadata.reflect(bind=engine)
    except SQLAlchemyError as exc:
        message, _ = redact_text(str(exc), env_style=False, secrets=secrets)
        raise ValueError(f"Could not read the tables of {uri}: {message}") from None
    return metadata


def _coerce(value, column, counters: Dict[str, int]):
    """``value`` as the target ``column`` takes it; what had to change is counted in ``counters``."""
    if value is None:
        return None
    kind = column.type
    if isinstance(kind, Boolean) and not isinstance(value, bool):
        return bool(value)
    if isinstance(kind, (Date, DateTime)) and isinstance(value, str) and value.startswith(ZERO_DATE_PREFIX):
        counters["zero_dates"] = counters.get("zero_dates", 0) + 1
        return None
    length = getattr(kind, "length", None) if isinstance(kind, String) else None
    if length and isinstance(value, str) and len(value) > length:
        counters["truncated"] = counters.get("truncated", 0) + 1
        return value[:length]
    return value


def _count(connection: Connection, table: Table) -> int:
    return connection.execute(select(func.count()).select_from(table)).scalar_one()


def _reset_sequences(connection: Connection, tables: List[Table]) -> None:
    """PostgreSQL: move each serial column's sequence past the largest copied id."""
    preparer = connection.dialect.identifier_preparer
    for table in tables:
        keys = list(table.primary_key.columns)
        if len(keys) != 1 or not isinstance(keys[0].type, Integer):
            continue
        name = f"{preparer.quote(table.name)}"
        column = preparer.quote(keys[0].name)
        connection.execute(text(
            f"SELECT setval(pg_get_serial_sequence('{name}', '{keys[0].name}'), "
            f"COALESCE(MAX({column}), 1), MAX({column}) IS NOT NULL) FROM {name}"
        ))


def migrate_data(source: "str | os.PathLike[str]", target: "str | os.PathLike[str]",
                 *, batch_size: int = BATCH_SIZE) -> MigrationReport:
    """Copy every table that exists in both ``source`` and ``target`` from the first to the second.

    Args:
        source: URL (or SQLite path, or ``env:NAME``) of the database to read. Opened read-only when SQLite.
        target: URL of the database whose schema BESSER generated. Its tables must exist and be empty.
        batch_size: Rows per read and write.

    Returns:
        The report: per-table counts, every warning, and ``error`` when the copy was rolled back.

    Raises:
        ValueError: If a URL is malformed, a driver is missing or a database cannot be read. The message holds
            no credential.
    """
    source_engine, source_uri, source_secrets = _engine(source, read_only=True)
    target_engine, target_uri, target_secrets = _engine(target, read_only=False)
    report = MigrationReport()
    try:
        source_meta = _reflect(source_engine, source_uri, source_secrets)
        target_meta = _reflect(target_engine, target_uri, target_secrets)
        by_name = {t.name.lower(): t for t in source_meta.tables.values()}
        ordered = list(target_meta.sorted_tables)  # parents before children
        cyclic = {t.name for t in target_meta.tables.values()} - {t.name for t in ordered}
        for name in sorted(cyclic):
            report.warnings.append(f"Table {name} is in a foreign-key cycle: it is not copied.")
        for name in sorted(set(by_name) - {t.name.lower() for t in target_meta.tables.values()}):
            report.warnings.append(f"Table {by_name[name].name} is not in the target: its rows are left behind.")
        try:
            with source_engine.connect() as read, target_engine.begin() as write:
                copied: List[Table] = []
                for table in ordered:
                    origin = by_name.get(table.name.lower())
                    if origin is None:
                        continue
                    result = _copy_table(read, write, origin, table, batch_size, report)
                    report.tables.append(result)
                    if result.skipped is None:
                        copied.append(table)
                if write.dialect.name == "postgresql":
                    _reset_sequences(write, copied)
                for result, table in ((r, t) for r in report.tables for t in ordered if t.name == r.table):
                    if result.skipped is None:
                        result.rows_target = _count(write, table)
                        if result.rows_target != result.rows_source:
                            report.warnings.append(
                                f"Table {result.table}: {result.rows_source} rows read, {result.rows_target} in the target.")
        except SQLAlchemyError as exc:
            message, _ = redact_text(str(exc), env_style=False, secrets=source_secrets + target_secrets)
            logger.warning("Data migration from %s to %s was rolled back: %s", source_uri, target_uri, message)
            report.error = f"Rolled back, nothing was copied: {message}"
    finally:
        source_engine.dispose()
        target_engine.dispose()
    return report


def _copy_table(read: Connection, write: Connection, origin: Table, table: Table, batch_size: int,
                report: MigrationReport) -> TableCopy:
    result = TableCopy(table.name, rows_source=_count(read, origin))
    existing = _count(write, table)
    if existing:
        result.skipped = f"the target already holds {existing} rows"
        report.warnings.append(f"Table {table.name} skipped: {result.skipped}.")
        return result
    target_columns = {c.name.lower(): c for c in table.columns}
    shared = [(c, target_columns[c.name.lower()]) for c in origin.columns if c.name.lower() in target_columns]
    for column in origin.columns:
        if column.name.lower() not in target_columns:
            report.warnings.append(f"Column {table.name}.{column.name} is not in the target: its data is left behind.")
    source_names = {c.name.lower() for c in origin.columns}
    for column in table.columns:
        if column.name.lower() not in source_names and not column.nullable and column.default is None \
                and column.server_default is None and not column.autoincrement:
            report.warnings.append(
                f"Column {table.name}.{column.name} is NOT NULL and has no source: the insert may fail.")
    counters: Dict[str, int] = {}
    rows = read.execution_options(stream_results=True).execute(select(*[s for s, _ in shared]))
    for chunk in rows.partitions(batch_size):
        batch = [{t.name: _coerce(value, t, counters) for (_, t), value in zip(shared, row)} for row in chunk]
        write.execute(table.insert(), batch)
        result.rows_copied += len(batch)
    if counters.get("zero_dates"):
        report.warnings.append(f"Table {table.name}: {counters['zero_dates']} zero dates became NULL.")
    if counters.get("truncated"):
        report.warnings.append(f"Table {table.name}: {counters['truncated']} texts were cut to the target's length.")
    return result
