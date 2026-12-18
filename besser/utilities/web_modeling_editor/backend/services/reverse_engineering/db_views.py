"""The two component diagrams of a database import, as editor JSON.

View A (the pipeline) is built right after the import; View B (the application) holds the database alone at import
and grows with each generator that ran. The builders are in ``besser.BUML.notations.db_to_buml.components``; this
module gives them what only the backend knows: the registry's generators, the round trip that proves what each part of
the pipeline carries (:func:`assess_import`), and the editor's JSON on both ends.
"""

__all__ = ["EDITOR_CARRIES", "EDITOR_EVIDENCE", "assess_import", "editor_flow", "generator_infos", "import_views",
           "application_diagram", "regenerated_schema"]

import logging
import tempfile
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Dict, Optional, Sequence, Tuple

from besser.BUML.metamodel.structural import DomainModel
from besser.BUML.notations.db_to_buml import RecoveryResult
from besser.BUML.notations.db_to_buml.attribution import attribute
from besser.BUML.notations.db_to_buml.extractors.ddl import read_ddl
from besser.BUML.notations.db_to_buml.features import Assessment, EditorEvidence, assess
from besser.BUML.notations.db_to_buml.snapshot import SchemaSnapshot
from besser.generators.sql import SQLGenerator
from besser.BUML.notations.db_to_buml.components import (
    EditorFlowInfo, GeneratedOutput, GeneratorInfo, application_view, compare_planned_actual, database_info, database_info_from_model,
    pipeline_view,
)
from besser.generators.registry import all_generators, get_generator
from besser.utilities.web_modeling_editor.backend.constants.constants import TEMP_DIR_PREFIX
from besser.utilities.web_modeling_editor.backend.models.db_import import (
    ApplicationViewRequest, ApplicationViewResponse, DbImportRequest, PlannedVsActualResult,
)
from besser.utilities.web_modeling_editor.backend.services.converters import (
    process_class_diagram, process_component_diagram,
)
from besser.utilities.web_modeling_editor.backend.services.converters.buml_to_json.component_diagram_converter import (
    component_object_to_json,
)
from besser.utilities.web_modeling_editor.backend.services.exceptions import ConversionError
from besser.utilities.web_modeling_editor.backend.services.reverse_engineering.generator_probes import observe_generators

logger = logging.getLogger(__name__)

# The generators an imported schema reaches: each gets its own box in View A. Every other generator that reads a
# class diagram shares one collapsed box.
SQL_PATH = ("sql", "sqlalchemy", "pydantic", "rest_api", "backend", "web_app")


# The schema features the editor's JSON converters carry end to end (``class_buml_to_json`` then
# ``process_class_diagram``): an ``is_id`` attribute (AUTO_INCREMENT), an enumeration and its literals (ENUM) and an
# OCL constraint (CHECK). ``test_db_import.py`` runs both schemas through them and pins this set. UNSIGNED, views,
# triggers and procedures never reach the editor: the class model does not hold them.
EDITOR_CARRIES = frozenset({"AUTO_INCREMENT", "ENUM", "CHECK"})
IMPORT_ROUTE = "POST /besser_api/reverse/db-to-domain-model"
EDITOR_EVIDENCE = EditorEvidence(
    EDITOR_CARRIES, "test_db_import.py::test_the_editor_flow_carries_what_it_is_declared_to_carry: "
                    "class_buml_to_json then process_class_diagram kept id, enum and OCL constraint")


def editor_flow() -> EditorFlowInfo:
    """The editor import flow View A shows: this import came through it."""
    return EditorFlowInfo(IMPORT_ROUTE, used=True)


def regenerated_schema(model: DomainModel) -> SchemaSnapshot:
    """The SQLite schema the SQL generator writes for ``model``, read back (the target of the round trip)."""
    with tempfile.TemporaryDirectory(prefix=f"{TEMP_DIR_PREFIX}{uuid.uuid4().hex}_") as scratch:
        SQLGenerator(model, scratch, sql_dialect="sqlite").generate()
        text = next(Path(scratch).glob("*.sql")).read_text(encoding="utf-8")
    return read_ddl(text, dialect="sqlite", name="generated.sql")


