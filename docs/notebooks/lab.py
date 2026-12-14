"""The workbench of the retrieval notebooks: a catalog to search, the models to search it with, tables to show.

    import lab
    session = lab.open("sample:licensing", change_set=lab.SAMPLE_DRAFT)
    found = session.search("active licenses in Ohio")
    lab.table(found["stages"]["fused"])

Call `open` before importing `ihub_semantic` yourself. The library reads where to keep its state once, when it
is first imported, and `open` points it at a temporary directory of the lab's own (or, if the library was
imported first, refuses unless that process may only open stores made for tests). Everything the lab writes is
there: its catalog store, the usage of its model calls, its word index and vectors. The directory goes when the
process ends.

Catalogs, as `open(catalog, change_set=)` takes them:

    sample:licensing   The licensing sample, seeded into the lab's store with its source database. Its change sets
                       are that store's: `SAMPLE_DRAFT` makes one that edits a field, so a draft can be searched
                       beside what is published, as the UI does.
    sample:clinvar     The ClinVar sample's catalog, built in memory. Published only, without source tables.
    sample:scale       A generated catalog over 59 source tables, built in memory, with the tables' cards.
    configured         The catalog your `.env` names, published or one of its change sets (`Lab.change_sets`). A
                       separate process that may only read copies it out (`export`), with the source tables as
                       last saved: the lab never opens that store, and the source database is not asked.

Models. By default nothing leaves the machine. Vectors come from `StandInEmbedder`, latent semantic analysis fitted
on the catalog's own cards, and the chat model is `StandInChat`, which answers with the rule-based planner's plan
and keeps every request it is sent. Word scores, fusion and everything after them are the application's own
code; the vector scores are the stand-in's, not a real model's. `use_configured_models=True` uses the embedding and
chat models your `.env` selects instead, which sends card texts and questions to that provider. Cards without a
vector are counted first, and the lab stops when more than `embed_limit` would be embedded.
"""
from __future__ import annotations

import argparse
import atexit
from collections.abc import Iterable, Mapping, Sequence
from contextlib import ExitStack, contextmanager
import hashlib
import html
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[1]
SAMPLES = ("sample:licensing", "sample:clinvar", "sample:scale")
CONFIGURED = "configured"
# The change set `open` makes in the licensing sample: one field described in other words.
SAMPLE_DRAFT = "sample-draft"
# Cards the configured embedding model may be asked to embed before the lab stops and says how many.
EMBED_LIMIT = 500
# `ihub_semantic.scratch.MARKER`: a directory holding it may be emptied.
MARKER = ".ihub-disposable"
# The environment this process started with, before `open` pointed the library elsewhere. `export` runs with it.
_STARTED = dict(os.environ)
_STORE_KEYS = ("CATALOG_STORE_DSN", "CATALOG_STORE_SCHEMA", "CATALOG_STORE_AZURE_AUTH", "CATALOG_STORE_AZURE_SERVER",
               "CATALOG_STORE_AZURE_DATABASE")
_MODEL_KEYS = ("IHUB_CHAT_MODEL", "IHUB_EMBEDDING_MODEL", "LLM_MODEL", "EMBEDDING_MODEL")
_USER = {"name": "lab", "role": "developer"}


class ReadOnly(RuntimeError):
    """A statement that would change the configured catalog's store was about to be sent."""


class TooMuchToEmbed(RuntimeError):
    """More cards lack a vector than the configured embedding model may be asked to embed."""


# ------------------------------------------------------------------------------------------------ opening

