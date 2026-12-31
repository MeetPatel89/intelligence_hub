"""Every table the app keeps its own state in, defined once for SQLite, PostgreSQL and Azure SQL.

Four stores: the catalog (`CATALOG`), recorded runs (`RUNS`), conversations (`CONVERSATIONS`) and the saved source
schema with kept check results (`SNAPSHOT`). On SQLite each is a file; on a server they share one schema, which
also holds the word index (`SEARCH`).

Column types are chosen so the three databases compare and order text the same way:

- `Key` is a name, id or ref that is looked up, joined or range-scanned. It compares by code point everywhere
  (SQLite's own order, `COLLATE "C"`, a binary collation), so ids differ by case and a prefix scan
  (`store._under`) reads one range. SQL Server cannot index text of unbounded length, so a key holds at most
  `KEY_CHARS` characters there.
- `Label` is a short word that is filtered or indexed (a status, a kind).
- `Body` is text that is only stored and read back: JSON documents, descriptions, SQL.
- Times are ISO-8601 text written by the app, which sorts as time does.

`rowid` is the order rows were added in, which lists page by, newest first. SQLite has it on every table; the
servers get an identity column of the same name (`Rowid`).
"""
from __future__ import annotations

import sqlalchemy as sa
from sqlalchemy.dialects import mssql
from sqlalchemy.ext.compiler import compiles
from sqlalchemy.schema import CreateColumn

KEY_CHARS = 400
LABEL_CHARS = 64
_BINARY = "Latin1_General_100_BIN2"


def Key() -> sa.types.TypeEngine:
    return (sa.Unicode(KEY_CHARS).with_variant(sa.Text(), "sqlite")
            .with_variant(sa.Text(collation="C"), "postgresql")
            .with_variant(mssql.NVARCHAR(KEY_CHARS, collation=_BINARY), "mssql"))


def Label() -> sa.types.TypeEngine:
    return (sa.Unicode(LABEL_CHARS).with_variant(sa.Text(), "sqlite")
            .with_variant(sa.Text(collation="C"), "postgresql")
            .with_variant(mssql.NVARCHAR(LABEL_CHARS, collation=_BINARY), "mssql"))


def Body() -> sa.types.TypeEngine:
    return sa.Text().with_variant(mssql.NVARCHAR(None), "mssql")  # NVARCHAR(max)


def Time() -> sa.types.TypeEngine:
    return Label()


def Rowid() -> sa.Column:
    """The order rows were added in. Never written by the app."""
    return sa.Column("rowid", sa.BigInteger, sa.Identity(), nullable=False, info={"sqlite_rowid": True})


@compiles(CreateColumn, "sqlite")
def _sqlite_has_rowid(element, compiler, **kw):
    # SQLite gives every table a rowid: declaring the column would shadow it with an empty one.
    if element.element.info.get("sqlite_rowid"):
        return None
    return compiler.visit_create_column(element, **kw)


def columns(table: sa.Table) -> list[sa.Column]:
    """A table's columns as a row of it is read: without `rowid`, which only says where the row comes."""
    return [column for column in table.c if column.name != "rowid"]


def _table(metadata: sa.MetaData, name: str, *items, key: tuple[str, ...] = ()) -> sa.Table:
    """A table whose primary key is not the clustered index on SQL Server, where a clustered key is limited
    to 900 bytes and these keys are text."""
    if key:
        items = (*items, sa.PrimaryKeyConstraint(*key, mssql_clustered=False))
    return sa.Table(name, metadata, *items)


def _col(name: str, kind=Body, **options) -> sa.Column:
    return sa.Column(name, kind() if callable(kind) else kind, **options)


# ---------------------------------------------------------------- catalog

CATALOG = sa.MetaData()

meta = _table(CATALOG, "meta", _col("key", Key), _col("value"), key=("key",))
elements = _table(
    CATALOG, "elements", _col("kind", Label), _col("id", Key), _col("body"), _col("revision", sa.Integer),
    _col("version", sa.Integer), _col("updated_at", Time), _col("updated_by", Key), Rowid(), key=("kind", "id"))
element_history = _table(
    CATALOG, "element_history", _col("kind", Label), _col("id", Key), _col("revision", sa.Integer),
    _col("version", sa.Integer), _col("body"), _col("change_set_id", Key), _col("changed_at", Time),
    _col("changed_by", Key), Rowid())
versions = _table(
    CATALOG, "versions", _col("version", sa.Integer, autoincrement=False), _col("change_set_id", Key), _col("title"),
    _col("published_at", Time), _col("published_by", Key), key=("version",))
