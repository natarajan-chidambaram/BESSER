"""db_to_buml.impact: what an edit reaches, read from View A (possible) and walked on View B (real)."""

import tempfile
from pathlib import Path

import pytest

from besser.BUML.notations.db_to_buml import db_to_buml
from besser.BUML.notations.db_to_buml.components import (
    GeneratedOutput, GeneratorInfo, application_view, database_info, pipeline_view,
)
from besser.BUML.notations.db_to_buml.impact import (
    AFFECTED, CHECK, MANUAL, REGENERATE, add_attribute, add_table_with_fk, change_type, entities_of, outside_possible,
    possible_impact, real_impact, rename_table, switch_engine,
)
from besser.BUML.notations.db_to_buml.attribution import attribute
from besser.BUML.notations.db_to_buml.extractors.ddl import read_ddl
from besser.BUML.notations.db_to_buml.features import assess
from besser.generators.registry import all_generators
from besser.generators.sql import SQLGenerator

HERE = Path(__file__).parent
SIMPLE = (HERE / "simple_library.sql").read_text(encoding="utf-8")
SHOP = (HERE / "shop_mysql.sql").read_text(encoding="utf-8")
RICH = (HERE / "rich_library.sql").read_text(encoding="utf-8")
SQL_PATH = ("sql", "sqlalchemy", "pydantic", "rest_api", "backend", "web_app")

BOOK_EDITS = [
    change_type("book", "pages", "INT", "FLOAT"),
    add_attribute("book", "isbn"),
    add_table_with_fk("review", "book"),
    rename_table("book", "volume"),
]
ENGINE_EDIT = switch_engine("mysql", "postgresql")


def _generators():
    return [GeneratorInfo(spec.id, spec.class_path.partition(":")[2], spec.id in SQL_PATH)
            for spec in all_generators() if spec.required_diagram_type is None]


def _assessment(result):
    with tempfile.TemporaryDirectory(prefix="besser_") as scratch:
        SQLGenerator(result.model, scratch, sql_dialect="sqlite").generate()
        regenerated = read_ddl(next(Path(scratch).glob("*.sql")).read_text(encoding="utf-8"), dialect="sqlite",
                               name="generated.sql")
    return assess(result.snapshot, attribute(result.snapshot, result.model, result.deviations, regenerated), SQL_PATH,
                  result.trace)


def _everything():
    return [GeneratedOutput(g.id, g.class_name) for g in _generators() if g.id in SQL_PATH]


def _import(text):
    return db_to_buml(text, kind="ddl", dialect="mysql")


def _views(text, **options):
    result = _import(text)
    pipeline = pipeline_view(result.snapshot, result.model, _assessment(result), _generators(), used=SQL_PATH,
                             trace=result.trace)
    application = application_view(result.model, database_info(result.snapshot), _everything(), **options)
    return pipeline, application


def _verdicts(impact):
    return {part.name.partition(" (")[0]: (part.verdict, part.action) for part in impact.parts}


@pytest.mark.parametrize("edit", BOOK_EDITS)
def test_a_schema_edit_reaches_every_part_that_covers_the_entity_and_regenerates_the_generated_ones(edit):
    _, application = _views(SIMPLE, external=["Mobile app"])
    verdicts = _verdicts(real_impact(application, edit))
    # Schemas is in the list because the validation classes are written from the same entities (run: pydantic_classes.py
    # changes with every schema edit)
    for part in ("db_model", "Data layer", "Schemas", "REST routes", "API client", "Pages"):
        assert verdicts[part] == (AFFECTED, REGENERATE), part
    # the mobile app is reached through the REST API, lists no entity and was not generated: look, do not regenerate
    assert verdicts["Mobile app"] == (CHECK, MANUAL)
    assert "DB connection" not in verdicts  # it holds no schema


def test_an_edit_leaves_out_the_parts_that_cover_other_entities_only():
    _, application = _views(SIMPLE)
    untouched = real_impact(application, change_type("nothing_here", "x", "INT", "FLOAT"))
    assert untouched.parts == ()


def test_the_walk_goes_backwards_from_the_changed_interface_to_what_depends_on_it():
    _, application = _views(SIMPLE)
    api_client = next(p for p in real_impact(application, BOOK_EDITS[0]).parts if p.name == "API client")
    assert api_client.path[0] == "schema"
    assert [name.partition(" (")[0] for name in api_client.path[1:]] == ["Data layer", "REST routes", "API client"]