def open(catalog: str = "sample:licensing", *, change_set: str | None = None, domain: str | None = None,
         use_configured_models: bool = False, embed_limit: int = EMBED_LIMIT) -> "Lab":
    """A catalog to search, with its word index filled and its cards embedded.

    `change_set` searches that change set's draft: an id from `Lab.change_sets`, or `SAMPLE_DRAFT` in the
    licensing sample. `domain` limits searches to one domain, as choosing a domain in the UI does."""
    if catalog not in (*SAMPLES, CONFIGURED):
        raise ValueError(f"Choose one of {', '.join((*SAMPLES, CONFIGURED))}, not {catalog!r}.")
    if change_set and catalog in ("sample:clinvar", "sample:scale"):
        raise ValueError(f"{catalog} is built in memory and published only: it has no change sets.")
    if change_set == SAMPLE_DRAFT and catalog != "sample:licensing":
        raise ValueError("SAMPLE_DRAFT is made in the licensing sample. Pick a change set from Lab.change_sets.")
    _prepare()
    if use_configured_models:
        _model_settings()
    return Lab(catalog, change_set, domain, use_configured_models, embed_limit)


def _prepare() -> None:
    """Point `ihub_semantic` at a temporary directory of the lab's own, before it is imported."""
    if "ihub_semantic.config" in sys.modules:
        from ihub_semantic import scratch
        if not scratch.testing():
            raise RuntimeError("ihub_semantic was imported before lab.open(), so it would keep its state where your "
                               ".env says. Restart the kernel and call lab.open() first.")
        return  # a process that may only open stores made for tests, such as a test of the lab
    directory = Path(tempfile.mkdtemp(prefix="ihub-lab-"))
    (directory / MARKER).write_text("Made by the retrieval notebooks. Everything here may be deleted.\n",
                                    encoding="utf-8")
    atexit.register(shutil.rmtree, directory, ignore_errors=True)
    os.environ.pop("CATALOG_HOME", None)
    os.environ.update({"CATALOG_TESTING": "1", "CATALOG_DATA_DIR": str(directory), "CATALOG_PROFILE": "licensing",
                       "CATALOG_SOURCE": "sqlite", "CATALOG_STORE": "sqlite"})
    for key in (*_STORE_KEYS, *_MODEL_KEYS):
        os.environ[key] = ""


def _model_settings() -> None:
    """The model settings this process started with, then those of `.env` it did not have, as the app reads
    them. Settings of where the catalog is kept (`CATALOG_*`) stay the lab's own."""
    from dotenv import dotenv_values
    found = {key: value for key, value in _STARTED.items() if not key.startswith("CATALOG_")}
    if _STARTED.get("PYTEST_VERSION") or _STARTED.get("CATALOG_TESTING"):
        os.environ.update(found)  # a process running tests never reads .env
        return
    for key, value in dotenv_values(ROOT / ".env").items():
        if not key.startswith("CATALOG_") and value is not None:
            found.setdefault(key, value)
    os.environ.update(found)


# ------------------------------------------------------------------------------------------------ the lab