change_sets = _table(
    CATALOG, "change_sets", _col("id", Key), _col("title"), _col("description"), _col("status", Label),
    _col("created_by", Key), _col("created_at", Time), _col("base_version", sa.Integer),
    _col("published_version", sa.Integer), _col("waiver"), _col("reviews"), Rowid(), key=("id",))
proposals = _table(
    CATALOG, "proposals", _col("id", Key), _col("change_set_id", Key), _col("seq", sa.Integer), _col("kind", Label),
    _col("element_id", Key), _col("before"), _col("after"), _col("changes"), _col("summary"), _col("channel", Label),
    _col("author", Key), _col("evidence"), _col("needs_confirmation_by", Label), _col("status", Label), _col("reason"),
    _col("decided_by", Key), _col("created_at", Time), _col("conflict"), key=("id",))
certifications = _table(
    CATALOG, "certifications", _col("kind", Label), _col("element_id", Key), _col("aspect", Label),
    _col("revision", sa.Integer), _col("by", Key), _col("at", Time), _col("deps"), key=("kind", "element_id", "aspect"))
questions = _table(
    CATALOG, "questions", _col("id", Key), _col("about", Key), _col("asked_by", Key), _col("ask_role", Label),
    _col("text"), _col("options"), _col("evidence"), _col("blocking", sa.Integer), _col("status", Label),
    _col("answer"), _col("answered_by", Key), _col("change_set_id", Key), _col("created_at", Time), _col("action"),
    Rowid(), key=("id",))
corrections = _table(
    CATALOG, "corrections", _col("id", Key), _col("reported_by", Key), _col("question"), _col("trace"),
    _col("step_index", sa.Integer), _col("element", Key), _col("category", Label), _col("observed"),
    _col("expected"), _col("triage"), _col("change_set_id", Key), _col("tests_added"), _col("status", Label),
    _col("created_at", Time), _col("resolved_version", sa.Integer), _col("acknowledged", sa.Integer), Rowid(),
    key=("id",))
decisions = _table(
    CATALOG, "decisions", _col("id", Key), _col("element", Key), _col("type", Label), _col("text"), _col("ref", Key),
    _col("author", Key), _col("created_at", Time), _col("snapshot"), Rowid(), key=("id",))
renames = _table(
    CATALOG, "renames", _col("change_set_id", Key), _col("old_ref", Key), _col("new_ref", Key), Rowid(),
    key=("change_set_id", "old_ref"))
assistant_runs = _table(
    CATALOG, "assistant_runs", _col("id", Key), _col("change_set_id", Key), _col("author", Key), _col("domain", Key),
    _col("mode", Label), _col("selection"), _col("model", Key), _col("prompt_digest", Key), _col("proposals"),
    _col("questions"), _col("budget"), _col("created_at", Time), key=("id",))
proposal_outcomes = _table(
    CATALOG, "proposal_outcomes", _col("proposal_id", Key), _col("decision", Label), _col("edited", sa.Integer),
    _col("reason"), _col("decided_at", Time), key=("proposal_id",))
layouts = _table(
    CATALOG, "layouts", _col("domain", Key), _col("positions", nullable=False), _col("updated_by", Key),
    _col("updated_at", Time), key=("domain",))
# What was published without a person accepting it (`store.unreviewed`): one row per reference, a dataset's
# fields each with their own. `element` is the object the reference belongs to, so one object's marks are found,
# counted and removed by a plain column. `origin` is where the definition came from (`store.ORIGINS`),
# `written` the attributes a model wrote and `given` those a data dictionary gave, each as JSON.
unreviewed = _table(
    CATALOG, "unreviewed", _col("kind", Label), _col("element_id", Key), _col("element", Key, nullable=False),
    _col("origin", Label, nullable=False), _col("written"), _col("given"), _col("import_id", Key),
    _col("at", Time, nullable=False), key=("kind", "element_id"))
# What was brought into the catalog in one go (`ihub_semantic.imports`): a data dictionary, or text a model wrote
# for definitions that had none. `fill_state`, `fill`, `run_token` and `beat_at` are the model's job on it:
# how far it is, and which worker holds it.
imports = _table(
    CATALOG, "imports", _col("id", Key), _col("kind", Label, nullable=False), _col("title"),
    _col("created_by", Key), _col("created_at", Time, nullable=False), _col("options", nullable=False),
    _col("summary", nullable=False), _col("change_set_id", Key), _col("version", sa.Integer),
    _col("fill_state", Label), _col("fill"), _col("run_token", Key), _col("beat_at", Time), Rowid(), key=("id",))

