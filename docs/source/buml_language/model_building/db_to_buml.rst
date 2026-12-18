From an existing database to B-UML
==================================

BESSER can recover a :doc:`../model_types/structural` from the schema of a database it did not
generate, and record where each recovered element came from as a
:doc:`../model_types/traceability`. No LLM is involved: the mapping is deterministic, and the same
schema always gives the same model, with the same element ids.

.. code-block:: python

    from besser.BUML.notations.db_to_buml import db_to_buml

    result = db_to_buml("mysql+pymysql://user:password@localhost:3306/shop")
    result.model      # the DomainModel
    result.trace      # a TraceModel: one ModelExtraction, a link per recovered element
    result.deviations     # what the model cannot hold, each with where it was read

The source is a SQLAlchemy database URL, or the path of a SQLite file (``.db``, ``.sqlite``,
``.sqlite3`` or ``.db3``). ``env:NAME`` as the source reads the URL from the environment variable
``NAME``, so that a password is not typed into a command line or a form.
MySQL and SQLite are the databases this is written and tested for; another database that
SQLAlchemy has a dialect and a driver for is read the same way, but is not tested. SQLite
needs nothing more; MySQL needs ``pymysql``, installed with ``pip install besser[db]``. Only the
default schema is read. A SQLite file is opened read-only: reading never creates or changes
it, and a path that does not exist is an error, not an empty model.

The URL is a credential: it is never logged or stored. The trace and the snapshot keep it
without user name, password or query, and a driver error is redacted before it is logged or
raised.

A ``.sql`` dump
---------------

A dump is read with ``kind="ddl"``: the text is parsed (with `sqlglot <https://sqlglot.com>`_), never
run, so no database is needed. It gives the same snapshot as a live read, so the mapping, the
trace and the deviations are the same; each item records the line of the dump it was read from.

.. code-block:: python

    result = db_to_buml(open("shop.sql").read(), kind="ddl", dialect="mysql", name="shop.sql")

``CREATE TABLE`` (columns, keys, indexes, checks, comments, enumerations), ``CREATE [UNIQUE] INDEX``,
``ALTER TABLE ... ADD`` of a constraint and ``CREATE VIEW`` are read. ``INSERT``, ``SET``, ``DROP``
and the like are skipped; any other statement that could change the schema (a trigger, an
``ALTER TABLE ... ADD COLUMN``) is logged at warning level and not read. The dialects are
``mysql`` (tested), ``sqlite`` and ``postgresql``. A dump has no schema name, so the model is
named by ``model_name``.

Component diagrams
------------------

The web editor draws two component diagrams of an import. They answer different questions and are never merged:
generators are components in the first and never in the second. Both are built by
``besser.BUML.notations.db_to_buml.components``; the status words below are stereotypes of the boxes.

**View A, the pipeline** (``pipeline_view``), built right after the import.

Every status comes from one source, the *attribution* of the round trip (``attribution.py``). The schema is read,
imported, and the model is written back as SQLite and read again; each difference is a ``Finding`` with the value in
the source, in the class model and in the regenerated schema, and one owner:

* ``importer``: the model lacks it though the metamodel could hold it;
* ``metamodel``: the model has no place to store it;
* ``generator``: the model has it, but the generated output does not;
* ``cosmetic``: semantically equal (``INT`` and ``INTEGER``, a constraint name, quoting, column order). It is not
  counted as a deviation and is listed apart.

A part is judged on what **reached it**. An item the importer or the metamodel lost never got to the later parts: it is
a loss of the part that dropped it, shown once in that part's box, and the later parts are not charged with it. They
list the feature as ``not_reached`` (the cell of the matrix reads ``not reached``).

* ``requires update``: the part owns a finding;
* ``untested``: a feature reached it and its own output was not read for it (a generator is never ``compatible`` for
  what it was not shown), or nothing of the source reached it at all;
* ``compatible``: every item that reached it was read and survived; the reason says which features it was judged on.