class Lab:
    """One catalog opened for searching. Attributes:

    `model`        the model searched: published, or the change set's draft
    `published`    the published model, to compare a draft with
    `tables`       the source tables whose cards are searched
    `change_set`   the change set searched, or None
    `change_sets`  the change sets the catalog has, newest first
    `documents`    every card of `model` and `tables` (`retrieval.documents`)
    `services`     the models, vector store and word index searches use (`ai.Services`)
    `notes`        what differs from a running server, in words"""

    def __init__(self, catalog: str, change_set: str | None, domain: str | None, use_configured_models: bool,
                 embed_limit: int):
        from ihub_semantic import retrieval
        self.catalog, self.domain, self.notes = catalog, domain, []
        self._stack = ExitStack()
        self._vectors: Path | None = None
        self._words: list | None = None  # the configured store's word index, as records
        self._question: str | None = None
        self.published, self.model, self.tables, self.change_set, self.change_sets, self.conflicts = (
            self._load(catalog, change_set))
        self.documents = retrieval.documents(self.model, self.tables)
        self.services = self._services(use_configured_models, embed_limit)

    def close(self) -> None:
        self._stack.close()

    # ---------------------------------------------------------------- what is searched

    def _load(self, catalog: str, change_set: str | None):
        from ihub_semantic import db, evaluate_search, seed, store
        if catalog == "sample:licensing":
            seed.reset()
            published = store.published_model()
            tables = list(db.source_schema())
            if change_set == SAMPLE_DRAFT:
                change_set = _sample_draft(published)
            if change_set and store.get_change_set(change_set) is None:
                raise ValueError(f"The licensing sample has no change set {change_set!r}: see Lab.change_sets.")
            model, conflicts = store.draft_model(change_set)
            return published, model, tables, change_set, store.list_change_sets(), conflicts
        found = export(change_set) if catalog == CONFIGURED else None
        store.clear()  # the lab's store holds no catalog of its own: certifications, proposals and decisions are none
        self.notes.append("The assistant's context reads certifications, proposals, open questions and decisions "
                          "from the lab's own store, which holds none for this catalog.")
        if found is not None:
            from ihub_semantic.model import Model
            published = Model(found["published"], found["version"])
            model = Model(found["draft"], None) if change_set else published
            self._vectors = Path(found["vectors"])
            if found["words"] is not None:
                from ihub_core import TextRecord
                self._words = [TextRecord(*record) for record in found["words"]]
            for note in (found["source_note"], found["words_note"]):
                if note:
                    self.notes.append(note)
            return published, model, found["tables"], change_set, found["change_sets"], found["conflicts"]
        model, tables = evaluate_search.catalogs()[catalog.partition(":")[2]]
        return model, model, list(tables), None, [], []

    def _services(self, use_configured_models: bool, embed_limit: int):
        from ihub_retrieval import MemoryIndex, index_documents, missing
        from ihub_semantic import accounting, ai, indexing, retrieval
        docs = [doc for corpus in retrieval.corpora(self.model, self.tables) for doc in corpus.documents()]
        words = MemoryIndex()
        if self._words:  # the configured store's index first, so words count as its server counts them
            words.add(self._words)
        indexing.write_words(docs, words)
        chat, embedder, vectors, namespace = StandInChat(self), None, None, "lab"
        if use_configured_models:
            from catalog_api.settings import Settings
            from catalog_api.wiring import open_services
            given = self._stack.enter_context(open_services(Settings.from_env()))
            if given.chat is not None:
                chat = Recorded(given.chat)
            else:
                self.notes.append("No chat model is configured: the stand-in answers the planner.")
            if given.embedder is not None:
                embedder, vectors, namespace = given.embedder, given.store, given.embedding_namespace
                if self._vectors is not None and self._vectors.is_dir():
                    from ihub_vectorstore import NumpyVectorStore
                    vectors = Overlay(NumpyVectorStore(self._vectors), vectors)
            else:
                self.notes.append("No embedding model is configured: vectors come from the stand-in.")
        if embedder is None:
            from ihub_vectorstore import InMemoryVectorStore
            embedder, vectors = StandInEmbedder(doc.text for doc in docs), InMemoryVectorStore()
            self.notes.append("Vectors come from the stand-in (latent semantic analysis of the catalog's cards), so "
                              "vector scores are not a real model's.")
        services = ai.Services(chat, embedder, vectors, embedding_namespace=namespace, words=words,
                               index=_Tables(self.tables))
        with ai.use(services):
            lacking = missing(docs, embedder=services.embedder, store=vectors, namespace=namespace)
            if use_configured_models and not isinstance(embedder, StandInEmbedder) and len(lacking) > embed_limit:
                raise TooMuchToEmbed(
                    f"{len(lacking)} cards have no vector of {embedder.model_id}, more than embed_limit "
                    f"({embed_limit}). Embedding them sends their text to the provider and is charged: raise "
                    "embed_limit to go ahead, or let the app's indexer embed them first.")
            with accounting.run("indexing"):
                index_documents(lacking, embedder=services.embedder, store=vectors, namespace=namespace)
        return services

    @contextmanager
    def use(self):
        """Run `ihub_semantic` code in a cell with this lab's models, vector store and word index."""
        from ihub_semantic import ai
        with ai.use(self.services):
            yield self

    # ---------------------------------------------------------------- the steps

    def search(self, question: str, *, kinds: list[str] | None = None, limit: int = 8, dense: bool = True,
               anchor: str | None = None, domain: str | None = None, tables: list[dict] | None = None) -> dict:
        """`retrieval.search` as the app calls it, with `stages`: what each stage produced."""
        from ihub_semantic import retrieval
        with self.use():
            return retrieval.search(self.model, question, domain=domain or self.domain, kinds=kinds, limit=limit,
                                    tables=self.tables if tables is None else tables, dense=dense, anchor=anchor,
                                    explain=True)

    def verified(self, question: str):
        """Whether a verified query answers the question as asked, or which come close
        (`studio.consumption.select_recipe`)."""
        from ihub_semantic.studio.consumption import select_recipe
        with self.use():
            return select_recipe(question, self.model, self._domain(), drafts=self.change_set is not None)

    def datasets(self, question: str) -> dict:
        """The datasets ranked for a question and the one chosen (`routing.rank_datasets`)."""
        from ihub_semantic import routing
        with self.use():
            return routing.rank_datasets(question, self.model, self._domain())

    def catalog_context(self, question: str, ranking: dict | None = None) -> tuple[str, list[str]]:
        """The catalog text the planner shows the chat model, and the datasets it describes in full
        (`cards.planner_context`)."""
        from datetime import date
        from ihub_semantic import cards, refs
        ranking = ranking or self.datasets(question)
        ranked = [refs.parse(c["ref"])[1] for c in ranking["candidates"]]
        with self.use():
            return cards.planner_context(self.model, self._domain(), ranked, date.today().isoformat(),
                                         question=question, matched=ranking.get("matched") or ())

    def plan(self, question: str) -> dict:
        """Plan a question with the chat model, as Ask does (`planner.plan_question`). Returns the plan, or
        `declined` with the reason, and `request`: the messages as the chat model was sent them."""
        from ihub_semantic import planner
        self._question = question
        sent = len(getattr(self.services.chat, "requests", ()))
        with self.use():
            try:
                planned = planner.plan_question(question, self.model, self._domain(), prefer_llm=True)
            except planner.Unanswerable as exc:
                planned = {"declined": str(exc), "llm": exc.trace, "planner": exc.planner}
        requests = getattr(self.services.chat, "requests", [])[sent:]
        planned["request"] = [{"role": m.role, "text": m.text} for m in requests[0].messages] if requests else None
        return planned

    def assistant_context(self, message: str, selection: dict | None = None) -> dict:
        """The modeling assistant's prompt for one message (`assistant.build_context`): its sections in priority
        order, what was left out to fit, and the catalog candidates the search found. `selection` is what the
        person has open, as {"kind": "dataset", "id": "licenses"}."""
        from ihub_semantic import assistant
        with self.use():
            return assistant.build_context(selection, self.change_set, self.model, _USER,
                                           [{"role": "user", "content": message}])

    def search_tool(self, query: str, kinds: list[str] | None = None) -> dict:
        """What the assistant's `search_catalog` tool returns for a query, with its stages."""
        return self.search(query, kinds=kinds, limit=20)

    def _domain(self) -> str | None:
        return self.domain or self.model.default_domain()


