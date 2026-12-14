"""Check that every difference between a source schema and the schema regenerated from its model is a deviation.

The rule of the reverse engineering: what is not listed as a :class:`~.mapping.Deviation` is identical in the
regenerated schema. :func:`check_fidelity` compares two snapshots (the source and the one read back from
the regenerated database) and pairs each difference with the deviation that explains it. A difference with
no deviation is a defect of the mapping, or a generator behaviour it does not record yet.

It compares snapshots only, so it imports no generator: the caller regenerates and reads the result.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Dict, List, Optional, Sequence, Tuple

from besser.BUML.notations.db_to_buml.mapping import Deviation, DeviationKind
from besser.BUML.notations.db_to_buml.snapshot import (
    ColumnInfo, ForeignKeyInfo, SchemaSnapshot, TableInfo,
)

__all__ = ["Difference", "check_fidelity", "unexplained"]

# A difference in the columns, keys or constraints of a table that these deviations explain.
_STRUCTURAL = frozenset({
    DeviationKind.GENERATED_NAME, DeviationKind.COMPOSITE_KEY, DeviationKind.RENAMED,
    DeviationKind.NO_PRIMARY_KEY, DeviationKind.FK_SKIPPED, DeviationKind.FK_TARGET,
})
_TYPE_DEVIATIONS = frozenset({DeviationKind.TYPE_DETAIL, DeviationKind.TYPE_FALLBACK})
_NO_ACTION = (None, "NO ACTION", "RESTRICT")
# Spellings of one type, so that INT and INTEGER (or MySQL's BOOLEAN and TINYINT(1)) are not a difference.
_TYPE_SPELLINGS = {"int": "integer", "tinyint(1)": "boolean", "bool": "boolean"}


@dataclass(frozen=True)
class Difference:
    """One difference between the source and the regenerated schema.

    Attributes:
        kind: What differs (``column_missing``, ``type_changed``, ``index_missing``, …).
        table: The source table it belongs to (the regenerated name when the table is not in the source).
        object: The item, in the form of :attr:`SourceRef.object` (``customer.email``).
        detail: The two sides, for the report.
        deviation: The deviation that explains it, None when nothing does.
    """
    kind: str
    table: str
    object: str
    detail: str
    deviation: Optional[Deviation] = None


def unexplained(differences: Sequence[Difference]) -> List[Difference]:
    """The differences no deviation explains."""
    return [difference for difference in differences if difference.deviation is None]


def check_fidelity(source: SchemaSnapshot, regenerated: SchemaSnapshot, deviations: Sequence[Deviation]) -> List[Difference]:
    """Every difference between ``source`` and ``regenerated``, each with the deviation that explains it (or None)."""
    found: List[Tuple[str, str, str, str, "_Rule"]] = []
    source_tables = {table.name.lower(): table for table in source.tables}
    regenerated_tables = {table.name.lower(): table for table in regenerated.tables}
    for key in sorted(set(source_tables) | set(regenerated_tables)):
        table, other = source_tables.get(key), regenerated_tables.get(key)
        if table is None:
            found.append(("table_extra", other.name, other.name, "only in the regenerated schema", _on(other.name)))
        elif other is None:
            found.append(("table_missing", table.name, table.name, "not regenerated", _on(table.name)))
        else:
            found.extend(_compare_tables(table, other))
    regenerated_views = {view.object for view in regenerated.views}
    for view in source.views:
        if view.object not in regenerated_views:
            found.append(("view_missing", view.object, view.object, "views are not regenerated",
                          _kinds(DeviationKind.VIEW, view.object)))
    return [Difference(kind, table, obj, detail, _explaining(rule, deviations)) for kind, table, obj, detail, rule in found]


# -- what explains a difference ----------------------------------------------------------------------------

@dataclass(frozen=True)
class _Rule:
    """A deviation explains a difference when its kind is in ``kinds`` and it is on ``object``
    (or, with ``within``, anywhere in that table)."""
    kinds: Optional[frozenset]
    object: str
    within: Optional[str] = None


def _on(obj: str) -> _Rule:
    return _Rule(None, obj)


def _kinds(kind, obj: str) -> _Rule:
    return _Rule(frozenset({kind}) if isinstance(kind, str) else frozenset(kind), obj)


def _structural(table: str) -> _Rule:
    return _Rule(_STRUCTURAL, table, within=table)


def _explaining(rule: _Rule, deviations: Sequence[Deviation]) -> Optional[Deviation]:
    for deviation in deviations:
        if rule.kinds is not None and deviation.kind not in rule.kinds:
            continue
        where = deviation.source.object
        if where == rule.object or (rule.within is not None and where.startswith(rule.within + ".")) \
                or (rule.within is not None and where == rule.within):
            return deviation
    return None


# -- comparing tables ---------------------------------------------------------------------------------------

def _compare_tables(table: TableInfo, other: TableInfo):
    structural = _structural(table.name)
    if table.name != other.name:
        yield ("table_renamed", table.name, table.name, f"{table.name} -> {other.name}", structural)
    if (table.comment or None) != (other.comment or None):
        yield ("comment_changed", table.name, table.name, f"{table.comment!r} -> {other.comment!r}",
               _kinds(DeviationKind.COMMENT, table.name))
    yield from _compare_columns(table, other, structural)
    yield from _compare_foreign_keys(table, other, structural)
    yield from _compare_named(table, other, structural, "unique", DeviationKind.UNIQUE,
                              lambda t: [(u.columns, u.source.object) for u in t.unique_constraints])
    yield from _compare_named(table, other, structural, "index", DeviationKind.INDEX,
                              lambda t: [(i.columns, i.source.object) for i in t.indexes])
    yield from _compare_named(table, other, structural, "check", DeviationKind.CHECK,
                              lambda t: [(c.sqltext, c.source.object) for c in t.checks])


def _compare_named(table, other, structural, label, deviation_kind, items):
    """A unique constraint, index or check present on one side only."""
    mine, theirs = dict(items(table)), dict(items(other))
    for key, obj in mine.items():
        if key not in theirs:
            yield (f"{label}_missing", table.name, obj, f"{key} is not regenerated", _kinds(deviation_kind, obj))
    for key, obj in theirs.items():
        if key not in mine:
            yield (f"{label}_extra", table.name, obj, f"{key} only in the regenerated schema", structural)


def _compare_columns(table: TableInfo, other: TableInfo, structural: _Rule):
    mine = {column.name: column for column in table.columns}
    theirs = {column.name: column for column in other.columns}
    for name, column in mine.items():
        if name not in theirs:
            yield ("column_missing", table.name, column.source.object, f"{name} is not regenerated", structural)
    for name, column in theirs.items():
        if name not in mine:
            yield ("column_extra", table.name, column.source.object, f"{name} only in the regenerated schema",
                   structural)
    for name, column in mine.items():
        if name in theirs:
            yield from _compare_column(table, column, theirs[name], structural)


def _canonical_type(text: str) -> str:
    collapsed = re.sub(r"\s+", " ", text.strip().lower())
    return _TYPE_SPELLINGS.get(collapsed, collapsed)


def _compare_column(table: TableInfo, column: ColumnInfo, other: ColumnInfo, structural: _Rule):
    obj = column.source.object
    in_key, other_in_key = column.name in table.primary_key, other.primary_key
    # A key column that is also a foreign key is the association: the generated `id` is the key by design.
    is_foreign = any(column.name in fk.columns for fk in table.foreign_keys)
    if in_key != other_in_key and not is_foreign:
        yield ("primary_key_changed", table.name, obj, f"primary key: {in_key} -> {other_in_key}", structural)
    if column.nullable != other.nullable:
        yield ("nullable_changed", table.name, obj, f"nullable: {column.nullable} -> {other.nullable}",
               _kinds(DeviationKind.NULLABLE_LOST, obj))
    if _canonical_type(column.type) != _canonical_type(other.type):
        yield ("type_changed", table.name, obj, f"{column.type} -> {other.type}", _kinds(_TYPE_DEVIATIONS, obj))
    if (column.default or None) != (other.default or None):
        yield ("default_changed", table.name, obj, f"default: {column.default} -> {other.default}",
               _kinds(DeviationKind.DEFAULT, obj))
    if (column.comment or None) != (other.comment or None):
        yield ("comment_changed", table.name, obj, f"{column.comment!r} -> {other.comment!r}",
               _kinds(DeviationKind.COMMENT, obj))


def _compare_foreign_keys(table: TableInfo, other: TableInfo, structural: _Rule):
    """Pair each source foreign key with a regenerated one to the same table, in column order."""
    groups: Dict[str, Tuple[List[ForeignKeyInfo], List[ForeignKeyInfo]]] = {}
    for fk in sorted(table.foreign_keys, key=lambda f: f.columns):
        groups.setdefault(fk.referred_table.lower(), ([], []))[0].append(fk)
    for fk in sorted(other.foreign_keys, key=lambda f: f.columns):
        groups.setdefault(fk.referred_table.lower(), ([], []))[1].append(fk)
    for mine, theirs in groups.values():
        for fk, twin in zip(mine, theirs):
            if fk.columns != twin.columns:
                yield ("fk_columns_changed", table.name, fk.source.object, f"{fk.columns} -> {twin.columns}",
                       structural)
            for verb, a, b in (("DELETE", fk.on_delete, twin.on_delete), ("UPDATE", fk.on_update, twin.on_update)):
                if (a not in _NO_ACTION or b not in _NO_ACTION) and a != b:
                    yield ("fk_action_changed", table.name, fk.source.object, f"ON {verb} {a} -> {b}",
                           _kinds(DeviationKind.FK_ACTION, fk.source.object))
        for fk in mine[len(theirs):]:
            yield ("fk_missing", table.name, fk.source.object, "not regenerated", structural)
        for fk in theirs[len(mine):]:
            yield ("fk_extra", table.name, fk.source.object, "only in the regenerated schema", structural)
