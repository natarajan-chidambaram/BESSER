"""What an edit to the imported schema can reach, before and after the generators ran.

Two analyses, one per view, that must agree:

* **Possible impact** (:func:`possible_impact`) reads View A, the pipeline, before anything is generated. It starts at
  the supplier the edit changes (the source; the generators for an engine switch) and walks the dependencies
  backwards (a client of a changed part is reached), and forward along ``records`` (the importer writes the trace).
  It says which BESSER parts an edit would run and which generator outputs it may change. Every generator of the SQL
  path is *possible*: View A knows what each can read, not what it will write.
* **Real impact** (:func:`real_impact`) reads View B, the application, after the generators ran. It starts at the
  interface the edit changes (``schema``, or ``engine``), takes the components that provide or require it, then
  walks the dependencies backwards (a component depends on the one it uses, so what uses a changed part is
  reached) and across the REST API (what requires an interface is reached from the part that provides it). Each
  part it reaches is filtered by its ``entities`` tag.

A part is ``affected`` when it requires or provides the changed interface and covers a changed entity, or is
reached by a dependency and covers one. It is ``check`` when the walk reaches it but nothing says whether the edit
matters to it: it lists no entities (the API client, the connection), or the change reaches it through a
dependency only and carries no entity (an engine switch). The action follows the status of the part: ``regenerate``
for a ``generated`` part, ``manual`` for ``customized``, ``external`` and ``imported`` ones, which BESSER did not
write or the user has edited.

:func:`outside_possible` closes the loop: the real impact must lie inside the possible one, and anything outside it
is a defect of one of the two views.
"""
from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Dict, Iterable, List, Optional, Sequence, Set, Tuple

from besser.BUML.metamodel.structural import DomainModel
from besser.BUML.metamodel.uml_component import (
    Component, ComponentDependency, ComponentModel, InterfaceProvided, InterfaceRequired, Subsystem,
)
from besser.BUML.notations.db_to_buml.components import PARTS_OF, PLANNED, READS, RECORDS
from besser.BUML.notations.db_to_buml.snapshot import SchemaSnapshot

__all__ = ["EditKind", "Edit", "PossibleImpact", "RealImpact", "ImpactedPart", "AFFECTED", "CHECK", "REGENERATE",
           "MANUAL", "change_type", "add_attribute", "add_table_with_fk", "rename_table", "switch_engine", "entities_of",
           "possible_impact", "real_impact", "outside_possible"]

AFFECTED, CHECK = "affected", "check"
REGENERATE, MANUAL = "regenerate", "manual"
SCHEMA, ENGINE = "schema", "engine"


class EditKind(str, Enum):
    CHANGE_TYPE = "change an attribute type"
    ADD_ATTRIBUTE = "add an attribute"
    ADD_TABLE_WITH_FK = "add a table with a foreign key"
    RENAME_TABLE = "rename a table"
    SWITCH_ENGINE = "switch the engine"


@dataclass(frozen=True)
class Edit:
    """An edit to the imported schema: its kind, the existing entities it touches and a one-line description."""
    kind: EditKind
    entities: Tuple[str, ...]
    description: str

    @property
    def interface(self) -> str:
        """The interface of the database the edit changes."""
        return ENGINE if self.kind == EditKind.SWITCH_ENGINE else SCHEMA

    @property
    def reads_source(self) -> bool:
        """Whether the schema is read again: an engine switch changes only what the generators write."""
        return self.kind != EditKind.SWITCH_ENGINE


def entities_of(snapshot: SchemaSnapshot, model: DomainModel, table: str) -> Tuple[str, ...]:
    """The entities of the application an edit to ``table`` reaches: the table itself when it is a class, and the
    classes it joins when it is only a link table of a many-to-many association (the application holds no entity
    for it, yet each class it joins changes)."""
    classes = {cls.name for cls in model.get_classes()}
    info = next((candidate for candidate in snapshot.tables if candidate.name == table), None)
    if table in classes or info is None:
        return (table,)
    joined = sorted({fk.referred_table for fk in info.foreign_keys} & classes)
    return tuple(joined) or (table,)