def _sample_draft(published) -> str:
    """A change set of the licensing sample that describes the license number in other words: a question about
    a permit finds the field in the draft only."""
    from ihub_semantic import store
    licenses = json.loads(json.dumps(published.get("dataset", "licenses")))
    field = next(f for f in licenses["fields"] if f["name"] == "license_number")
    field["description"] = "Permit number the state issued for the license, as printed on the permit."
    field["ai_context"] = {**(field.get("ai_context") or {}), "synonyms": ["permit number"]}
    cs = store.create_change_set("Lab draft: permit number", "lab", "Made by the retrieval notebooks.")
    store.add_proposal(cs["id"], "dataset", "licenses", after=licenses, channel="ui", author="lab",
                       summary="Describe the license number as the permit number")
    return cs["id"]


class _Tables:
    """What a search asks of an indexer: the source tables, read once by the lab. With it a search embeds at
    most 16 cards itself, and the lab has embedded every card already."""

    def __init__(self, tables: list[dict]):
        self._tables = tables

    def tables(self) -> list[dict]:
        return self._tables

    def nudge(self) -> None:
        pass


# ------------------------------------------------------------------------------------------------ models

class StandInEmbedder:
    """Vectors without a provider: TF-IDF over the cards' words as search reads them (`ihub_retrieval.analysis`),
    reduced by truncated SVD (latent semantic analysis, a fixed seed). Cards that share words, and words that share
    cards, end up near each other, which is enough to show the vector ranking at work; it is not a language model.

    Every vector ends in a small constant, so a text of words it never saw is still a vector (far from all)."""

    max_batch_size = 256

    def __init__(self, texts: Iterable[str], dimensions: int = 64):
        from sklearn.decomposition import TruncatedSVD
        from sklearn.feature_extraction.text import TfidfVectorizer
        from ihub_retrieval.analysis import indexed
        texts = sorted(set(texts))
        self.model_id = "lab:lsa-" + hashlib.sha256("\x00".join(texts).encode()).hexdigest()[:12]
        self._tfidf = TfidfVectorizer(analyzer=lambda text: indexed(text).split(), sublinear_tf=True)
        matrix = self._tfidf.fit_transform(texts)
        size = max(1, min(dimensions, matrix.shape[0] - 1, matrix.shape[1] - 1))
        self._svd = TruncatedSVD(size, random_state=0).fit(matrix)

    def embed(self, texts: Sequence[str], *, purpose: str = "document"):
        import numpy as np
        from ihub_core import Embeddings, Usage
        reduced = self._svd.transform(self._tfidf.transform(list(texts)))
        norms = np.linalg.norm(reduced, axis=1, keepdims=True)
        unit = np.divide(reduced, norms, out=np.zeros_like(reduced), where=norms > 0)
        vectors = np.hstack([unit, np.full((len(texts), 1), 1e-3)])
        return Embeddings(tuple(tuple(float(x) for x in row) for row in vectors), Usage(sum(map(len, texts)) // 4))

    async def aembed(self, texts: Sequence[str], *, purpose: str = "document"):
        return self.embed(texts, purpose=purpose)


class Recorded:
    """A chat model that keeps each request it is sent in `requests`, then sends it on: how a notebook shows the
    prompt a configured model was sent."""

    def __init__(self, chat):
        self._chat, self.requests = chat, []

    def __getattr__(self, name):
        return getattr(self._chat, name)

    def complete(self, request):
        self.requests.append(request)
        return self._chat.complete(request)

    async def acomplete(self, request):
        self.requests.append(request)
        return await self._chat.acomplete(request)


def StandInChat(lab: Lab):
    """A chat model that answers the planner with the rule-based planner's plan for the question, or declines
    when the rules find none. It keeps every request in `requests`, which is how a notebook shows the prompt
    exactly as it was sent without calling anyone."""
    from ihub_core import ChatResponse, Message
    from ihub_core.testing import FakeChatModel

    def answer(request):
        from ihub_semantic import planner
        try:
            query = planner.plan_rule_based(lab._question, lab.model, lab._domain())["query"]
            text = json.dumps(query.model_dump(mode="json", exclude_defaults=True))
        except planner.Unanswerable as exc:
            text = json.dumps({"type": "none", "reason": f"The rule-based planner found no plan: {exc}"})
        return ChatResponse(Message.from_text("assistant", text))

    return FakeChatModel(answer, model_id="lab:stand-in")


class Overlay:
    """A vector store that reads the application's vectors and writes only to the lab's: a card the app has
    embedded is not embedded again, and the app's directory is never written."""

    def __init__(self, base, own):
        self.base, self.own = base, own

    def _each(self, call) -> list:
        found = []
        for store in (self.base, self.own):
            try:
                found.append(call(store))
            except KeyError:
                found.append(None)
        if found == [None, None]:
            raise KeyError("Unknown vector collection")
        return found

    def ensure_collection(self, name, dimensions, metric, embedding_model):
        return self.own.ensure_collection(name, dimensions, metric, embedding_model)

    def upsert(self, name, records) -> None:
        self.own.upsert(name, records)

    def delete(self, name, ids) -> None:
        try:
            self.own.delete(name, ids)
        except KeyError:
            pass

    def get(self, name, ids=None) -> list:
        base, own = self._each(lambda store: store.get(name, ids))
        found = {record.id: record for record in (base or []) + (own or [])}
        return [found[key] for key in (sorted(found) if ids is None else ids) if key in found]

    def ids(self, name) -> list[str]:
        return sorted(set().union(*(set(found or ()) for found in self._each(lambda store: store.ids(name)))))

    def has(self, name, ids) -> set[str]:
        return set().union(*(found or set() for found in self._each(lambda store: store.has(name, ids))))

    def count(self, name) -> int:
        return sum(found or 0 for found in self._each(lambda store: store.count(name)))

    def query(self, name, vector, k, where=None, ids=None) -> list:
        hits = {}
        for found in self._each(lambda store: store.query(name, vector, k, where, ids)):
            for hit in found or ():
                hits.setdefault(hit.id, hit)
        return sorted(hits.values(), key=lambda hit: (-hit.score, hit.id))[:k]


# ------------------------------------------------------------------------------------------------ the configured catalog

def export(change_set: str | None = None, *, env: Mapping[str, str] | None = None) -> dict:
    """The configured catalog, copied out by a process of its own that may only read (`python lab.py export`):
    the published model, a change set's draft, the change sets, the source tables as last saved, and where its
    vectors are. `env` is that process's environment: by default the one this process started with, so it reads
    your `.env` as the app does."""
    directory = Path(tempfile.mkdtemp(prefix="ihub-lab-export-"))
    try:
        out = directory / "catalog.json"
        command = [sys.executable, str(Path(__file__).resolve()), "export", "--out", str(out)]
        if change_set:
            command += ["--change-set", change_set]
        done = subprocess.run(command, cwd=ROOT, env=dict(_STARTED if env is None else env), capture_output=True,
                              text=True)
        if done.returncode:
            raise RuntimeError("Reading the configured catalog failed:\n" + (done.stderr.strip()[-3000:] or
                                                                             done.stdout.strip()[-3000:]))
        return json.loads(out.read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(directory, ignore_errors=True)


_READS = {"select", "show", "values", "explain", "begin", "commit", "rollback", "savepoint", "release", "end"}
_CHANGES = re.compile(r"\b(insert|update|delete|merge|create|drop|alter|truncate|replace|grant|revoke|into)\b",
                      re.IGNORECASE)
_ENSURE = re.compile(r"^\s*create\s+(?:unique\s+)?(table|index|schema)\s+if\s+not\s+exists\s+([^\s(]+)"
                     r"(?:\s+on\s+([^\s(]+))?", re.IGNORECASE)
_SCHEMA_GUARD = re.compile(r"^\s*if\s+schema_id\(", re.IGNORECASE)


def statement_kind(statement: str, exists=None) -> str | None:
    """What a statement does, when it cannot change a database: `read` (or a transaction's begin and end),
    `set` (a session setting: a lock wait, an isolation level), or `ensure`. Else None.

    `ensure` is how a store makes what it lacks when first opened (`CREATE TABLE IF NOT EXISTS`, and on SQL
    Server `IF SCHEMA_ID(...) IS NULL`), which changes nothing where the object is there already. Such a
    statement counts as `ensure` only when `exists(kind, name, on)` says the object is there."""
    words = statement.lstrip().lstrip("(").split(None, 1)
    head = words[0].lower() if words else ""
    if head in _READS:
        return None if head == "select" and re.search(r"\binto\b", statement, re.IGNORECASE) else "read"
    if head == "with" or head == "pragma":
        changes = _CHANGES.search(statement) if head == "with" else "=" in statement
        return None if changes else "read"
    if head == "set":
        return None if _CHANGES.search(statement) else "set"
    made = _ENSURE.match(statement)
    if made and exists is not None and exists(made.group(1).lower(), made.group(2), made.group(3)):
        return "ensure"
    if _SCHEMA_GUARD.match(statement) and exists is not None and exists("schema", None, None):
        return "ensure"
    return None


def _unquoted(name: str) -> list[str]:
    return [part.strip('"[]`') for part in re.findall(r'"[^"]*"|\[[^\]]*\]|`[^`]*`|[^.]+', name)]


def _exists(dialect: str, cursor, parameters):
    """`statement_kind`'s question, asked on the statement's own cursor before the statement is sent."""
    def exists(kind: str, name: str | None, on: str | None) -> bool:
        if dialect == "mssql":  # IF SCHEMA_ID(:name) IS NULL ...: the schema is the first parameter
            cursor.execute("SELECT SCHEMA_ID(?)", (list(parameters)[0],))
            return cursor.fetchone()[0] is not None
        parts = _unquoted(name)
        if dialect == "sqlite":
            cursor.execute("SELECT 1 FROM sqlite_master WHERE type IN ('table', 'index') AND name = ?", (parts[-1],))
            return cursor.fetchone() is not None
        if dialect == "postgresql":
            if kind == "schema":
                cursor.execute("SELECT 1 FROM pg_namespace WHERE nspname = %s", (parts[-1],))
                return cursor.fetchone() is not None
            schema = _unquoted(on)[:-1] if kind == "index" and on else parts[:-1]
            qualified = ".".join(f'"{part}"' for part in [*schema, parts[-1]])
            cursor.execute("SELECT to_regclass(%s)", (qualified,))
            return cursor.fetchone()[0] is not None
        return False
    return exists


@contextmanager
def reading_only(counts: dict[str, int] | None = None):
    """Refuse, in this process, every statement to any database that could change it (`ReadOnly`), by
    `statement_kind`. `counts` gathers how many statements of each kind were sent."""
    import sqlalchemy as sa

    def refuse(conn, cursor, statement, parameters, context, executemany):
        kind = statement_kind(statement, _exists(conn.dialect.name, cursor, parameters))
        if kind is None:
            raise ReadOnly("The lab only reads the configured catalog. It refused: " + statement.strip()[:160])
        if counts is not None:
            counts[kind] = counts.get(kind, 0) + 1

    sa.event.listen(sa.engine.Engine, "before_cursor_execute", refuse)
    try:
        yield
    finally:
        sa.event.remove(sa.engine.Engine, "before_cursor_execute", refuse)


def _export(change_set: str | None, out: Path) -> None:
    sent: dict[str, int] = {}
    with reading_only(sent):
        from ihub_semantic import config, store, storage
        from ihub_semantic.sources import active_source
        if storage.settings().kind == "sqlite" and not config.CATALOG_DB.exists():
            raise SystemExit(f"There is no catalog at {config.CATALOG_DB}: start the app once to make it.")
        if change_set and store.get_change_set(change_set) is None:
            raise SystemExit(f"The configured catalog has no change set {change_set!r}.")
        published = store.published_model()
        draft, conflicts = store.draft_model(change_set) if change_set else (None, [])
        saved = active_source().saved()
        tables = [dict(table) for table in saved.tables()]
        note = None if saved.usable else ("The source schema has not been read yet, so no source table is searched. "
                                          "Start the app once to read it.")
        import sqlalchemy as sa
        from ihub_semantic.storage import fulltext
        try:
            words, said = [[r.id, r.names, r.body, r.examples] for r in fulltext.records()], None
        except (ReadOnly, OSError, ValueError, sa.exc.SQLAlchemyError) as exc:
            words, said = None, (f"The store's word index could not be read ({type(exc).__name__}), so the notebook's "
                                 "is made from the cards alone: word scores can differ a little from a server's.")
        found = {"version": published.version, "published": published.elements,
                 "draft": draft.elements if draft is not None else None, "conflicts": conflicts,
                 "change_sets": [{key: cs.get(key) for key in ("id", "title", "status", "created_by", "created_at",
                                                               "base_version", "counts")}
                                 for cs in store.list_change_sets()],
                 "tables": tables, "source_note": note, "vectors": str(config.DATA_DIR / "vectors"),
                 "words": words, "words_note": said, "statements": sent}
    out.write_text(json.dumps(found, ensure_ascii=False, default=str), encoding="utf-8")


# ------------------------------------------------------------------------------------------------ showing

class Table:
    """Rows shown as a table in a notebook (HTML) and as text elsewhere."""

    def __init__(self, rows: Sequence[Mapping], columns: Sequence[str] | None = None, *, title: str | None = None,
                 limit: int | None = 20):
        rows = list(rows)
        self.columns = list(columns) if columns else list(dict.fromkeys(key for row in rows for key in row))
        self.total, self.rows, self.title = len(rows), rows[:limit] if limit else rows, title

    @staticmethod
    def _cell(value) -> str:
        if isinstance(value, float):
            return f"{value:.4g}" if abs(value) >= 1e-4 or value == 0 else f"{value:.3e}"
        if isinstance(value, Mapping):
            return ", ".join(f"{k}: {Table._cell(v)}" for k, v in value.items())
        if isinstance(value, (list, tuple)):
            return ", ".join(Table._cell(v) for v in value)
        return "" if value is None else str(value)

    def _more(self) -> str:
        return f"{self.total - len(self.rows)} more rows not shown" if self.total > len(self.rows) else ""

    def _repr_html_(self) -> str:
        head = "".join(f"<th style='text-align:left'>{html.escape(c)}</th>" for c in self.columns)
        body = "".join("<tr>" + "".join(f"<td style='text-align:left'>{html.escape(self._cell(row.get(c)))}</td>"
                                         for c in self.columns) + "</tr>" for row in self.rows)
        title = f"<p><b>{html.escape(self.title)}</b></p>" if self.title else ""
        more = f"<p><i>{self._more()}</i></p>" if self._more() else ""
        return f"{title}<table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table>{more}"

    def __repr__(self) -> str:
        cells = [[self._cell(row.get(c)) for c in self.columns] for row in self.rows]
        widths = [min(48, max([len(c)] + [len(line[n]) for line in cells])) for n, c in enumerate(self.columns)]

        def line(values):
            return "  ".join(value[:width].ljust(width) for value, width in zip(values, widths)).rstrip()

        lines = ([self.title] if self.title else []) + [line(self.columns)] + [line(values) for values in cells]
        return "\n".join(lines + ([self._more()] if self._more() else []))


def table(rows: Iterable[Mapping], columns: Sequence[str] | None = None, *, title: str | None = None,
          limit: int | None = 20) -> Table:
    return Table(list(rows), columns, title=title, limit=limit)


class Text:
    """Long text, such as a prompt, shown whole and wrapped."""

    def __init__(self, text: str, *, title: str | None = None):
        self.text, self.title = text, title

    def _repr_html_(self) -> str:
        title = f"<p><b>{html.escape(self.title)}</b></p>" if self.title else ""
        return f"{title}<pre style='white-space:pre-wrap'>{html.escape(self.text)}</pre>"

    def __repr__(self) -> str:
        return (f"{self.title}\n" if self.title else "") + self.text


def text(value: str, *, title: str | None = None) -> Text:
    return Text(value, title=title)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    commands = parser.add_subparsers(dest="command", required=True)
    reading = commands.add_parser("export", help="Copy the configured catalog out, reading only.")
    reading.add_argument("--change-set")
    reading.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    _export(args.change_set, args.out)


if __name__ == "__main__":
    main()