# Every lookup by something other than a primary key has an index, so none scans a table that grows with use.
# Lists are read newest first by rowid within a filter: on SQLite an index ends with the rowid by itself, on the
# servers it is named.
sa.Index("element_history_element", element_history.c.kind, element_history.c.id, element_history.c.revision.desc())
sa.Index("element_history_version", element_history.c.version, element_history.c.kind, element_history.c.id)
sa.Index("element_history_deleted", element_history.c.kind, element_history.c.id, element_history.c.revision,
         sqlite_where=element_history.c.body.is_(None), postgresql_where=element_history.c.body.is_(None),
         mssql_where=element_history.c.body.is_(None))
sa.Index("proposals_change_set", proposals.c.change_set_id, proposals.c.seq)
sa.Index("questions_change_set", questions.c.change_set_id)
sa.Index("corrections_change_set", corrections.c.change_set_id, corrections.c.status)
sa.Index("assistant_runs_domain", assistant_runs.c.domain, assistant_runs.c.created_at)
sa.Index("unreviewed_element", unreviewed.c.kind, unreviewed.c.element)
# A list filtered by one of these columns is read newest first within the value, by rowid. On SQLite an index
# ends with the rowid by itself and cannot name it, so `sqlite_columns` is what the index holds there.
for _name, _owner, _column in [
        ("change_sets_by_status", change_sets, "status"), ("questions_by_status", questions, "status"),
        ("questions_about", questions, "about"), ("corrections_by_status", corrections, "status"),
        ("corrections_by_reporter", corrections, "reported_by"), ("decisions_by_element", decisions, "element"),
        ("imports_by_fill", imports, "fill_state")]:
    sa.Index(_name, _owner.c[_column], _owner.c.rowid, info={"sqlite_columns": (_column,)})
# Tables with a rowid are stored in its order on the servers, as SQLite stores them.
for _owner in (elements, element_history, change_sets, questions, corrections, decisions, renames, imports):
    sa.Index(f"{_owner.name}_rowid", _owner.c.rowid, unique=True, mssql_clustered=True, info={"sqlite_columns": ()})

studio_sessions = _table(
    CATALOG, "studio_sessions", _col("id", Key), _col("domain", Key, nullable=False), _col("title", nullable=False),
    _col("owner", Key, nullable=False), _col("request_key", Key, nullable=False),
    _col("request_hash", Key, nullable=False), _col("context", nullable=False), _col("state", Label, nullable=False),
    _col("revision", sa.Integer, nullable=False), _col("base_version", sa.Integer, nullable=False),
    _col("cs_id", Key), _col("run_token", Key), _col("attempts", sa.Integer, nullable=False, server_default="0"),
    _col("findings", nullable=False, server_default="[]"), _col("decisions", nullable=False, server_default="[]"),
    _col("report"), _col("approval"), _col("created_at", Time, nullable=False),
    _col("updated_at", Time, nullable=False), _col("error"), Rowid(),
    sa.UniqueConstraint("owner", "request_key", name="studio_sessions_request"), key=("id",))
studio_artifacts = _table(
    CATALOG, "studio_artifacts", _col("id", Key), _col("connection", Key, nullable=False),
    _col("dialect", Label, nullable=False), _col("sql", nullable=False), key=("id",))
studio_items = _table(
    CATALOG, "studio_items", _col("session_id", Key), _col("artifact", Key), _col("questions", nullable=False),
    _col("analysis"), _col("metadata"), _col("inference"), Rowid(), key=("session_id", "artifact"))
studio_holdouts = _table(
    CATALOG, "studio_holdouts", _col("session_id", Key), _col("artifact", Key), _col("cases", nullable=False),
    key=("session_id", "artifact"))
studio_annotations = _table(
    CATALOG, "studio_annotations", _col("session_id", Key), _col("artifact", Key),
    _col("label", nullable=False, server_default=""), _col("description", nullable=False, server_default=""),
    _col("ai_context", nullable=False, server_default=""), key=("session_id", "artifact"))
studio_expectations = _table(
    CATALOG, "studio_expectations", _col("session_id", Key), _col("artifact", Key), _col("spec", nullable=False),
    key=("session_id", "artifact"))
studio_changesets = _table(
    CATALOG, "studio_changesets", _col("cs_id", Key), _col("session_id", Key, nullable=False), key=("cs_id",))
