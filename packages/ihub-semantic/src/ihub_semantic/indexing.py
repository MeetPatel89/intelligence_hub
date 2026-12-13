"""Keep the catalog's vector index current ahead of searches.

The corpus is every card a search can see: the published catalog, each open change set's draft, and the
discovered source tables. Vectors are keyed by the text they embed (`ihub_retrieval`), so indexing a draft only
embeds the cards its proposals changed, and publishing embeds nothing new.

`sync` makes one pass over the whole corpus and is what the `catalog index` command runs. `Indexer` runs in the
server: one background thread that indexes everything at start, again shortly after each catalog change
(`db.on_change`), and every `refresh_s` seconds, which picks up source schema changes the server's discovery has
saved. While the source schema is still being read, a pass indexes catalog definitions and another follows after
`retry_s`. A pass skips a source (published or one draft) whose inputs have not changed since it was last indexed,
unless the collection holds fewer vectors than when the last pass ended. Failures back off and are reported by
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
from ihub_retrieval import Document, collection_name, index_documents, prune
import sqlalchemy as sa
from . import accounting, ai, db, retrieval, store
from .sources import SourceNotReady
from .storage import tables as T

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


def _services():
    services = ai.current()
    if services.embedder is None or services.store is None:
        raise ValueError("No embedding model is configured. Set IHUB_EMBEDDING_MODEL to index the catalog.")
    return services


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
    """Index the whole corpus once and, with `prune_stale`, delete vectors no source uses any more.

    `tables` defaults to a fresh discovery of the source schema (definitions only when that fails)."""
    services = _services()
    tables = _tables_or_empty() if tables is None else tables
    embedder = _Accounted(services.embedder)
    corpus: dict[str, Document] = {}
    for _, _, build in sources(tables):
        for doc in build():
            corpus.setdefault(doc.fingerprint, doc)
    result = index_documents(list(corpus.values()), embedder=embedder, store=services.store,
                             namespace=services.embedding_namespace, should_stop=should_stop,
                             on_progress=on_progress and (lambda r: on_progress(_counts(r))))
    stopped = bool(should_stop and should_stop())
    removed = prune(set(corpus), embedder=embedder, store=services.store,
                    namespace=services.embedding_namespace) if prune_stale and not stopped else 0
    return _counts(result) | {"pruned": removed, "stopped": stopped}


def _counts(result) -> dict:
    return {"documents": result.documents, "indexed": result.present + result.embedded,
            "embedded": result.embedded, "skipped": len(result.skipped)}


def status(tables: list[dict] | None = None) -> dict:
    """What the index holds now, without embedding anything. `tables` defaults to a fresh discovery."""
    services = _services()
    tables = _tables_or_empty() if tables is None else tables
    name = collection_name(services.embedding_namespace, services.embedder.model_id)
    try:
        stored = set(services.store.ids(name))
    except KeyError:
        stored = set()
    corpus = {doc.fingerprint for _, _, build in sources(tables) for doc in build()}
    return {"model": services.embedder.model_id, "collection": name, "documents": len(corpus),
            "indexed": len(corpus & stored), "stored": len(stored), "unused": len(stored - corpus)}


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
    sources: dict[str, tuple[str, set[str]]] = field(default_factory=dict)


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
        self._schema_pending = False  # the last pass ran while the source schema was still being read

    # ------------------------------------------------------------ public

    def start(self) -> "Indexer":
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
                "last_synced": s.last_synced, "error": s.error}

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
        embedder = _Accounted(services.embedder)
        name = collection_name(services.embedding_namespace, embedder.model_id)
        if self._count(name) < self._stored:
            # Vectors went away that this indexer did not remove (another process reset the index): every source
            # is checked again. The collection is counted, not listed, so an idle pass costs a signature check.
            status.sources.clear()
        for key, signature, build in found:
            known = status.sources.get(key)
            if known and known[0] == signature:  # unchanged inputs: nothing to do
                continue
            status.state = "building"
            docs = build()
            fingerprints = {d.fingerprint for d in docs}
            known = set().union(*(f for k, (_, f) in status.sources.items() if k != key))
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
            status.sources[key] = (signature, fingerprints)
            self._recount()
        if prune_now and not self._stop:
            keep = set().union(*(f for _, f in status.sources.values()))
            removed = prune(keep, embedder=embedder, store=services.store, namespace=services.embedding_namespace)
            if removed:
                logger.info("Removed %d unused catalog vectors", removed)
        self._recount()
        self._stored = self._count(name)
        status.state, status.error = "ready", None
        status.last_synced = datetime.now(UTC).isoformat(timespec="seconds")

    def _count(self, name: str) -> int:
        try:
            return self.services.store.count(name)
        except KeyError:
            return 0

    def _recount(self) -> None:
        corpus = set().union(*(f for _, f in self._status.sources.values())) if self._status.sources else set()
        self._status.documents = len(corpus)
        self._status.skipped = len(corpus & self._skip)
        self._status.indexed = len(corpus) - self._status.skipped


def _describe(exc: Exception) -> str:
    """A status line without provider or database detail."""
    if isinstance(exc, ProviderError):
        return f"The embedding provider failed ({type(exc).__name__}). Indexing will retry."
    return f"Indexing failed ({type(exc).__name__}). It will retry."
