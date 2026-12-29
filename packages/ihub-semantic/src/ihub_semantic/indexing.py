"""Keep the catalog's search indexes current ahead of searches: the word index, and vectors when an embedding
model is configured.

The corpus is every card a search can see: the published catalog, each open change set's draft, and the
discovered source tables. A card's words are kept under a digest of its text in the store's word index
(`storage.fulltext`), and its vector under the text it embeds (`ihub_retrieval`), so indexing a draft only
writes and embeds the cards its proposals changed, and publishing adds nothing new.

`sync` makes one pass over the whole corpus and is what the `catalog index` command runs. `Indexer` runs in the
server: one background thread that indexes everything at start, again shortly after each catalog change
(`db.on_change`), and every `refresh_s` seconds, which picks up source schema changes the server's discovery has
saved. While the source schema is still being read, a pass indexes catalog definitions and another follows after
`retry_s`. A pass skips a source (published or one draft) whose inputs have not changed since it was last indexed,
unless an index holds fewer texts than when the last pass ended. Failures back off and are reported by
`status()`; they never reach a request.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import UTC, datetime
import hashlib
import json
import logging
import threading
import time

from ihub_core import ProviderError
from ihub_retrieval import (Document, collection_name, index_documents, index_words, prune, prune_words, record,
                            unindexed)
import sqlalchemy as sa
from . import accounting, ai, db, retrieval, store
from .sources import SourceNotReady
from .storage import fulltext, tables as T

logger = logging.getLogger(__name__)

# After a failed source discovery, searches use catalog definitions only for this long before it is retried.
DISCOVERY_RETRY_S = 60

class _Accounted:
    """Charges each indexing batch to its own `indexing` run, so assistant run caps never stop a build."""

    def __init__(self, embedder):
        self.embedder, self.model_id, self.max_batch_size = embedder, embedder.model_id, embedder.max_batch_size

    def embed(self, texts, *, purpose="document"):
        with accounting.run("indexing"):
            return self.embedder.embed(texts, purpose=purpose)


def _embedding(services) -> bool:
    return services.embedder is not None and services.store is not None


def write_words(docs: list[Document], index, *, should_stop: Callable[[], bool] | None = None) -> tuple[set[str], int]:
    """Write the texts of these documents that the word index lacks. Returns (their word keys, how many were
    written)."""
    wanted: dict[str, Document] = {}
    for doc in docs:
        wanted.setdefault(doc.word_key, doc)
    lacking = unindexed(wanted, index)
    written = index_words((record(wanted[key]) for key in sorted(lacking)), index, should_stop=should_stop)
    return set(wanted), written


def _documents(model, tables) -> list[Document]:
    """The search documents of a model with the source tables, their fingerprints already computed."""
    return [doc for corpus in retrieval.corpora(model, tables) for doc in corpus.documents()]


def _digest(value) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True, default=str).encode()).hexdigest()


def sources(tables: list[dict]) -> list[tuple[str, str, Callable[[], list[Document]]]]:
    """(key, signature, documents) for the published catalog with the source tables, then each open draft.

    A signature changes whenever the documents could: the published version and tables for the published
    catalog, and the published version plus the draft's proposals for a change set. The tables are named by
    their snapshot revision (`retrieval.tables_key`), not read."""
    version = store.published_version()
    with db.catalog_conn() as c:
        drafts, p = T.change_sets, T.proposals
        open_ids = c.column(sa.select(drafts.c.id).where(drafts.c.status == "open").order_by(drafts.c.created_at))
        rows = c.all(sa.select(p.c.change_set_id, p.c.id, p.c.status, p.c.changes)
                     .join(drafts, drafts.c.id == p.c.change_set_id).where(drafts.c.status == "open")
                     .order_by(p.c.change_set_id, p.c.seq))
    proposals: dict[str, list] = {cs: [] for cs in open_ids}
    for cs, pid, status, changes in rows:
        proposals[cs].append([pid, status, changes])
    found = [("published", _digest([version, retrieval.tables_key(tables)]),
              lambda: _documents(store.published_model(), tables))]
    for cs in open_ids:
        found.append((cs, _digest([version, proposals[cs]]),
                      lambda cs=cs: _documents(store.draft_model(cs)[0], [])))
    return found


def sync(tables: list[dict] | None = None, *, prune_stale: bool = True, should_stop: Callable[[], bool] | None = None,
         on_progress: Callable[[dict], None] | None = None) -> dict:
    """Index the whole corpus once and, with `prune_stale`, delete what no source uses any more: the words of
    every card, and their vectors when an embedding model is configured.

    `tables` defaults to a fresh discovery of the source schema (definitions only when that fails)."""
    services = ai.current()
    tables = _tables_or_empty() if tables is None else tables
    corpus: dict[str, Document] = {}
    docs: list[Document] = []
    for _, _, build in sources(tables):
        for doc in build():
            docs.append(doc)
            corpus.setdefault(doc.fingerprint, doc)
    index = fulltext.current()
    keys, written = write_words(docs, index, should_stop=should_stop)
    stopped = bool(should_stop and should_stop())
    words = {"documents": len(keys), "written": written,
             "pruned": prune_words(keys, index) if prune_stale and not stopped else 0}
    if not _embedding(services) or stopped:
        return {"words": words, "stopped": stopped}
    embedder = _Accounted(services.embedder)
    result = index_documents(list(corpus.values()), embedder=embedder, store=services.store,
                             namespace=services.embedding_namespace, should_stop=should_stop,
                             on_progress=on_progress and (lambda r: on_progress(_counts(r))))
    stopped = bool(should_stop and should_stop())
    removed = prune(set(corpus), embedder=embedder, store=services.store,
                    namespace=services.embedding_namespace) if prune_stale and not stopped else 0
    return _counts(result) | {"pruned": removed, "stopped": stopped, "words": words}


def _counts(result) -> dict:
    return {"documents": result.documents, "indexed": result.present + result.embedded,
            "embedded": result.embedded, "skipped": len(result.skipped)}


def status(tables: list[dict] | None = None) -> dict:
    """What the indexes hold now, without writing or embedding anything. `tables` defaults to a fresh
    discovery. The vector counts are there when an embedding model is configured."""
    services = ai.current()
    tables = _tables_or_empty() if tables is None else tables
    docs = [doc for _, _, build in sources(tables) for doc in build()]
    index = fulltext.current()
    keys, held = {doc.word_key for doc in docs}, set(index.ids())
    words = {"documents": len(keys), "indexed": len(keys & held), "stored": len(held), "unused": len(held - keys)}
    if not _embedding(services):
        return {"words": words}
    name = collection_name(services.embedding_namespace, services.embedder.model_id)
    try:
        stored = set(services.store.ids(name))
    except KeyError:
        stored = set()
    corpus = {doc.fingerprint for doc in docs}
    return {"model": services.embedder.model_id, "collection": name, "documents": len(corpus),
            "indexed": len(corpus & stored), "stored": len(stored), "unused": len(stored - corpus), "words": words}


def _tables_or_empty() -> list[dict]:
    try:
        return db.source_schema()
    except Exception:
        logger.warning("Source discovery failed; indexing catalog definitions only", exc_info=True)
        return []


@dataclass
class _State:
    state: str = "starting"
    documents: int = 0
    indexed: int = 0
    skipped: int = 0
    last_synced: str | None = None
    error: str | None = None
    words: int = 0  # texts of the corpus whose words are indexed
    texts: int = 0  # texts of the corpus, by their words
    # For each source: its signature, the fingerprints of its texts and their word keys.
    sources: dict[str, tuple[str, set[str], set[str]]] = field(default_factory=dict)


class Indexer:
    """Background indexing for one server process. Attach it as `ai.Services.index`."""

    def __init__(self, services: ai.Services, *, refresh_s: float = 600, debounce_s: float = 1.0,
                 retry_s: float = 30, tables: Callable[[], list[dict]] = db.source_schema):
        self.services, self.refresh_s, self.debounce_s, self.retry_s = services, refresh_s, debounce_s, retry_s
        self._discover = tables
        self._failure: tuple[float, Exception] | None = None
        self._tables_lock = threading.Lock()
        self._wake = threading.Condition()
        self._dirty, self._prune, self._stop = True, True, False
        self._skip: set[str] = set()
        self._status = _State()
        self._thread: threading.Thread | None = None
        self._unsubscribe: Callable[[], None] | None = None
        self._failures = 0
        self._stored = 0  # vectors in the collection when the last pass ended
        self._words_stored = 0  # texts in the word index when the last pass ended
        self._schema_pending = False  # the last pass ran while the source schema was still being read

    # ------------------------------------------------------------ public

    def start(self) -> "Indexer":
        with ai.use(self.services):
            fulltext.serve()  # searches are answered from memory once the word index is read into it
        self._unsubscribe = db.on_change(self._on_change)
        self._thread = threading.Thread(target=self._run, name="catalog-indexer", daemon=True)
        self._thread.start()
        return self

    def stop(self, timeout: float = 5) -> None:
        with self._wake:
            self._stop = True
            self._wake.notify_all()
        if self._unsubscribe:
            self._unsubscribe()
        if self._thread:
            self._thread.join(timeout)
        with ai.use(self.services):
            stop = getattr(fulltext.current(), "stop", None)
        if stop is not None:
            stop(timeout)

    def nudge(self, *, prune: bool = False) -> None:
        """Ask for a pass soon. Unchanged sources cost a signature check."""
        with self._wake:
            self._dirty = True
            self._prune = self._prune or prune
            self._wake.notify_all()

    def tables(self) -> list[dict]:
        """The source schema as saved (`db.source_schema`): shared, read-only and never older than the source's
        own snapshot. The indexer keeps no copy of its own.

        A failure is raised again without asking the source for `DISCOVERY_RETRY_S`, so searches do not each wait
        for a source that is unreachable (a login timeout can take many seconds). A schema still being read is
        not a failure: `SourceNotReady` passes through and the next call asks again."""
        with self._tables_lock:
            if self._failure and time.monotonic() - self._failure[0] < DISCOVERY_RETRY_S:
                raise self._failure[1]
        try:
            found = self._discover()
        except SourceNotReady:
            raise
        except Exception as exc:
            with self._tables_lock:
                self._failure = (time.monotonic(), exc)
            raise
        with self._tables_lock:
            self._failure = None
        return found

    def status(self) -> dict:
        s = self._status
        return {"state": s.state, "documents": s.documents, "indexed": s.indexed,
                "pending": max(0, s.documents - s.indexed - s.skipped), "skipped": s.skipped,
                "last_synced": s.last_synced, "error": s.error,
                # The word index, which is kept with or without an embedding model, and whether searches are
                # answered from this process's memory or by the store.
                "words": {"documents": s.texts, "indexed": s.words, "memory": self._served()}}

    def _served(self) -> dict:
        with ai.use(self.services):
            return fulltext.status()

    # ------------------------------------------------------------ worker

    def _on_change(self, event: dict) -> None:
        if event.get("reset"):
            self._status.sources.clear()
        self.nudge(prune=bool(event.get("published") or event.get("reset")))

    def _run(self) -> None:
        with ai.use(self.services):
            next_refresh = time.monotonic() + self.refresh_s
            while True:
                with self._wake:
                    self._wake.wait_for(lambda: self._stop or self._dirty, timeout=max(0, next_refresh - time.monotonic()))
                    if self._stop:
                        return
                if not self._dirty:  # Periodic: the source schema, or a catalog changed by another process.
                    next_refresh = time.monotonic() + self.refresh_s
                    self.nudge(prune=True)
                    continue
                if self._wait(self.debounce_s):  # Let a burst of edits settle into one pass.
                    return
                with self._wake:
                    self._dirty, prune_now = False, self._prune
                    self._prune = False
                try:
                    self._pass(prune_now)
                    self._failures = 0
                    if self._schema_pending:  # Index the source tables soon after their first read finishes.
                        next_refresh = min(next_refresh, time.monotonic() + self.retry_s)
                except Exception as exc:
                    self._failures += 1
                    self._status.state, self._status.error = "error", _describe(exc)
                    logger.warning("Catalog indexing failed: %s", self._status.error,
                                   exc_info=not isinstance(exc, ProviderError))
                    if self._wait(min(self.retry_s * 2 ** (self._failures - 1), self.refresh_s)):
                        return
                    self.nudge(prune=prune_now)

    def _wait(self, seconds: float) -> bool:
        """Sleep, waking early only to stop. True when stopping."""
        with self._wake:
            self._wake.wait_for(lambda: self._stop, timeout=seconds)
            return self._stop

    def _pass(self, prune_now: bool) -> None:
        services, status = self.services, self._status
        self._schema_pending = False
        try:
            tables = self.tables()
        except SourceNotReady:
            logger.info("The source schema is still being read; indexing catalog definitions until it is")
            tables = []
            self._schema_pending = True
        except Exception:
            logger.warning("Source discovery failed; indexing catalog definitions only", exc_info=True)
            tables = []
        found = sources(tables)
        open_keys = {key for key, _, _ in found}
        for key in list(status.sources):
            if key not in open_keys:
                del status.sources[key]  # A published, abandoned or discarded change set.
        words = fulltext.current()
        embedder = _Accounted(services.embedder) if _embedding(services) else None
        name = collection_name(services.embedding_namespace, embedder.model_id) if embedder else None
        if (embedder and self._count(name) < self._stored) or words.count() < self._words_stored:
            # Texts went away that this indexer did not remove (another process reset an index): every source
            # is checked again. The indexes are counted, not listed, so an idle pass costs a signature check.
            status.sources.clear()
        for key, signature, build in found:
            known = status.sources.get(key)
            if known and known[0] == signature:  # unchanged inputs: nothing to do
                continue
            status.state = "building"
            docs = build()
            others = [held for k, held in status.sources.items() if k != key]
            word_keys = {d.word_key for d in docs}
            status.texts = len(word_keys.union(*(held[2] for held in others)))
            write_words(docs, words, should_stop=lambda: self._stop)
            if self._stop:
                return
            fingerprints = {d.fingerprint for d in docs}
            if embedder is not None:
                known = set().union(*(held[1] for held in others))
                status.documents = len(known | fingerprints)
                base = len((known - fingerprints) - self._skip)

                def progress(result, base=base):
                    status.indexed = base + result.present + result.embedded

                result = index_documents(docs, embedder=embedder, store=services.store,
                                         namespace=services.embedding_namespace, skip=self._skip,
                                         should_stop=lambda: self._stop, on_progress=progress)
                self._skip.update(result.skipped)
                if self._stop:
                    return
            status.sources[key] = (signature, fingerprints if embedder is not None else set(), word_keys)
            self._recount()
        if prune_now and not self._stop:
            if embedder is not None:
                keep = set().union(*(held[1] for held in status.sources.values()))
                removed = prune(keep, embedder=embedder, store=services.store, namespace=services.embedding_namespace)
                if removed:
                    logger.info("Removed %d unused catalog vectors", removed)
            removed = prune_words(set().union(*(held[2] for held in status.sources.values())), words)
            if removed:
                logger.info("Removed %d unused texts from the word index", removed)
        self._recount()
        self._stored = self._count(name) if embedder else 0
        self._words_stored = words.count()
        status.state, status.error = "ready", None
        status.last_synced = datetime.now(UTC).isoformat(timespec="seconds")

    def _count(self, name: str) -> int:
        try:
            return self.services.store.count(name)
        except KeyError:
            return 0

    def _recount(self) -> None:
        held = list(self._status.sources.values())
        corpus = set().union(*(h[1] for h in held)) if held else set()
        self._status.documents = len(corpus)
        self._status.skipped = len(corpus & self._skip)
        self._status.indexed = len(corpus) - self._status.skipped
        self._status.texts = self._status.words = len(set().union(*(h[2] for h in held))) if held else 0


def _describe(exc: Exception) -> str:
    """A status line without provider or database detail."""
    if isinstance(exc, ProviderError):
        return f"The embedding provider failed ({type(exc).__name__}). Indexing will retry."
    return f"Indexing failed ({type(exc).__name__}). It will retry."