studio_selections = _table(
    CATALOG, "studio_selections", _col("session_id", Key), _col("draft_revision", Key, nullable=False),
    _col("roots", nullable=False), _col("candidates", nullable=False), _col("staged", nullable=False),
    key=("session_id",))
studio_selected_proposals = _table(
    CATALOG, "studio_selected_proposals", _col("proposal_id", Key), _col("session_id", Key, nullable=False),
    key=("proposal_id",))
studio_events = sa.Table(
    "studio_events", CATALOG, sa.Column("seq", sa.Integer, primary_key=True, autoincrement=True),
    _col("session_id", Key, nullable=False), _col("revision", sa.Integer, nullable=False),
    _col("event", Label, nullable=False), _col("actor", Key, nullable=False), _col("at", Time, nullable=False),
    _col("data", nullable=False), sqlite_autoincrement=True)
studio_releases = _table(
    CATALOG, "studio_releases", _col("version", sa.Integer), _col("query_id", Key),
    _col("signature", Key, nullable=False), _col("schema_hash", Key, nullable=False),
    _col("session_id", Key, nullable=False), key=("version", "query_id"))
sa.Index("studio_events_session", studio_events.c.session_id, studio_events.c.seq)
for _owner in (studio_sessions, studio_items):
    sa.Index(f"{_owner.name}_rowid", _owner.c.rowid, unique=True, mssql_clustered=True, info={"sqlite_columns": ()})
sa.Index("studio_releases_query", studio_releases.c.query_id, studio_releases.c.signature)

model_calls = sa.Table(
    "model_calls", CATALOG, sa.Column("id", sa.Integer, primary_key=True, autoincrement=True),
    _col("run_id", Key, nullable=False), _col("feature", Label, nullable=False),
    _col("operation", Label, nullable=False), _col("model", Key, nullable=False), _col("author", Key),
    _col("domain", Key), _col("raw_estimate", sa.Integer, nullable=False),
    _col("estimated_input", sa.Integer, nullable=False), _col("method", Label, nullable=False),
    _col("factor", sa.Float, nullable=False), _col("opaque_messages", sa.Integer, nullable=False),
    _col("opaque_tokens", sa.Integer, nullable=False), _col("anchored", sa.Integer, nullable=False),
    _col("retention_sample", sa.Float), _col("usage_source", Label, nullable=False),
    _col("input_tokens", sa.Integer), _col("output_tokens", sa.Integer), _col("cached_input_tokens", sa.Integer),
    _col("cache_write_tokens", sa.Integer), _col("reasoning_tokens", sa.Integer),
    _col("unattributed_tokens", sa.Integer), _col("execution_tokens", sa.Integer, nullable=False),
    _col("input_error", sa.Integer), _col("cost_micro_usd", sa.BigInteger),
    _col("cost_estimated", sa.Integer, nullable=False), _col("request_bytes", sa.BigInteger, nullable=False),
    _col("response_bytes", sa.BigInteger, nullable=False), _col("attempts", sa.Integer, nullable=False),
    _col("duration_ms", sa.Float, nullable=False), _col("error"), _col("created_at", Time, nullable=False))
sa.Index("model_calls_calibration", model_calls.c.model, model_calls.c.operation, model_calls.c.method,
         model_calls.c.id.desc())
sa.Index("model_calls_run", model_calls.c.run_id, model_calls.c.id)
sa.Index("model_calls_domain", model_calls.c.domain, model_calls.c.id)

# What each person chose to run their own model calls on (`ihub_semantic.chat_choice`): one row a person.
chat_choices = _table(
    CATALOG, "chat_choices", _col("person", Key), _col("provider", Label, nullable=False),
    _col("model", Key, nullable=False), _col("updated_at", Time, nullable=False), key=("person",))

# What a person connected of their own to a provider the application offers them, such as their GitHub Copilot
# (`ihub_semantic.connections`). `access` and `refresh` are written by the application already encrypted.
# `stamp` changes with every write, and `lease` names the one caller renewing the pair until `lease_until`.
connections = _table(
    CATALOG, "connections", _col("person", Key), _col("provider", Label), _col("login", Key),
    _col("access", nullable=False), _col("refresh"), _col("expires_at", Time), _col("refresh_expires_at", Time),
    _col("stamp", Key, nullable=False), _col("lease", Key), _col("lease_until", Time),
    _col("updated_at", Time, nullable=False), key=("person", "provider"))

