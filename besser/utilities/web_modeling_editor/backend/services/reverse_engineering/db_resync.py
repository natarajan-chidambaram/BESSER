"""Read a database or dump again and merge what changed into the model the user has been editing.

Three versions of the class diagram meet: ``base`` (what the last import left), ``ours`` (the editor now)
and ``theirs`` (a new recovery of the source). Elements carry the ids the importer derives from the
source (``db:table:order``), so the merge is item by item (``model_merge``). An element both sides
changed differently is a conflict: the user's version is kept and the element is reported.
"""

__all__ = ["resync_class_diagram"]

import logging
import tempfile
import uuid
from pathlib import Path
from typing import Any, Dict, List, Tuple

from besser.BUML.notations.db_to_buml.extractors.ddl import read_ddl
from besser.generators.sql import SQLGenerator
from besser.utilities.round_trip import Migration, migration_between
from besser.utilities.web_modeling_editor.backend.constants.constants import TEMP_DIR_PREFIX
from besser.utilities.web_modeling_editor.backend.models.db_import import DbResyncRequest
from besser.utilities.web_modeling_editor.backend.services.converters import process_class_diagram
from besser.utilities.web_modeling_editor.backend.services.exceptions import ConversionError
from besser.utilities.web_modeling_editor.backend.services.converters import class_buml_to_json
from besser.utilities.web_modeling_editor.backend.services.deployment.model_merge import (
    _MISSING, OURS_WINS_KEYS, MergeConflict, merge_values,
)
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_reverse import db_to_domain_model

logger = logging.getLogger(__name__)

_SECTIONS = ("elements", "relationships")  # the id-keyed parts of a class diagram
# Ids the importer derives from the source. Others (a comment box) get a new random id on every read.
SOURCE_ID_PREFIX = "db:"


def _merge_section(base: dict, ours: dict, theirs: dict, section: str, conflicts: List[str]) -> dict:
    merged: Dict[str, Any] = {}
    for key in [*theirs, *(k for k in ours if k not in theirs)]:
        b, o, t = base.get(key, _MISSING), ours.get(key, _MISSING), theirs.get(key, _MISSING)
        try:
            value = merge_values(b, o, t, f"{section}.{key}")
        except MergeConflict:
            conflicts.append(key)
            value = o  # the user's version stays; the conflict is reported
        if value is not _MISSING:
            merged[key] = value
    return merged


def merge_class_diagrams(base: dict, ours: dict, theirs: dict) -> Tuple[dict, List[str]]:
    """The merged diagram and the ids of the elements both sides changed differently."""
    conflicts: List[str] = []
    merged = {**theirs, **{k: v for k, v in ours.items() if k not in _SECTIONS and k not in theirs}}
    for section in _SECTIONS:
        merged[section] = _merge_section(base.get(section) or {}, ours.get(section) or {},
                                         theirs.get(section) or {}, section, conflicts)
    return merged, conflicts


def _content(value: Any) -> Any:
    """``value`` without the layout and timestamps that say nothing about the schema."""
    if isinstance(value, dict):
        return {k: _content(v) for k, v in value.items() if k not in OURS_WINS_KEYS}
    if isinstance(value, list):
        return [_content(v) for v in value]
    return value


# The editor drops this stereotype from an enumeration when it opens it: its type already says so.
_ENUMERATION_STEREOTYPE = "enumeration"


def _holds(imported: Any, current: Any) -> bool:
    """Whether ``current`` still says what the import said. The editor fills in defaults of its own on every
    element it opens (``code``, ``visibility``...); a value the import left empty claims nothing either."""
    if imported is None:
        return True
    if isinstance(imported, list):
        return isinstance(current, list) and len(imported) == len(current) and all(
            _holds(a, b) for a, b in zip(imported, current))
    if isinstance(imported, dict):
        now = current if isinstance(current, dict) else {}
        return all(_holds(v, now.get(k)) for k, v in imported.items()
                   if k not in OURS_WINS_KEYS and not (k == "stereotype" and v == _ENUMERATION_STEREOTYPE))
    return imported == current


def source_changes(base: dict, theirs: dict) -> List[Dict[str, Any]]:
    """What the source changed since the last import, by element id: added, removed or changed."""
    changes: List[Dict[str, Any]] = []
    for section in _SECTIONS:
        old, new = base.get(section) or {}, theirs.get(section) or {}
        for key in sorted(k for k in set(old) | set(new) if k.startswith(SOURCE_ID_PREFIX)):
            element = new.get(key) or old.get(key) or {}
            kind = ("added" if key not in old else "removed" if key not in new else
                    "changed" if _content(old[key]) != _content(new[key]) else None)
            if kind:
                changes.append({"kind": f"{str(element.get('type', section)).lower()}_{kind}", "elementId": key,
                                "name": element.get("name") or key, "ownerId": element.get("owner")})
    return changes


def element_origins(base: dict, ours: dict) -> Dict[str, str]:
    """``source`` for an element the user left as the last import made it, ``manual`` for one they added or edited."""
    origins: Dict[str, str] = {}
    for section in _SECTIONS:
        old, mine = base.get(section) or {}, ours.get(section) or {}
        for key, element in mine.items():
            if key.startswith(SOURCE_ID_PREFIX) or key in old:
                same = key in old and _holds(old[key], element)
                origins[key] = "source" if same else "manual"
            else:
                origins[key] = "manual"  # drawn by the user
    return origins


def _sqlite_schema(diagram: dict, title: str):
    """The SQLite schema the SQL generator writes for a class diagram, read back."""
    try:
        model = process_class_diagram({"title": title, "model": diagram})
    except Exception as exc:
        logger.warning("Re-sync: a diagram could not be read (%s)", type(exc).__name__)
        raise ConversionError("The diagram to re-sync could not be read.") from exc
    with tempfile.TemporaryDirectory(prefix=f"{TEMP_DIR_PREFIX}{uuid.uuid4().hex}_") as scratch:
        SQLGenerator(model, scratch, sql_dialect="sqlite").generate()
        text = next(Path(scratch).glob("*.sql")).read_text(encoding="utf-8")
    return read_ddl(text, dialect="sqlite", name="generated.sql")


def forward_migration(base: dict, merged: dict, title: str) -> Migration:
    """What changes in a SQLite database generated from ``base`` when it is regenerated from ``merged``."""
    return migration_between(_sqlite_schema(base, title), _sqlite_schema(merged, title))


def resync_class_diagram(request: DbResyncRequest):
    """Merged diagram, deviations of the new read, its trace, the source's changes, conflicts, unchanged flag, origins,
    migration and the new recovery (the next base)."""
    theirs_model, warnings, trace = db_to_domain_model(request)
    theirs = {**class_buml_to_json(theirs_model), "type": "ClassDiagram"}
    changes = source_changes(request.base, theirs)
    if not changes:  # nothing changed in the source: the user's diagram is the answer
        return (request.ours, warnings, trace, changes, [], True, element_origins(request.base, request.ours), Migration(),
                theirs)
    merged, conflicts = merge_class_diagrams(request.base, request.ours, theirs)
    if conflicts:
        logger.warning("Re-sync: %d element(s) changed on both sides; the user's version is kept", len(conflicts))
    migration = forward_migration(request.base, merged, theirs_model.name)
    return (merged, warnings, trace, changes, conflicts, False, element_origins(request.base, request.ours),
            migration, theirs)
