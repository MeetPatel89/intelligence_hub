"""Local token estimates for already formatted provider inputs."""
from dataclasses import replace
from functools import cached_property, lru_cache
import json
import os

import tiktoken
from tiktoken import load as encoding_files
from ihub_core import ChatRequest, ModelProfile, TokenCount
from ihub_core.tokens import heuristic_text

OFFLINE = "TIKTOKEN_OFFLINE"  # count with the encoding files in TIKTOKEN_CACHE_DIR, and never ask the network


def offline() -> bool:
    return (os.environ.get(OFFLINE) or "").strip().lower() in ("1", "true", "yes")


def _keep_tiktoken_offline() -> None:
    """While TIKTOKEN_OFFLINE is set, tiktoken reads an encoding from its cache or not at all.

    tiktoken downloads an encoding the first time it is asked for one, and sets no time limit. Where its public
    address is not allowed, that request holds the first count for as long as the network takes to refuse
    it. The setting is read at each download, and holds for everything in the process that loads an
    encoding: a provider plug-in that calls tiktoken itself is refused at once, the same way."""
    read = encoding_files.read_file
    if getattr(read, "keeps_offline", False):
        return

    def read_file(blobpath: str) -> bytes:
        if blobpath.startswith(("http://", "https://")) and offline():
            raise OSError(f"{OFFLINE} is set, and {blobpath.rsplit('/', 1)[-1]} is not in TIKTOKEN_CACHE_DIR.")
        return read(blobpath)

    read_file.keeps_offline = True
    encoding_files.read_file = read_file


_keep_tiktoken_offline()


def load_encoding(model: str, profile: ModelProfile):
    name = profile.encoding
    if not name and profile.family != "anthropic":
        try:
            name = tiktoken.encoding_name_for_model(model)
        except KeyError:
            pass
    return tiktoken.get_encoding(name or "o200k_base")


class LocalCounter:
    def __init__(self, model: str, profile: ModelProfile):
        self.model = model
        self.profile = profile
        self._cached = lru_cache(maxsize=256)(self._length)

    @cached_property
    def encoder(self):
        try:
            return load_encoding(self.model, self.profile)
        except Exception:
            # An encoding the deployment does not have, a first-use download the network blocked, or one that
            # TIKTOKEN_OFFLINE kept from being asked for.
            return None

    @property
    def method(self):
        return "tokenizer" if self.encoder is not None else "heuristic"

    def _length(self, text: str) -> int:
        return len(self.encoder.encode_ordinary(text)) if self.encoder is not None else heuristic_text(text)

    def text(self, text: str) -> int:
        return self._cached(text) if len(text) <= 8192 else self._length(text)

    def estimate(self, codec, request: ChatRequest, messages_key: str) -> TokenCount:
        visible = tuple(message for message in request.messages if not message.provider_data)
        # A replayed assistant message is charged via its reported output usage.
        # Counting its neutral tool calls here as well would count the same output twice.
        body = codec.build(replace(request, messages=visible)).json
        def size(value):
            return self.text(json.dumps(value, ensure_ascii=False, separators=(",", ":")))
        total = 3 + sum(4 + size(item) for item in body[messages_key])
        total += sum(8 + size(tool) for tool in body.get("tools", []))
        for key in ("system", "text", "tool_choice"):
            if key in body:
                total += size(body[key])
        return TokenCount(total, self.method, len(request.messages) - len(visible))
