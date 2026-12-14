"""The data of an imported database as a seed in a ZIP, for the web editor.

The seed is :func:`besser.BUML.notations.db_to_buml.data_export.export_data`, written for the schema the SQL
generator makes from the reviewed class diagram. As the data copy does, a live source is refused unless
``BESSER_DB_IMPORT_ALLOW_LIVE`` is on, and its URL must be that of a database server.
"""

__all__ = ["export_database_data"]

import io
import logging
import tempfile
import uuid
import zipfile
from pathlib import Path
from typing import Tuple

from besser.BUML.notations.db_to_buml.data_export import DataExport, export_data
from besser.generators.sql import SQLGenerator
from besser.utilities.secret_redaction import sanitize_config
from besser.utilities.web_modeling_editor.backend.constants.constants import TEMP_DIR_PREFIX
from besser.utilities.web_modeling_editor.backend.models.db_import import DbDataExportRequest
from besser.utilities.web_modeling_editor.backend.services.converters import process_class_diagram
from besser.utilities.web_modeling_editor.backend.services.exceptions import ConversionError
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_reverse import _check_live_url
from besser.utilities.web_modeling_editor.backend.settings import get_settings

logger = logging.getLogger(__name__)

SEED_FOLDER = "data"
_LOADING = {
    "seed.db": "A ready SQLite database. Use it as the application's database file.",
    "seed.sql": "INSERT statements for the generated schema. Load them once the schema exists, for example "
                "with `mysql database < seed.sql` or `psql -d database -f seed.sql`.",
}


def _schema_sql(request: DbDataExportRequest) -> str:
    """The SQLite DDL the SQL generator writes for the class diagram."""
    try:
        model = process_class_diagram({"title": request.title, "model": request.diagram})
    except Exception as exc:
        logger.warning("Data export: the diagram could not be read (%s)", type(exc).__name__)
        raise ConversionError("The class diagram could not be read.") from exc
    with tempfile.TemporaryDirectory(prefix=f"{TEMP_DIR_PREFIX}{uuid.uuid4().hex}_") as scratch:
        SQLGenerator(model, scratch, sql_dialect="sqlite").generate()
        return next(Path(scratch).glob("*.sql")).read_text(encoding="utf-8")


def _readme(seed: DataExport) -> str:
    lines = [f"{seed.file_name}: {_LOADING[seed.file_name]}", "", "Rows per table:"]
    lines += [f"  {table}: {count}" for table, count in sorted(seed.rows.items())]
    if seed.warnings:
        lines += ["", "What did not carry over:"] + [f"  - {warning}" for warning in seed.warnings]
    return "\n".join(lines) + "\n"


def export_database_data(request: DbDataExportRequest) -> Tuple[bytes, int]:
    """A ZIP holding ``data/seed.db`` or ``data/seed.sql`` and ``data/README.txt``, and the number of warnings."""
    source = request.source.get_secret_value()
    if request.kind == "live":
        if not get_settings().db_import_allow_live:
            raise ConversionError("Importing from a live database is off on this server "
                                  "(set BESSER_DB_IMPORT_ALLOW_LIVE=true).")
        _check_live_url(source)
    schema = _schema_sql(request)
    try:
        if request.kind == "live":
            seed = export_data(schema, request.targetDialect, live_url=source)
        else:
            seed = export_data(schema, request.targetDialect, dump=source, dump_dialect=request.dialect)
    except ValueError as exc:  # malformed URL, missing driver, unreadable data, too big: no credential in it
        raise ConversionError(str(sanitize_config(str(exc)))) from exc
    except Exception as exc:  # a connection failure: its text may carry the URL, so only the type is shown
        logger.warning("Data export failed: %s", type(exc).__name__)
        raise ConversionError(f"Could not read the data ({type(exc).__name__}). "
                              "Check the URL, the credentials and that the server is reachable.") from exc
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr(f"{SEED_FOLDER}/{seed.file_name}", seed.content)
        archive.writestr(f"{SEED_FOLDER}/README.txt", _readme(seed))
    return buffer.getvalue(), len(seed.warnings)