# What a sync read of a repository's agents, skills and instructions (`ihub_semantic.asset_store`). It is made from
# Git and can be read again. `asset_repositories` has one row a repository: the snapshot in use, how the last sync
# ended, and which sync holds the row (`lease`) until `lease_until`. `asset_snapshots` has the last few complete
# readings, and `assets` what each one found. Kind, path and item name an asset, and `key` is a digest of the
# three, which together are longer than SQL Server indexes. `place` is where it comes in a list.
asset_repositories = _table(
    CATALOG, "asset_repositories", _col("id", Key), _col("snapshot", Key), _col("lease", Key), _col("lease_until", Time),
    _col("tried_at", Time), _col("tried_by", Key), _col("error_kind", Label), _col("error"), key=("id",))
asset_snapshots = _table(
    CATALOG, "asset_snapshots", _col("id", Key), _col("repository", Key, nullable=False), _col("branch", Key, nullable=False),
    _col("commit_sha", Key, nullable=False), _col("profile", Label, nullable=False), _col("read_at", Time, nullable=False),
    _col("read_by", Key), _col("changes", nullable=False), _col("problems", nullable=False), Rowid(), key=("id",))
assets = _table(
    CATALOG, "assets", _col("snapshot", Key), _col("key", Key), _col("place", Key, nullable=False),
    _col("kind", Label, nullable=False), _col("state", Label, nullable=False), _col("path", Key, nullable=False),
    _col("item", Key, nullable=False), _col("name", Key, nullable=False), _col("digest", Key, nullable=False),
    _col("description", nullable=False), _col("detail", nullable=False), _col("problems", nullable=False),
    _col("body", nullable=False), key=("snapshot", "key"))
sa.Index("asset_snapshots_repository", asset_snapshots.c.repository, asset_snapshots.c.rowid,
         info={"sqlite_columns": ("repository",)})
sa.Index("asset_snapshots_rowid", asset_snapshots.c.rowid, unique=True, mssql_clustered=True, info={"sqlite_columns": ()})

# Revision counters in `meta`, raised on every write to the tables a model is built from, by any connection or
# process. A model read is cached under the counters it was read at (`store.published_model`).
COUNTERS = {"elements_revision": ("elements", "versions"), "proposals_revision": ("proposals",)}

# ---------------------------------------------------------------- runs

RUNS = sa.MetaData()

agent_runs = _table(
    RUNS, "agent_runs", _col("id", Key), _col("agent", Label, nullable=False), _col("status", Label, nullable=False),
    _col("started_at", Time, nullable=False), _col("duration_ms", sa.Float), _col("author", Key), _col("role", Label),
    _col("domain", Key), _col("change_set_id", Key), _col("session_id", Key), _col("model", Key),
    _col("model_calls", sa.Integer, nullable=False, server_default="0"),
    _col("tool_calls", sa.Integer, nullable=False, server_default="0"),
    _col("tool_errors", sa.Integer, nullable=False, server_default="0"), _col("input_tokens", sa.BigInteger),
    _col("output_tokens", sa.BigInteger), _col("execution_tokens", sa.BigInteger, nullable=False, server_default="0"),
    _col("cost_micro_usd", sa.BigInteger), _col("error"), _col("title"), _col("content_state", Label, nullable=False),
    _col("meta", sa.LargeBinary), key=("id",))
run_content = _table(RUNS, "run_content", _col("run_id", Key), _col("body", sa.LargeBinary, nullable=False),
                     key=("run_id",))
sa.Index("agent_runs_started", agent_runs.c.started_at.desc())
sa.Index("agent_runs_agent", agent_runs.c.agent, agent_runs.c.started_at.desc())
sa.Index("agent_runs_session", agent_runs.c.session_id, agent_runs.c.started_at)

# ---------------------------------------------------------------- conversations

CONVERSATIONS = sa.MetaData()

conversations = sa.Table(
    "conversations", CONVERSATIONS, sa.Column("pk", sa.Integer, primary_key=True, autoincrement=True),
    _col("author", Key, nullable=False), _col("agent", Label, nullable=False), _col("id", Key, nullable=False),
    _col("started_at", Time, nullable=False), _col("updated_at", Time, nullable=False),
    sa.UniqueConstraint("author", "agent", "id", name="conversations_named"))