def test_an_engine_switch_affects_what_takes_the_engine_and_checks_what_only_depends_on_it():
    _, application = _views(SIMPLE, external=["Mobile app"])
    verdicts = _verdicts(real_impact(application, ENGINE_EDIT))
    assert verdicts["DB connection"] == (AFFECTED, REGENERATE)
    assert verdicts["db_model"] == (AFFECTED, REGENERATE)
    assert verdicts["Data layer"] == (CHECK, REGENERATE)
    assert verdicts["Mobile app"] == (CHECK, MANUAL)


def test_a_customized_part_is_left_to_the_user():
    _, application = _views(SIMPLE, customized=["routes"])
    assert _verdicts(real_impact(application, BOOK_EDITS[1]))["REST routes"] == (AFFECTED, MANUAL)


def test_before_generation_only_the_imported_database_is_reached_and_it_is_the_users_to_change():
    application = application_view(None, database_info(_import(SIMPLE).snapshot), [])
    assert _verdicts(real_impact(application, BOOK_EDITS[0])) == {"db_model": (AFFECTED, MANUAL)}


def test_the_possible_impact_walks_the_arrows_from_the_source_and_only_the_generators_for_an_engine_switch():
    pipeline, _ = _views(SIMPLE)
    schema_edit = possible_impact(pipeline, BOOK_EDITS[0])
    # the source is what changes; its clients run (Importer reads it, the Class model traces it), then what uses the
    # model (the editor flow, the generators); the Traceability is written by the Importer (records)
    assert set(schema_edit.parts_run) >= {"Importer", "Class model (3 entities, 2 associations)", "Traceability",
                                          "Editor import flow", *schema_edit.generators}
    assert not any(name.startswith("Source") for name in schema_edit.parts_run)
    engine = possible_impact(pipeline, ENGINE_EDIT)
    assert not {"Importer", "Traceability", "Editor import flow"} & set(engine.parts_run)
    assert set(engine.generators) == set(schema_edit.generators)
    assert {g.class_name for g in _generators() if g.id in SQL_PATH} == set(schema_edit.generators)
    assert "database/schema" in schema_edit.outputs


def test_the_walk_follows_the_arrows_so_a_part_nothing_depends_on_is_not_reached():
    pipeline, _ = _views(SIMPLE)
    # without the dependency of the group on the class model, the generators would not be reached by a schema edit
    from besser.BUML.metamodel.uml_component import ComponentDependency
    kept = {r for r in pipeline.relationships if not (isinstance(r, ComponentDependency) and r.source.name.startswith("SQL-path"))}
    cut = type(pipeline)(pipeline.name, components=set(pipeline.components), interfaces=set(), relationships=kept)
    assert possible_impact(cut, BOOK_EDITS[0]).generators == ()
    assert possible_impact(pipeline, BOOK_EDITS[0]).generators


def _edits(table):
    return [change_type(table, "x", "INT", "FLOAT"), add_attribute(table, "y"), add_table_with_fk("z", table),
            rename_table(table, "w"), ENGINE_EDIT]


@pytest.mark.parametrize("name, text, table", [("simple", SIMPLE, "book"), ("shop", SHOP, "customer")])
@pytest.mark.parametrize("index", range(5))
def test_the_real_impact_lies_inside_the_possible_impact(name, text, table, index):
    edit = _edits(table)[index]
    pipeline, application = _views(text)
    real, possible = real_impact(application, edit), possible_impact(pipeline, edit)
    assert real.parts and any(part.generators for part in real.parts)  # not vacuous
    assert outside_possible(real, possible) == []


def test_a_part_written_by_a_generator_view_a_does_not_list_is_reported():
    pipeline, application = _views(SIMPLE)
    real, possible = real_impact(application, BOOK_EDITS[0]), possible_impact(pipeline, BOOK_EDITS[0])
    shrunk = type(possible)(possible.edit, possible.parts_run, tuple(g for g in possible.generators if g != "SQLGenerator"),
                            possible.outputs)
    assert any("SQLGenerator" in line for line in outside_possible(real, shrunk))


def test_a_link_table_edit_reaches_the_classes_it_joins_because_the_application_holds_no_entity_for_it():
    result = _import(RICH)
    _, application = _views(RICH)
    assert entities_of(result.snapshot, result.model, "book_author") == ("author", "book")
    assert entities_of(result.snapshot, result.model, "book") == ("book",)  # a class is itself
    assert entities_of(result.snapshot, result.model, "unknown") == ("unknown",)
    # the run behind this: regenerating after the rename changed sql_alchemy.py, pydantic_classes.py, the routers of
    # author and book and the client types, none of which list book_author
    link = rename_table("book_author", "book_writer", entities=entities_of(result.snapshot, result.model, "book_author"))
    verdicts = _verdicts(real_impact(application, link))
    for part in ("db_model", "Data layer", "Schemas", "REST routes", "API client", "Pages"):
        assert verdicts[part] == (AFFECTED, REGENERATE), part