def assess_import(result: RecoveryResult) -> Assessment:
    """What each part of the pipeline carries of this schema, from the round trip: the SQL generator's output is
    read back as a schema, the code generators' files are read as text (never run), and each difference is
    attributed to the part that lost it. A round trip that cannot run is an error: a status nobody observed would
    be a guess."""
    try:
        attribution = attribute(result.snapshot, result.model, result.deviations, regenerated_schema(result.model))
        attribution = observe_generators(result.snapshot, result.model, attribution, SQL_PATH)
    except Exception as exc:
        logger.warning("Import assessment: the round trip could not run (%s)", type(exc).__name__)
        raise ConversionError("The round trip of the imported schema could not run, so View A has no statuses.") from exc
    return assess(result.snapshot, attribution, SQL_PATH, result.trace, EDITOR_EVIDENCE)


def _class_name(generator_id: str) -> str:
    return get_generator(generator_id).class_path.partition(":")[2]


def generator_infos() -> Tuple[GeneratorInfo, ...]:
    """The generators that read a class diagram; those on the SQL path are the ones View A assesses."""
    specs = [spec for spec in all_generators() if spec.required_diagram_type is None]
    specs.sort(key=lambda spec: SQL_PATH.index(spec.id) if spec.id in SQL_PATH else len(SQL_PATH))  # path order, then the rest
    return tuple(GeneratorInfo(spec.id, spec.class_path.partition(":")[2], spec.id in SQL_PATH) for spec in specs)


def _known(generator_ids: Sequence[str]) -> Tuple[str, ...]:
    offered = {info.id for info in generator_infos()}
    unknown = sorted(set(generator_ids) - offered)
    if unknown:
        raise ConversionError(f"Unknown generator(s): {', '.join(unknown)}.")
    return tuple(dict.fromkeys(generator_ids))


def import_views(result: RecoveryResult, request: DbImportRequest) -> Dict[str, Any]:
    """Both views of an import, from one round trip: View A (``pipelineDiagram``: the status, reason and evidence of
    each part of the pipeline for this schema) and View B (``componentDiagram``: the database alone, as imported,
    with the features the pipeline lost or changed)."""
    assessment = assess_import(result)
    pipeline = pipeline_view(result.snapshot, result.model, assessment, generator_infos(),
                             used=_known(request.generators), model_name=result.model.name, trace=result.trace,
                             editor_flow=editor_flow())
    database = replace(database_info(result.snapshot, result.model.name), lost_features=assessment.lost_features,
                       transformed_features=assessment.transformed_features)
    application = application_view(None, database, detail=request.componentDetail,
                                   split_threshold=request.clusterSplit)
    return {"pipelineDiagram": component_object_to_json(pipeline),
            "componentDiagram": component_object_to_json(application)}


def _comparison(pipeline: Optional[Dict[str, Any]], application) -> Optional[PlannedVsActualResult]:
    if pipeline is None:
        return None
    try:
        planned = compare_planned_actual(process_component_diagram({"title": "pipeline", "model": pipeline}), application)
    except Exception as exc:
        logger.warning("Application view: the pipeline diagram could not be read (%s)", type(exc).__name__)
        raise ConversionError("The pipeline diagram could not be read.") from exc
    return PlannedVsActualResult(planned=list(planned.planned), actual=list(planned.actual),
                                 missing=list(planned.missing), extra=list(planned.extra), ok=planned.ok)


def application_diagram(request: ApplicationViewRequest) -> ApplicationViewResponse:
    """View B after generation, rebuilt from the class diagram (a table per class and per many-to-many association),
    and its comparison with the plan of View A when that is sent."""
    try:
        model = process_class_diagram({"title": request.title, "model": request.diagram})
    except Exception as exc:
        logger.warning("Application view: the class diagram could not be read (%s)", type(exc).__name__)
        raise ConversionError("The class diagram could not be read.") from exc
    database = replace(database_info_from_model(model, request.dialect, request.vendorFeatures, request.source,
                                                request.title),
                       lost_features=tuple(request.lostFeatures), transformed_features=tuple(request.transformedFeatures))
    generated = [GeneratedOutput(generator_id, _class_name(generator_id)) for generator_id in _known(request.generated)]
    view = application_view(model, database, generated, request.external, request.componentDetail,
                            request.clusterSplit)
    return ApplicationViewResponse(componentDiagram=component_object_to_json(view),
                                   comparison=_comparison(request.pipelineDiagram, view))