``unknown`` no longer exists. The feature x part matrix (``Assessment.matrix()``) and the box statuses are two views of
the same cells.

A finding belongs to the generator that **writes** the file it was read in. The REST API, the backend and the web
application include other generators (the REST API runs Pydantic, the backend runs SQLAlchemy, Pydantic and the REST
API, the web application runs the backend): they are not run again and not charged with those files. Each lists the
generators it ``uses`` and has the status ``includes others``, not ``untested``: its own files are not read, and the
reason names no feature. The group box counts such parts apart ("3 include other generators") and they do not set its
status, so fixing Pydantic clears the
``AUTO_INCREMENT`` finding once, in the Pydantic box.

* Each box has a compartment with ``status`` and ``reason``, then ``not_reached`` (the features lost before it) and
  ``uses`` (the generators it includes) when it has any. A long value is one tagged value drawn over several lines, wrapped under its key at the width of the box.
* The source is an «imported» component with the dialect, the ``vendor_features`` of the schema
  (``AUTO_INCREMENT``, ``ENUM``, ``UNSIGNED``, ``CHECK``, ``VIEW``, ``TRIGGER``, ``PROCEDURE``) and
  ``skipped_constructs`` (never read).
* The importer lists ``lost_features`` (read, then dropped: ``CHECK x1, DEFAULT x5``) and ``transformed_features``
  (read, then changed: ``TYPE x5``) apart from the constructs it skipped, so a part is not "requires update" without a
  stated reason.
* The class model shows its entity and association counts and owns what the metamodel cannot store.
* The generators of the SQL path (SQL, SQLAlchemy, Pydantic, REST API, Backend, Web app) are one «group» (a
  ``Subsystem``) with a single dependency on the class model. The SQL generator's output is read back as a schema; the
  others' files are read as text by the backend (``generator_probes.py``) and never run. Only Pydantic and
  SQLAlchemy write a probed file; the REST API, the backend and the Web app include them (the frontend and the routes
  are not read). Every other generator is in one collapsed "Other generators (N)" box, not assessed.
* The editor import flow and the traceability are parts too, each with its own cells.
* A «planned» output exists only for a generator the user means to run.

Arrows are UML dependencies, drawn from the client to the supplier, with one label each: Importer to Source
«reads»; Importer to Traceability «records»; Editor import flow to Class model «use»; the SQL-path group to Class model
«use»; Class model to Importer «produced by»; Class model to Source «trace»; a planned output to its generator
«generated by» and to the Class model «trace». The label is «use», not «uses»: the editor reads «uses» on an edge as an
agentic edge. There are no other arrows, so the impact walk can follow them without a second reading.

**View B, the application** (``application_view``), built from the import and again after generation.

* Top level, deployable units only: Frontend, Backend, the database and the external consumers. The database
  is «imported» with its source (``sql_file`` or ``live_db``) and provides a «schema» and an «engine» interface
  (dialect and vendor features), so the table list never shows as boxes. After an import it also lists ``lost_features`` and ``transformed_features``.
* One part per generator output: Backend = REST routes, Schemas, Data layer, DB connection; Frontend = Pages,
  API client. A part is «generated» (with the generator class as a tag), «customized» (generated, then edited:
  passed in by the caller, since no source detects it yet) or «external» (declared by the user).
* Dependencies: Pages «use» API client; REST routes «validates with» Schemas; REST routes «persists via» Data
  layer; Data layer «use» DB connection. The Data layer and the Schemas (their validation classes are written from the same
  entities) require «schema», the DB connection requires «engine»,
  REST routes provide the REST API and the API client requires it. «trace» dependencies point from each part to
  the model; traceability is never a box. (The label is «use», not «uses»: the editor reads «uses» on an edge as an
  agentic edge and refuses it between plain components.)
* Labels carry counts, never names (``Data layer (42 entities)``); the entity list is a tagged value. In the
  ``expanded`` detail, a part or the database with more entities than ``clusterSplit`` (default 8) splits by
  foreign-key cluster, each cluster named after its hub, the table with the most foreign-key links.

