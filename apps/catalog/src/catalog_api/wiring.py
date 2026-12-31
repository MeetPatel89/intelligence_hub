"""Construct and own the concrete services for one synchronous catalog deployment."""

from contextlib import ExitStack, contextmanager
import dataclasses
import logging
from pathlib import Path

from ihub_core import NoOpTelemetry
from ihub_observability import LoggingTelemetry
from ihub_providers import HttpTransport, create_chat_model, create_embedder
from ihub_semantic import ai, config, indexing
from ihub_vectorstore import NumpyVectorStore

from .settings import Settings


@contextmanager
def open_services(settings: Settings | None = None, *, directory: Path | None = None,
                  transport: HttpTransport | None = None):
    settings = settings or Settings.from_env()
    telemetry = (LoggingTelemetry(logging.getLogger("uvicorn.error.ihub.calls"), capture_content=settings.capture_content)
                 if settings.telemetry == "logging" else NoOpTelemetry())
    with ExitStack() as stack:
        if (settings.chat_model or settings.embedding_model) and transport is None:
            transport = HttpTransport(timeout=settings.timeout, max_concurrency=settings.concurrency,
                                      proxy=settings.proxy, ca_bundle=settings.ca_bundle)
            stack.callback(transport.close)
        chat = (create_chat_model(settings.chat_model, env=settings.chat_env, transport=transport, telemetry=telemetry,
                                  profile=settings.profiles.get(settings.chat_model))
                if settings.chat_model else None)
        embedder, store, namespace = None, None, "catalog"
        if settings.embedding_model:
            embedder = create_embedder(settings.embedding_model, env=settings.embedding_env,
                                       transport=transport, telemetry=telemetry, profile=settings.profiles.get(settings.embedding_model))
            namespace = embedder.namespace  # of an HTTP embedder, a digest of its endpoint
            store = NumpyVectorStore(directory if directory is not None else config.DATA_DIR / "vectors")
        with ai.use(ai.Services(chat, embedder, store, telemetry, namespace, settings.budget, settings.profiles,
                                run_content=settings.run_content,
                                run_retention_days=settings.run_retention_days,
                                run_result_rows=settings.run_result_rows,
                                assistant_history=settings.assistant_history,
                                answering_history=settings.answering_history,
                                conversation_retention_days=settings.conversation_retention_days,
                                answer_summary=settings.answer_summary,
                                describing=settings.describing, investigating=settings.investigating)) as services:
            yield services


@contextmanager
def background_index(services: ai.Services):
    """Run the catalog indexer while the server runs: it keeps the word index, and the vectors when an
    embedding model is configured.

    Yields the services with the indexer attached (`Services.index`)."""
    indexer = indexing.Indexer(services).start()
    try:
        yield dataclasses.replace(services, index=indexer)
    finally:
        indexer.stop()