def change_type(table: str, column: str, old: str, new: str, entities: Sequence[str] = ()) -> Edit:
    return Edit(EditKind.CHANGE_TYPE, tuple(entities) or (table,), f"{table}.{column}: {old} -> {new}")


def add_attribute(table: str, column: str, entities: Sequence[str] = ()) -> Edit:
    return Edit(EditKind.ADD_ATTRIBUTE, tuple(entities) or (table,), f"{table}.{column} added")


def add_table_with_fk(table: str, references: str) -> Edit:
    """``table`` is new, so only the table it references exists in the application."""
    return Edit(EditKind.ADD_TABLE_WITH_FK, (references,), f"{table} added, referencing {references}")


def rename_table(old: str, new: str, entities: Sequence[str] = ()) -> Edit:
    return Edit(EditKind.RENAME_TABLE, tuple(entities) or (old,), f"{old} -> {new}")


def switch_engine(old: str, new: str) -> Edit:
    return Edit(EditKind.SWITCH_ENGINE, (), f"{old} -> {new}")


# --- possible impact: View A ---------------------------------------------------------------------------------------

@dataclass(frozen=True)
class PossibleImpact:
    """What View A says an edit may reach."""
    edit: Edit
    parts_run: Tuple[str, ...]      # the BESSER parts that run again, in pipeline order
    generators: Tuple[str, ...]     # every generator of the SQL path: all are possible
    outputs: Tuple[str, ...]        # the application parts those generators write ("backend-data", ...)

    def includes(self, generator: str) -> bool:
        return generator in self.generators


def _generator_components(pipeline: ComponentModel) -> List[Component]:
    return sorted((c for c in pipeline.components
                   if "generator" in c.tags and "planned" not in c.stereotypes and c.name != "Other generators"),
                  key=lambda c: c.layout["bounds"]["y"])


def _output_parts(generator_ids: Iterable[str]) -> Tuple[str, ...]:
    """The application parts the generators write, as ``unit/part``. The database is the ``sql`` generator's."""
    seen: List[str] = []
    for generator_id in generator_ids:
        for unit, part in PARTS_OF.get(generator_id, ()):
            name = f"{unit}/{part}"
            if name not in seen:
                seen.append(name)
    return tuple(seen)


def _clients(pipeline: ComponentModel, component: Component) -> List[Component]:
    """What View A makes depend on ``component`` (the arrows point client -> supplier, so a change to the supplier
    reaches its clients), plus what ``component`` contains and what it records into (``records`` is a write: the
    supplier changes because its client ran)."""
    found = [r.source for r in pipeline.relationships
             if isinstance(r, ComponentDependency) and r.target is component and RECORDS not in r.stereotypes]
    found += [r.target for r in pipeline.relationships
              if isinstance(r, ComponentDependency) and r.source is component and RECORDS in r.stereotypes]
    found += sorted(getattr(component, "children", ()), key=lambda child: child.name)
    return found


def _walk_clients(pipeline: ComponentModel, start: Sequence[Component]) -> List[Component]:
    reached: Dict[str, Component] = {}
    frontier = list(start)
    while frontier:
        component = frontier.pop(0)
        if component.name not in reached:
            reached[component.name] = component
            frontier += _clients(pipeline, component)
    return list(reached.values())


def _sources(pipeline: ComponentModel) -> List[Component]:
    """The source component: the one nothing it depends on, read by a dependency stereotyped ``reads``."""
    return [r.target for r in pipeline.relationships if isinstance(r, ComponentDependency) and READS in r.stereotypes]


def possible_impact(pipeline: ComponentModel, edit: Edit) -> PossibleImpact:
    """The parts of ``pipeline`` (View A) ``edit`` would run, and the outputs of the generators that may change.

    The walk follows View A's dependencies backwards from what the edit changes: the source for a schema edit, the
    generators for an engine switch (which changes only what they write). A group reaches its members.
    """
    if edit.reads_source:
        start = _sources(pipeline)
    else:
        start = [c for c in pipeline.components if "generator_id" in c.tags and PLANNED not in c.stereotypes]
    unchanged = start if edit.reads_source else []  # the source is what changes, not a part that runs
    reached = [c for c in _walk_clients(pipeline, start)
               if PLANNED not in c.stereotypes and not isinstance(c, Subsystem) and c not in unchanged]
    reached.sort(key=lambda c: (c.layout["bounds"]["x"], c.layout["bounds"]["y"]))
    generators = tuple(str(c.tags["generator"]) for c in reached if "generator_id" in c.tags)
    ids = [str(c.tags["generator_id"]) for c in reached if "generator_id" in c.tags]
    return PossibleImpact(edit, tuple(c.name for c in reached), generators, _output_parts(ids))


