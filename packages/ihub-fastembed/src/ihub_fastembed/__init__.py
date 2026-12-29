"""An embedding model that runs inside this process, on the CPU (`fastembed:<model>`).

For a deployment that reaches no embedding API. The model is an open one in the ONNX format, run by the
`fastembed` library without PyTorch: no service, no key, no cost for a call, and no text leaves the machine.
Its files are downloaded once from Hugging Face, or read from a directory that already holds them.
"""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping, Sequence
from decimal import Decimal
import math
import os
from pathlib import Path
import threading

from ihub_core import (
    CallStats, Embeddings, InvalidRequestError, MissingDependencyError, ModelProfile, NoOpTelemetry, Purpose,
    Telemetry, TokenCount, TokenPrices, UnavailableError, Usage,
)
from ihub_providers import Direct, EmbeddingRequest, call_span

__all__ = ["DEFAULT", "FastEmbedder", "PREFIXES", "embedder"]

# The model the guides name: see "Choosing a model" in the README for how it was measured.
DEFAULT = "BAAI/bge-small-en-v1.5"
# What a model was trained to read before a question and before a text, where it was trained with one. A model
# that is not listed gets its texts as they are.
SEARCH = "Represent this sentence for searching relevant passages: "
PREFIXES: Mapping[str, tuple[str, str]] = {
    "BAAI/bge-small-en-v1.5": (SEARCH, ""),
    "BAAI/bge-base-en-v1.5": (SEARCH, ""),
    "BAAI/bge-large-en-v1.5": (SEARCH, ""),
    "snowflake/snowflake-arctic-embed-xs": (SEARCH, ""),
    "snowflake/snowflake-arctic-embed-s": (SEARCH, ""),
    "snowflake/snowflake-arctic-embed-m": (SEARCH, ""),
    "nomic-ai/nomic-embed-text-v1.5": ("search_query: ", "search_document: "),
    "nomic-ai/nomic-embed-text-v1.5-Q": ("search_query: ", "search_document: "),
    "intfloat/multilingual-e5-large": ("query: ", "passage: "),
}
FREE = TokenPrices(Decimal(0), Decimal(0))
# Tokens of one window. A model reads a text up to its own limit and no further, and its memory grows with
# the square of what it reads at once: a longer text is read in windows of this many tokens at most.
WINDOW = 512


def _load(model: str, cache: str, threads: int | None, offline: bool):
    try:
        from fastembed import TextEmbedding
    except ImportError as exc:  # the package declares it: only a broken installation gets here
        raise MissingDependencyError("fastembed") from exc
    if model not in _supported():
        raise InvalidRequestError(f"fastembed has no embedding model named {model}. "
                                  "Run python -m ihub_fastembed to list the ones it has")
    return TextEmbedding(model, cache_dir=cache, threads=threads, local_files_only=offline)


def _supported() -> list[str]:
    from fastembed import TextEmbedding
    return [entry["model"] for entry in TextEmbedding.list_supported_models()]


