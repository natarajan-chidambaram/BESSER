"""Reverse engineering endpoints: a model recovered from a database or a ``.sql`` dump."""

import asyncio
from datetime import datetime, timezone

from fastapi import APIRouter, Response

from besser.utilities.web_modeling_editor.backend.constants.constants import API_VERSION
from besser.utilities.web_modeling_editor.backend.models.db_import import (
    ApplicationViewRequest, ApplicationViewResponse, DbDataExportRequest, DbDataMigrationRequest, DbDataMigrationResponse, DbImportRequest, DbImportResponse, DbResyncRequest,
    DbResyncResponse,
)
from besser.utilities.web_modeling_editor.backend.routers.error_handler import handle_endpoint_errors
from besser.utilities.web_modeling_editor.backend.settings import get_settings
from besser.utilities.web_modeling_editor.backend.services.converters import class_buml_to_json
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_data_export import (
    export_database_data,
)
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_data_migration import (
    migrate_database_data,
)
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_resync import resync_class_diagram
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_reverse import (
    import_outputs, recover,
)
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.db_views import (
    application_diagram, import_views,
)

router = APIRouter(prefix="/besser_api/reverse", tags=["reverse engineering"])


@router.post("/db-to-domain-model", response_model=DbImportResponse)
@handle_endpoint_errors("db_to_domain_model_endpoint")
async def db_to_domain_model_endpoint(request: DbImportRequest):
    """
    Recovers a class diagram from the schema of a live database (``kind=live``, only when the server
    allows it) or of a ``.sql`` dump (``kind=ddl``). Each thing the model cannot hold (a length, an
    index, a check, a view, ...) is a ``warnings`` entry: what is not listed is identical to the source.
    ``trace`` links each database item to the model element recovered from it.
    """
    result = await asyncio.to_thread(recover, request)
    domain_model, warnings, trace = import_outputs(result)
    diagram_type = "ClassDiagram"
    class_diagram = {**class_buml_to_json(domain_model), "type": diagram_type}
    return {
        "title": domain_model.name,
        "model": class_diagram,
        "diagramType": diagram_type,
        "exportedAt": datetime.now(timezone.utc).isoformat(),
        "version": API_VERSION,
        "warnings": warnings,
        "trace": trace,
        **import_views(result, request),
    }


@router.post("/resync", response_model=DbResyncResponse)
@handle_endpoint_errors("db_resync_endpoint")
async def db_resync_endpoint(request: DbResyncRequest):
    """
    Reads the source again and merges what changed into the class diagram being edited. ``base`` is the diagram
    the last import left, ``ours`` the one in the editor. ``changes`` lists what changed in the source by element id;
    ``conflicts`` lists elements both sides changed differently (the user's version is kept). When nothing changed
    in the source, ``ours`` is returned as is.
    """
    merged, warnings, trace, changes, conflicts, unchanged, origins, migration, recovery, components = await asyncio.to_thread(
        resync_class_diagram, request)
    names = {c["elementId"]: c["name"] for c in changes}
    diagram_type = "ClassDiagram"
    return {
        "title": request.modelName or "",
        "model": {**merged, "type": diagram_type},
        "diagramType": diagram_type,
        "exportedAt": datetime.now(timezone.utc).isoformat(),
        "version": API_VERSION,
        "warnings": warnings,
        "trace": trace,
        "changes": changes,
        "conflicts": [{"elementId": key, "name": names.get(key)} for key in conflicts],
        "unchanged": unchanged,
        "origins": origins,
        "migration": migration.script(),
        "recovery": {**recovery, "type": diagram_type},
        **components,
    }


@router.post("/application-view", response_model=ApplicationViewResponse)
@handle_endpoint_errors("db_application_view_endpoint")
async def db_application_view_endpoint(request: ApplicationViewRequest):
    """
    View B (the application) after generation: the frontend and backend parts each generator that ran added, the
    database with its ``schema`` and ``engine`` interfaces, and a ``trace`` dependency from each part to the class
    model. When the import's pipeline diagram is sent, ``comparison`` lists the planned outputs that did not run
    and the generators that ran without being planned.
    """
    return await asyncio.to_thread(application_diagram, request)


@router.post("/migrate-data", response_model=DbDataMigrationResponse)
@handle_endpoint_errors("db_migrate_data_endpoint")
async def db_migrate_data_endpoint(request: DbDataMigrationRequest):
    """
    Copies the rows of a live source database into a target database whose schema was generated from the
    reviewed model (one-off, in one transaction: a failure writes nothing). Tables and columns are matched by name.
    What cannot be carried over exactly is a ``warnings`` entry, not a failure; a target table that already holds
    rows is skipped. Off unless the server allows live database access (``BESSER_DB_IMPORT_ALLOW_LIVE``).
    """
    return await asyncio.to_thread(migrate_database_data, request)


@router.post("/export-data", response_class=Response, responses={200: {"content": {"application/zip": {}}}})
@handle_endpoint_errors("db_export_data_endpoint")
async def db_export_data_endpoint(request: DbDataExportRequest):
    """
    The data of an imported database as a ZIP for the generated application: ``data/seed.db`` (a ready SQLite
    database) or ``data/seed.sql`` (INSERT statements for MySQL / PostgreSQL), written for the schema the SQL
    generator makes from the class diagram, plus ``data/README.txt``. Nothing of the data is kept. The number of
    values that did not carry over is in the ``X-Data-Warnings`` header and named in the README.
    """
    content, warnings = await asyncio.to_thread(export_database_data, request)
    return Response(content, media_type="application/zip", headers={"X-Data-Warnings": str(warnings)})


@router.get("/capabilities")
async def db_capabilities_endpoint():
    """What this server lets the editor do with live databases: the editor hides the data-copy button when off."""
    return {"liveDatabase": get_settings().db_import_allow_live}