Two automated comparisons use the views. ``compare_planned_actual`` checks that every «planned» output of
View A appears in View B with the same generator tag and lists what is ``missing`` or ``extra``.
``round_trip_differences`` compares the database and both interfaces of an import with those of the schema
generated from it and re-imported; they must be equal except for edits the user meant.

Impact of an edit
~~~~~~~~~~~~~~~~~

``besser.BUML.notations.db_to_buml.impact`` answers "what does this edit touch?" for five edits: a column type
change, an added attribute, an added table with a foreign key, a renamed table and an engine switch
(``change_type``, ``add_attribute``, ``add_table_with_fk``, ``rename_table``, ``switch_engine``). A table that is only
the link table of a many-to-many association is not an entity of the application, so ``entities_of`` maps an edit to it
onto the classes it joins.

* ``possible_impact(view_a, edit)`` runs before any generation. It starts at the changed supplier (the source; the
  generators for an engine switch) and walks the dependencies of View A backwards, to the parts that use it, and
  forward along «records». It lists the parts that would run and the generators whose outputs would change;
  everything it says is «possible».
* ``real_impact(view_b, edit)`` runs on the generated application. It walks backwards from the changed interface
  (``schema``, or ``engine`` for an engine switch), across the REST API, and keeps the parts whose ``entities`` tag
  holds a changed entity. A part is ``affected`` when it covers a changed entity (or takes the engine directly) and
  ``check`` when it was only reached; its action is ``regenerate`` when «generated» and ``manual`` when
  «customized», «external» or imported.
* ``outside_possible(real, possible)`` lists impacted parts whose generator is not in the possible set. It must
  be empty: a real impact outside the possible one is a defect of the views.

