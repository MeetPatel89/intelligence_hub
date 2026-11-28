"""Local token estimates for already formatted provider inputs."""
from dataclasses import replace
from functools import cached_property, lru_cache
import json

import tiktoken
from ihub_core import ChatRequest, ModelProfile, TokenCount
from ihub_core.tokens import heuristic_text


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
            # Invalid deployment encoding or first-use download blocked by the network.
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
