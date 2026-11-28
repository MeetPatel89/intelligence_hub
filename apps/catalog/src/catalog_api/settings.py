"""Select models and translate legacy catalog configuration at the application boundary."""

from collections.abc import Mapping
from dataclasses import dataclass, field
import os


@dataclass(frozen=True)
class Settings:
    chat_model: str | None
    embedding_model: str | None
    chat_env: Mapping[str, str] = field(repr=False)
    embedding_env: Mapping[str, str] = field(repr=False)
    telemetry: str = "noop"
    capture_content: bool = False
    concurrency: int = 8
    timeout: float = 90
    proxy: str | None = field(default=None, repr=False)
    ca_bundle: str | None = None

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None):
        env = os.environ if env is None else env
        legacy_chat = env.get("LLM_MODEL") if env.get("LLM_BASE_URL") else None
        embedding_url = env.get("EMBEDDING_BASE_URL") or env.get("LLM_BASE_URL")
        legacy_embedding = env.get("EMBEDDING_MODEL") if embedding_url else None

        def select(modern_key, legacy_model, legacy_url, legacy_key, provider="openai"):
            selected = env.get(modern_key) or (f"{provider}:{legacy_model}" if legacy_model else None)
            options = dict(env)
            for key, old in [("OPENAI_BASE_URL", legacy_url), ("OPENAI_API_KEY", legacy_key)]:
                if old and (not env.get(modern_key) or not options.get(key)):
                    options[key] = old
            return selected, options

        chat, chat_env = select("IHUB_CHAT_MODEL", legacy_chat, env.get("LLM_BASE_URL"), env.get("LLM_API_KEY"), "openai-chat")
        embed, embed_env = select("IHUB_EMBEDDING_MODEL", legacy_embedding, embedding_url,
                                  env.get("EMBEDDING_API_KEY") or env.get("LLM_API_KEY"))
        telemetry = env.get("IHUB_TELEMETRY", "noop")
        if telemetry not in ("noop", "logging"):
            raise ValueError("IHUB_TELEMETRY must be noop or logging")
        return cls(chat, embed, chat_env, embed_env, telemetry,
                   env.get("IHUB_CAPTURE_CONTENT", "").lower() in ("true", "1", "yes"),
                   int(env.get("IHUB_MAX_CONCURRENCY", "8")), float(env.get("IHUB_HTTP_TIMEOUT", "90")),
                   env.get("IHUB_HTTP_PROXY"), env.get("IHUB_CA_BUNDLE"))