Limits: the walk over-approximates (a type change from ``INT`` to ``FLOAT`` reaches the API client and the pages
although TypeScript's ``number`` covers both), and the engine switch lists the DB connection as ``regenerate`` although
no generator of the SQL path but SQL and SQLAlchemy takes an engine option (the generated backend reads
``DATABASE_URL``).

Ids are ``db:component:...``, so a re-sync matches the same element again. Limits: a live read reports no
triggers or procedures, a generator outside the SQL path adds no part to View B, and the editor shows View B's
detail through the request flag, not an in-diagram expand.

Mapping rules
-------------

* A table becomes a class and a column an attribute of the matching primitive type
  (``VARCHAR`` → ``str``, ``DECIMAL`` → ``float``, MySQL's ``TINYINT(1)`` → ``bool``). A
  nullable column is an optional attribute, and the column of a single-column primary key is
  the ``is_id`` attribute.
* A column of an enumerated type is typed by an enumeration: one per named database type,
  else one per column. A default naming one of its values becomes the attribute's default.
* A foreign key becomes a binary association, and its columns are not attributes, a primary key
  column that is also a foreign key included (a ``key_is_foreign`` deviation: a generated table gets
  its own ``id`` primary key and the key is an ordinary column). The end on the referencing class is ``0..1`` when the key
  columns are nullable, else ``1..1``. The end on the referenced class is ``0..1`` when the key
  columns are unique or are the primary key (one-to-one), else ``0..*``.
* A link table (exactly two foreign keys and no other column) becomes a many-to-many
  association named after the table, instead of a class.
* A ``CHECK`` that compares one column with a literal (``price > 0``, ``qty >= 1 AND qty <= 100``,
  ``status = 'open'``) becomes an OCL invariant on the class (``context product inv price_ok: self.price > 0``),
  the form the SQL generator writes back as a ``CHECK``. A check the reader cannot express this way (``OR``, ``IN``,
  functions, two columns) stays a ``check`` deviation with the reason.

Element ids
-----------

Each element gets an id derived from its source, so a later read of the same schema matches
elements by id: ``db:table:order``, ``db:column:order:customer_id``,
``db:fk:order:customer_id`` (an association) and ``db:fk_end:order:customer_id:ref`` (its end),
``db:link:order_product``, ``db:enum:status``. The ids use only the characters the web editor
keeps (``[A-Za-z0-9_:-]``, at most 128): a name with other characters has them replaced and a
hash of it appended.

Deviations
----------

What the model cannot hold is not dropped silently: each item is a ``Deviation`` of the result,
with its kind, the source item and the id of the element it concerns, and a warning is logged.
The kinds (``DeviationKind``) are a type detail (a length, a precision, ``UNSIGNED``), a type typed
as a string (``JSON``, ``BLOB``, an unknown type), a server default, a composite or missing
primary key, a primary key that is also a foreign key, a unique constraint, an index, a check, an ``ON DELETE`` / ``ON UPDATE`` action,
a foreign key to a table that is not a class, a foreign key to a column that is not the
primary key (``fk_target``), a comment the generators do not write (``comment``), a view, a nullable column the model can only hold as mandatory (``nullable_lost``: an attribute that is unique through
``is_external_id`` cannot be optional in the editor), an identifier renamed to be a valid B-UML name,
and a statement of a dump the reader does not understand, such as a trigger or a procedure (``not_read``, with its line).
A live read reports none of the last kind: it asks the database for tables, views and their constraints only.
A ``generated_name`` deviation is a table or column the generators would name differently: they
name a foreign key column after its association end plus ``_id``, make it one column, name a
link table after the association in lower case and its columns after the association ends. A
database migrated from the source to the generated schema would rename these columns.

Each deviation also has a ``limit``: ``model`` when B-UML cannot hold the item (a composite key, a nullable unique column, an index, an
``ON DELETE`` action, a view), ``generator`` when the model can hold it or could, but the SQL generator does not write it (the check is made with that generator; other generators were not compared)
(a default, a comment, a generated name), and ``None`` when the cause is not decided (a unique constraint).

Checking the round trip
-----------------------

Nothing missing from the deviation list differs. ``fidelity.check_fidelity(source, regenerated, deviations)``
compares the source snapshot with a snapshot read back from the schema a generator wrote for the
recovered model, and pairs each difference (a column, a type, a default, a key, a constraint, a
view) with the deviation that explains it. ``unexplained(...)`` returns those with none: each is a
defect of the mapping, or a generator behaviour it does not record. The check imports no
generator, so the caller regenerates and reads the result back. A SQLite file's foreign key actions
(``ON DELETE``) are read only from table-level ``FOREIGN KEY`` clauses, which is what SQLAlchemy
reflects.

The trace
---------

``result.trace`` is a ``TraceModel`` with one ``ModelExtraction`` operation, performed by
``actor_name`` (``"user"`` by default) with the ``db_to_buml`` ``ModelGenerator``. It reads one
``CodeArtifact`` per database item (the schema, then each table and, under it, its columns,
foreign keys, unique constraints, indexes and checks), whose content is the item as one line
(``name VARCHAR(50) NOT NULL``). A table's artifact spans its statement's lines. For a dump, the schema's artifact
keeps the dump text (``source_text``, up to one million characters; a larger dump keeps none and a warning is
logged), so the editor can show the lines each table was read from. It writes one ``ModelArtifact`` per recovered element. Each
trace link goes from a database item to an element recovered from it, with the mapping rule as
``RuleEvidence`` (``db_to_buml:column->attribute``, ``db_to_buml:fk->association``...) and a
confidence of 1.

The three steps can also be run separately: ``read_live`` reads a schema into a
``SchemaSnapshot``, ``snapshot_to_buml`` maps a snapshot, and ``recovery_trace`` builds the
trace of a mapping.

The web editor's import returns this trace (as the trace file JSON) with the diagram. Recording is off by default:
the import dialog has a *Record a trace of this import* box, and only when it is ticked does the new project turn
trace recording on and start its trace with this one. The Traceability page then shows it as a *Recovered from a
source* operation, and its Lineage view marks each deviation on the source line it was found on.
