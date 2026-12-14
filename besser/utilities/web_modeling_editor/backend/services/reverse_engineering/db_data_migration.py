"""One-off data copy between two live databases, for the web editor.

The copy is :func:`besser.BUML.notations.db_to_buml.data_migration.migrate_data`. This module adds what a server
needs, as :mod:`db_reverse` does for the import: it is refused unless ``BESSER_DB_IMPORT_ALLOW_LIVE`` is on (the
server would open user-given URLs: an SSRF vector), and both URLs must be those of a database server, never a file
path, ``sqlite:`` URL or ``env:`` name, which would read or write the server's own files or secrets.
"""

__all__ = ["migrate_database_data"]

import logging

from besser.BUML.notations.db_to_buml.data_migration import migrate_data
from besser.utilities.secret_redaction import sanitize_config
from besser.utilities.web_modeling_editor.backend.models.db_import import DbDataMigrationRequest
from besser.utilities.web_modeling_editor.backend.services.exceptions import ConversionError
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_reverse import _check_live_url
from besser.utilities.web_modeling_editor.backend.settings import get_settings

logger = logging.getLogger(__name__)


def migrate_database_data(request: DbDataMigrationRequest) -> dict:
    """The report of the copy, as the response body (``DbDataMigrationResponse``)."""
    if not get_settings().db_import_allow_live:
        raise ConversionError("Copying data between live databases is off on this server "
                              "(set BESSER_DB_IMPORT_ALLOW_LIVE=true).")
    source, target = request.source.get_secret_value(), request.target.get_secret_value()
    _check_live_url(source)
    _check_live_url(target)
    try:
        report = migrate_data(source, target)
    except ValueError as exc:  # malformed URL, missing driver, unreadable database: no credential in the message
        raise ConversionError(str(sanitize_config(str(exc)))) from exc
    except Exception as exc:  # a connection failure: its text may carry the URL, so only the type is shown
        logger.warning("Data migration failed: %s", type(exc).__name__)
        raise ConversionError(f"Could not copy the data ({type(exc).__name__}). "
                              "Check both URLs, the credentials and that both servers are reachable.") from exc
    return {
        "ok": report.ok,
        "tables": [{"table": t.table, "rowsSource": t.rows_source, "rowsCopied": t.rows_copied,
                    "rowsTarget": t.rows_target, "skipped": t.skipped} for t in report.tables],
        "warnings": report.warnings,
        "error": report.error,
    }