class FastEmbedder:
    """An `Embedder` over one fastembed model, loaded when it is first used. `loader` stands in for the
    library under test."""
    counting_method = "tokenizer"
    # Vectors of a model inside the process depend on the model alone: there is no endpoint to tell apart.
    namespace = "fastembed"

    def __init__(self, model: str = DEFAULT, *, model_id: str | None = None, telemetry: Telemetry | None = None,
                 profile: ModelProfile | None = None, cache_dir: str | os.PathLike | None = None,
                 threads: int | None = None, offline: bool = False, batch: int = 32, window: int = WINDOW,
                 loader: Callable[[str, str, int | None, bool], object] | None = None):
        self.model, self.model_id = model, model_id or f"fastembed:{model}"
        self.telemetry = telemetry or NoOpTelemetry()
        # A call costs nothing, which is a price: a run on this embedder is a priced run.
        self.profile = profile or ModelProfile(prices=FREE)
        self.cache_dir = str(Path(cache_dir).expanduser()) if cache_dir else str(Path.home() / ".cache" / "ihub-fastembed")
        # A server answers requests while it embeds: by default the model computes on four cores at most.
        self.threads = threads or min(4, os.cpu_count() or 1)
        self.offline, self.max_batch_size, self.window = offline, max(1, batch), max(16, window)
        self.query_prefix, self.document_prefix = PREFIXES.get(model, ("", ""))
        self._loader, self._loaded, self._lock = loader, None, threading.Lock()

    def _engine(self):
        with self._lock:
            if self._loaded is None:
                try:
                    engine = (self._loader or _load)(self.model, self.cache_dir, self.threads, self.offline)
                except (InvalidRequestError, MissingDependencyError):
                    raise
                except Exception as exc:
                    where = "were not found in" if self.offline else "could not be downloaded to"
                    raise UnavailableError(
                        f"The files of {self.model} {where} {self.cache_dir} ({type(exc).__name__})") from exc
                self._loaded = (engine, *_reader(engine, self.window))
            return self._loaded

    def _windows(self, texts: Sequence[str], purpose: Purpose) -> list[list[tuple[str, int]]]:
        """Each text as the windows the model reads it in, with the tokens of each. Nearly every text is one
        window. A text past the model's limit would be cut there without a word, so a wide table's later
        columns could not be found by meaning: it is read in several windows instead, each ending at a line
        where it can."""
        _, tokenizer, limit = self._engine()
        prefix = self.query_prefix if purpose == "query" else self.document_prefix
        room = limit - (len(tokenizer.encode(prefix, add_special_tokens=False).ids) if prefix else 0)
        found = []
        for text, encoding in zip(texts, tokenizer.encode_batch(list(texts))):
            if len(encoding.ids) <= room:
                found.append([(prefix + text, len(encoding.ids) + limit - room)])
                continue
            # Tokens of the text itself, by where each starts and ends in it: the model's own marks have no place.
            spans = [span for span, special in zip(encoding.offsets, encoding.special_tokens_mask) if not special]
            marks = len(encoding.ids) - len(spans)
            extra, room_here = marks + limit - room, max(1, room - marks)
            windows, at = [], 0
            while at < len(spans):
                end = min(len(spans), at + room_here)
                if end < len(spans):
                    line = text.rfind("\n", spans[at + room_here // 2][0], spans[end - 1][1])
                    if line > 0:
                        end = next((n for n in range(end, at, -1) if spans[n - 1][1] <= line), end)
                windows.append((prefix + text[spans[at][0]:spans[end - 1][1]], end - at + extra))
                at = end
            found.append(windows)
        return found

    def count_texts(self, texts: Sequence[str], purpose: Purpose = "document") -> TokenCount:
        return TokenCount(sum(tokens for windows in self._windows(texts, purpose) for _, tokens in windows),
                          self.counting_method)

    def embedding_bytes(self, texts, purpose) -> int:
        return 0  # nothing is sent anywhere

    def embed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings:
        if not texts:
            raise InvalidRequestError("Nothing to embed")
        with call_span(self.telemetry, self.model_id, "embedding", EmbeddingRequest(tuple(texts), purpose)) as finish:
            windows = self._windows(texts, purpose)
            flat = [window for text in windows for window, _ in text]
            made = [[float(x) for x in vector] for vector in self._engine()[0].embed(flat, batch_size=self.max_batch_size)]
            if len(made) != len(flat):
                raise UnavailableError("The embedding model returned another number of vectors than texts")
            vectors, at = [], 0
            for text in windows:
                vectors.append(_together(made[at:at + len(text)], [tokens for _, tokens in text]))
                at += len(text)
            result = Embeddings(tuple(vectors), Usage(sum(tokens for text in windows for _, tokens in text)), CallStats())
            finish(result)
            return result

    async def aembed(self, texts: Sequence[str], *, purpose: Purpose = "document") -> Embeddings:
        return await asyncio.to_thread(self.embed, texts, purpose=purpose)


def _reader(engine, window: int):
    """The model's tokenizer without its cut and its padding, to see how long a text is, and how many tokens
    the model reads at once: its own limit, or `window` when that is less."""
    tokenizer = getattr(getattr(engine, "model", None), "tokenizer", None)
    if tokenizer is None:
        raise UnavailableError("The embedding model came without its tokenizer")
    from tokenizers import Tokenizer
    limit = min(window, (tokenizer.truncation or {}).get("max_length") or window)
    plain = Tokenizer.from_str(tokenizer.to_str())
    plain.no_truncation()
    plain.no_padding()
    return plain, limit


def _together(vectors: list[list[float]], weights: list[int]) -> tuple[float, ...]:
    """One vector for a text read in several windows: their mean by tokens, at unit length as the model's own
    vectors are."""
    if len(vectors) == 1:
        return tuple(vectors[0])
    total = sum(weights)
    mean = [sum(vector[i] * weight for vector, weight in zip(vectors, weights)) / total for i in range(len(vectors[0]))]
    length = math.sqrt(sum(x * x for x in mean)) or 1.0
    return tuple(x / length for x in mean)


def _resolve(model: str) -> str:
    """`bge-small-en-v1.5` for `BAAI/bge-small-en-v1.5`: a name without its owner is looked up among the
    models fastembed knows, when exactly one ends with it."""
    if "/" in model:
        return model
    if model == "default":
        return DEFAULT
    found = [name for name in _supported() if name.rpartition("/")[2].lower() == model.lower()]
    return found[0] if len(found) == 1 else model


def _whole(env, name: str) -> int | None:
    value = (env.get(name) or "").strip()
    if not value:
        return None
    if not (value.isascii() and value.isdigit() and int(value) > 0):
        raise ValueError(f"{name} must be a positive whole number")
    return int(value)


def embedder(model, env=None):
    """The `ihub.embedders` entry point."""
    env = os.environ if env is None else env
    offline = (env.get("FASTEMBED_OFFLINE") or env.get("HF_HUB_OFFLINE") or "").strip().lower() in ("1", "true", "yes")
    return Direct(lambda context: FastEmbedder(
        _resolve(model), model_id=context.model_id, telemetry=context.telemetry, profile=context.profile,
        cache_dir=(env.get("FASTEMBED_CACHE_PATH") or "").strip() or None, threads=_whole(env, "FASTEMBED_THREADS"),
        offline=offline, batch=_whole(env, "FASTEMBED_BATCH") or 32,
        window=_whole(env, "FASTEMBED_WINDOW_TOKENS") or WINDOW))