conversation_turns = _table(
    CONVERSATIONS, "conversation_turns", _col("conversation", sa.Integer, autoincrement=False),
    _col("seq", sa.Integer, autoincrement=False), _col("key", Key, nullable=False),
    _col("attempt", sa.Integer, nullable=False, server_default="1"), _col("run_id", Key),
    _col("status", Label, nullable=False), _col("domain", Key), _col("asked_at", Time, nullable=False),
    _col("question", nullable=False), _col("answer"), _col("plan"), _col("outcome", Label),
    _col("row_count", sa.BigInteger), _col("continued", sa.Integer, nullable=False, server_default="0"),
    sa.UniqueConstraint("conversation", "key", name="conversation_turns_key"), key=("conversation", "seq"))
sa.Index("conversations_updated", conversations.c.updated_at)
# A person's investigations (`investigation.history`), kept and deleted as their conversations are. `key` is the
# page's own for one press of Run, `asked` a digest of what it sent, and `ends_by` when a run that has not ended was
# cut off.
investigations = _table(
    CONVERSATIONS, "investigations", _col("id", Key), _col("author", Key, nullable=False), _col("key", Label, nullable=False),
    _col("asked", Label, nullable=False), _col("ref", Key, nullable=False), _col("label", nullable=False),
    _col("repository", Key, nullable=False), _col("agent", nullable=False), _col("status", Label, nullable=False),
    _col("started_at", Time, nullable=False), _col("ends_by", Time, nullable=False), _col("question", nullable=False),
    _col("body", nullable=False), Rowid(), sa.UniqueConstraint("author", "key", name="investigations_key"), key=("id",))
sa.Index("investigations_author", investigations.c.author, investigations.c.rowid, info={"sqlite_columns": ("author",)})
sa.Index("investigations_started", investigations.c.started_at)
sa.Index("investigations_rowid", investigations.c.rowid, unique=True, mssql_clustered=True, info={"sqlite_columns": ()})

# ---------------------------------------------------------------- schema snapshot and kept check results

SNAPSHOT = sa.MetaData()

objects = _table(
    SNAPSHOT, "objects", _col("source", Key), _col("key", Key), _col("name", Key, nullable=False),
    _col("kind", Label, nullable=False), _col("fingerprint", Key, nullable=False), _col("body", nullable=False),
    _col("extra", nullable=False), key=("source", "key"))
state = _table(SNAPSHOT, "state", _col("source", Key), _col("body", nullable=False), key=("source",))
results = _table(
    SNAPSHOT, "results", _col("source", Key), _col("key", Key), _col("ref", Key, nullable=False),
    _col("body", nullable=False), _col("checked_at", Time, nullable=False), key=("source", "key"))

# ---------------------------------------------------------------- word index

# The words of search cards on a server (`storage.fulltext`). SQLite keeps them in an FTS5 file instead. Nothing
# here is authored: it is made from the catalog and the source schema, and made again when emptied.
SEARCH = sa.MetaData()

# One row per distinct text, under a digest of it. The three fields are its words as `ihub_retrieval.analysis`
# read them, and the database's full-text index is over them. `written` is when the row was added.
search_texts = _table(
    SEARCH, "search_texts", _col("key", Key), _col("names", nullable=False), _col("body", nullable=False),
    _col("examples", nullable=False), _col("written", Time, nullable=False), Rowid(), key=("key",))
sa.Index("search_texts_rowid", search_texts.c.rowid, unique=True)  # SQL Server's full-text index is keyed by it
sa.Index("search_texts_written", search_texts.c.written)
# How many texts hold each word, kept with the texts in one transaction.
search_words = _table(SEARCH, "search_words", _col("term", Key), _col("holders", sa.BigInteger, nullable=False),
                      key=("term",))
# The three-letter runs of each word, to find the words spelt like a misspelt one.
search_grams = _table(SEARCH, "search_grams", _col("gram", Label), _col("term", Key), key=("gram", "term"))
# One row: the texts held, the words of each field over all of them, the texts that have each field, and
# `revision`, which every write raises: an app instance that keeps the index in memory reads it to learn that
# another instance wrote, and then reads the rows after the last `rowid` it has seen.
search_totals = _table(
    SEARCH, "search_totals", _col("one", sa.Integer, autoincrement=False),
    *(_col(name, sa.BigInteger, nullable=False) for name in ("documents", "names", "body", "examples", "named",
                                                             "bodied", "exampled", "revision")), key=("one",))

# ---------------------------------------------------------------- layout versions

# The layout version of each store that keeps one, where SQLite files used `PRAGMA user_version`.
VERSIONS = sa.MetaData()
store_versions = _table(VERSIONS, "store_versions", _col("store", Label), _col("version", sa.Integer, nullable=False),
                        key=("store",))