# --- real impact: View B -------------------------------------------------------------------------------------------

@dataclass(frozen=True)
class ImpactedPart:
    name: str
    verdict: str   # AFFECTED or CHECK
    action: str    # REGENERATE or MANUAL
    path: Tuple[str, ...]  # how the walk reached it, from the changed interface
    generators: Tuple[str, ...]


@dataclass(frozen=True)
class RealImpact:
    edit: Edit
    parts: Tuple[ImpactedPart, ...]

    def named(self, verdict: Optional[str] = None) -> Tuple[str, ...]:
        return tuple(part.name for part in self.parts if verdict in (None, part.verdict))


def _entities(component: Component) -> Set[str]:
    value = component.tags.get("entities") or []
    return {value} if isinstance(value, str) else set(value)


def _generators(component: Component) -> Tuple[str, ...]:
    value = component.tags.get("generator") or []
    return (value,) if isinstance(value, str) else tuple(value)


def _action(component: Component) -> str:
    return REGENERATE if "generated" in component.stereotypes else MANUAL


def _dependents(application: ComponentModel, component: Component) -> List[Component]:
    """What uses ``component``: the sources of a dependency on it, and what requires an interface it provides."""
    found = [r.source for r in application.relationships
             if isinstance(r, ComponentDependency) and r.target is component and "trace" not in r.stereotypes]
    provided = [r.target for r in application.relationships if isinstance(r, InterfaceProvided) and r.source is component]
    found += [r.source for r in application.relationships
              if isinstance(r, InterfaceRequired) and r.target in provided and r.target.name not in (SCHEMA, ENGINE)]
    return sorted(found, key=lambda component: component.name)  # relationships are a set: fix the walk order


def real_impact(application: ComponentModel, edit: Edit) -> RealImpact:
    """Walk View B from the interface ``edit`` changes, filtering by each part's ``entities`` tag."""
    interface = next((i for i in application.interfaces if i.name == edit.interface), None)
    if interface is None:
        return RealImpact(edit, ())
    changed = set(edit.entities)
    start = sorted((r.source for r in application.relationships
                    if isinstance(r, (InterfaceProvided, InterfaceRequired)) and r.target is interface),
                   key=lambda component: component.name)
    reached: Dict[str, Tuple[Component, Tuple[str, ...], bool]] = {}  # name -> (component, path, direct)
    frontier: List[Tuple[Component, Tuple[str, ...], bool]] = [(c, (interface.name, c.name), True) for c in start]
    while frontier:
        component, path, direct = frontier.pop(0)
        if component.name in reached:
            continue
        reached[component.name] = (component, path, direct)
        frontier += [(d, (*path, d.name), False) for d in _dependents(application, component)]

    parts: List[ImpactedPart] = []
    for component, path, direct in reached.values():
        entities = _entities(component)
        if changed and entities and not entities & changed:
            continue  # the part covers other entities only
        # affected: it covers a changed entity, or it takes the engine itself (an engine switch changes no entity)
        confirmed = bool(changed & entities) or (not changed and direct)
        parts.append(ImpactedPart(component.name, AFFECTED if confirmed else CHECK, _action(component), path,
                                  _generators(component)))
    return RealImpact(edit, tuple(sorted(parts, key=lambda part: (len(part.path), part.name))))


def outside_possible(real: RealImpact, possible: PossibleImpact) -> List[str]:
    """The impacted parts whose generator is not a possible one: none unless a view is wrong.

    A part no generator wrote (an ``imported`` database, an ``external`` consumer) has no counterpart in View A,
    which lists BESSER's own parts, and is left out.
    """
    return [f"{part.name} (written by {', '.join(part.generators)})" for part in real.parts
            if part.generators and not set(part.generators) <= set(possible.generators)]
