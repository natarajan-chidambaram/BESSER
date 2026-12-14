"""Request of the database import (``POST /reverse/db-to-domain-model``).

``source`` is a ``SecretStr``: a connection URL carries a password, so Pydantic never renders it.
"""

from typing import Any, Dict, List, Literal, Optional

from pydantic import BaseModel, Field, SecretStr

from besser.utilities.web_modeling_editor.backend.models.responses import DiagramExportResponse

# A dump of a large database is a few MB; this bounds the text the server parses.
MAX_DUMP_CHARS = 5_000_000


class DbImportRequest(BaseModel):
    """Import a class diagram from the schema of a database or of a ``.sql`` dump."""
    kind: Literal["live", "ddl"] = Field(
        ..., description="live: connect to a database (source is its URL); ddl: read a .sql dump (source is its text)")
    source: SecretStr = Field(..., description="A database URL such as mysql+pymysql://user:pw@host/db, or the SQL text")
    dialect: Literal["mysql", "sqlite", "postgresql"] = Field("mysql", description="Dialect of a dump (kind=ddl)")
    name: str = Field("dump.sql", max_length=200, description="Name of the dump, kept in the trace (kind=ddl)")
    modelName: Optional[str] = Field(None, max_length=100)


class DbImportResponse(DiagramExportResponse):
    """The recovered class diagram, its deviations (``warnings``) and the trace of the recovery."""
    trace: Dict[str, Any] = Field(
        ..., description="Trace file (the frontend's TraceFile): one ModelExtraction from the database items to the "
                         "recovered elements. A fragment: the editor merges it into the project's trace.")


class DbResyncRequest(DbImportRequest):
    """Read the source again and merge what changed into the model the user has been editing."""
    base: Dict[str, Any] = Field(..., description="The class diagram model (``model`` of the response) as the last "
                                                  "import or re-sync left it")
    ours: Dict[str, Any] = Field(..., description="The class diagram model as it is now in the editor")


class ResyncConflict(BaseModel):
    """An element both the source and the user changed differently; the user's version is kept."""
    elementId: str
    name: Optional[str] = None


class ResyncChange(BaseModel):
    """One change of the source since the last import, by element id."""
    kind: str
    elementId: str
    name: str
    ownerId: Optional[str] = None
    detail: str = ""


class DbResyncResponse(DbImportResponse):
    """The merged class diagram, what changed in the source, and what needs a decision."""
    changes: List[ResyncChange] = Field(..., description="What changed in the source since the last import")
    conflicts: List[ResyncConflict] = Field(..., description="Elements changed on both sides; the user's is kept")
    unchanged: bool = Field(..., description="The source gave the same model as at the last import")
    origins: Dict[str, str] = Field(..., description="Per element id: ``source`` (as the last import made it) or "
                                                     "``manual`` (added or edited in the editor since)")
    recovery: Dict[str, Any] = Field(..., description="The source as just read: what the next re-sync takes as ``base``")
    migration: str = Field("", description="SQLite statements that bring a database generated from the last import's "
                                           "diagram to the merged one (comments for what needs a table rebuild)")


class DbDataMigrationRequest(BaseModel):
    """Copy the rows of one live database into another whose schema was generated from the reviewed model."""
    source: SecretStr = Field(..., description="URL of the database to read, such as mysql+pymysql://user:pw@host/db")
    target: SecretStr = Field(..., description="URL of the database to fill, e.g. postgresql+psycopg2://user:pw@host/db; "
                                               "its tables must exist and be empty")


class DbTableCopy(BaseModel):
    """What happened to one table."""
    table: str
    rowsSource: int
    rowsCopied: int
    rowsTarget: int
    skipped: Optional[str] = None


class DbDataMigrationResponse(BaseModel):
    """The outcome of a data migration: per-table counts and every warning (nothing is rejected silently)."""
    ok: bool = Field(..., description="Nothing failed and every table has as many rows in the target as in the source")
    tables: List[DbTableCopy]
    warnings: List[str]
    error: Optional[str] = Field(None, description="Set when the copy was rolled back; nothing was written")


class DbDataExportRequest(BaseModel):
    """The data of an imported database as a seed for the application generated from the reviewed class diagram."""
    kind: Literal["live", "ddl"] = Field(..., description="live: source is a database URL; ddl: the data is INSERTs")
    source: SecretStr = Field(..., description="The database URL, or the SQL text whose INSERT statements are loaded")
    dialect: Literal["mysql", "sqlite", "postgresql"] = Field("mysql", description="Dialect of the SQL text (kind=ddl)")
    diagram: Dict[str, Any] = Field(..., description="The class diagram the application is generated from")
    title: str = Field("Model", max_length=100)
    targetDialect: Literal["mysql", "sqlite", "postgresql"] = Field(
        "sqlite", description="sqlite: a ready seed.db; mysql / postgresql: seed.sql of INSERT statements")
