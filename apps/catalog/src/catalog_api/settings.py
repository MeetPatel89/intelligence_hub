"""Select models and translate legacy catalog configuration at the application boundary."""

from collections.abc import Mapping
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
from ihub_core import ModelProfile, TokenPrices
from ihub_semantic.budgets import DescribingBudget, HistoryBudget, InvestigationBudget, RunBudget


def load_profiles(path: str | None) -> dict[str, ModelProfile]:
    if not path:
        return {}
    try:
        data = json.loads(Path(path).read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Expected an object keyed by provider:model")
        profiles = {}
        for name, spec in data.items():
            provider, separator, model = name.partition(":")
            if not (provider and separator and model and isinstance(spec, dict)):
                raise ValueError("Expected a profile object keyed by provider:model")
            options = dict(spec)
            options.setdefault("family", provider if provider in ("openai", "anthropic") else None)
            if options.get("prices") is not None:
                options["prices"] = TokenPrices(**options["prices"])
            profiles[name] = ModelProfile(**options)
        return profiles
    except (ValueError, TypeError, OSError) as exc:
        raise ValueError(f"Invalid IHUB_MODEL_PROFILES_FILE: {exc}") from exc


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
    profiles: Mapping[str, ModelProfile] = field(default_factory=dict)
    budget: RunBudget = field(default_factory=RunBudget)
    # Recorded agent runs keep their content unless capture is turned off, for this many days (None: for good).
    run_content: bool = True
    run_retention_days: int | None = None
    # How many rows of an answer its run keeps (None: every row the answer returned).
    run_result_rows: int | None = None
    # How much of a conversation each agent is shown again with a follow-up, and for how many days a
    # conversation nobody adds to is kept (None: for good).
    assistant_history: HistoryBudget = field(default_factory=lambda: HistoryBudget(*HistoryBudget.DEFAULTS["ASSISTANT"]))
    answering_history: HistoryBudget = field(default_factory=lambda: HistoryBudget(*HistoryBudget.DEFAULTS["ANSWERING"]))
    conversation_retention_days: int | None = 30
    # Whether an answer may be summarized by the chat model, which is then shown figures of the result.
    answer_summary: bool = True
    # What one go of a fill-in may spend when a model writes the text definitions lack.
    describing: DescribingBudget = field(default_factory=DescribingBudget)
    investigating: InvestigationBudget = field(default_factory=InvestigationBudget)

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None):
        env = os.environ if env is None else env
        legacy_chat = env.get("LLM_MODEL") if env.get("LLM_BASE_URL") else None
        embedding_url = env.get("EMBEDDING_BASE_URL") or env.get("LLM_BASE_URL")
        legacy_embedding = env.get("EMBEDDING_MODEL") if embedding_url else None

        def select(modern_key, legacy_model, legacy_url, legacy_key):
            selected = env.get(modern_key) or (f"openai:{legacy_model}" if legacy_model else None)
            options = dict(env)
            for key, old in [("OPENAI_BASE_URL", legacy_url), ("OPENAI_API_KEY", legacy_key)]:
                if old and (not env.get(modern_key) or not options.get(key)):
                    options[key] = old
            return selected, options

        chat, chat_env = select("IHUB_CHAT_MODEL", legacy_chat, env.get("LLM_BASE_URL"), env.get("LLM_API_KEY"))
        embed, embed_env = select("IHUB_EMBEDDING_MODEL", legacy_embedding, embedding_url,
                                  env.get("EMBEDDING_API_KEY") or env.get("LLM_API_KEY"))
        telemetry = env.get("IHUB_TELEMETRY", "noop")
        if telemetry not in ("noop", "logging"):
            raise ValueError("IHUB_TELEMETRY must be noop or logging")
        # One switch, two defaults: recorded runs keep content unless it is turned off; logs print it only
        # when it is turned on. A value that is neither is refused, so a misspelt "false" cannot capture.
        capture = env.get("IHUB_CAPTURE_CONTENT", "").strip().lower()
        if capture not in ("", "true", "1", "yes", "false", "0", "no", "off"):
            raise ValueError("IHUB_CAPTURE_CONTENT must be true or false")
        retention = env.get("IHUB_RUN_RETENTION_DAYS", "").strip()
        if retention.lower() in ("", "never"):
            days = None
        elif retention.isascii() and retention.isdigit() and int(retention) > 0:
            days = int(retention)
        else:
            raise ValueError("IHUB_RUN_RETENTION_DAYS must be a positive whole number of days, or NEVER")
        kept = env.get("IHUB_RUN_RESULT_ROWS", "").strip()
        if kept and not (kept.isascii() and kept.isdigit()):
            raise ValueError("IHUB_RUN_RESULT_ROWS must be a whole number of rows, or blank to keep them all")
        kept_days = env.get("IHUB_CONVERSATION_RETENTION_DAYS", "").strip()
        if kept_days.lower() == "never":
            conversation_days = None
        elif not kept_days:
            conversation_days = 30
        elif kept_days.isascii() and kept_days.isdigit() and int(kept_days) > 0:
            conversation_days = int(kept_days)
        else:
            raise ValueError("IHUB_CONVERSATION_RETENTION_DAYS must be a positive whole number of days, or NEVER")
        summary = env.get("ANSWERING_SUMMARY", "").strip().lower()
        if summary not in ("", "true", "1", "yes", "false", "0", "no", "off"):
            raise ValueError("ANSWERING_SUMMARY must be true or false")
        profiles = load_profiles(env.get("IHUB_MODEL_PROFILES_FILE"))
        budget = RunBudget.from_env(env)
        for name in (chat, embed):
            if name:
                budget.validate_prices(name, profiles.get(name, ModelProfile()))
        describing = DescribingBudget.from_env(env)
        if chat:
            describing.validate_prices(chat, profiles.get(chat, ModelProfile()))
        return cls(chat, embed, chat_env, embed_env, telemetry, capture in ("true", "1", "yes"),
                   int(env.get("IHUB_MAX_CONCURRENCY", "8")), float(env.get("IHUB_HTTP_TIMEOUT", "90")),
                   env.get("IHUB_HTTP_PROXY"), env.get("IHUB_CA_BUNDLE"), profiles, budget,
                   run_content=capture not in ("false", "0", "no", "off"), run_retention_days=days,
                   run_result_rows=int(kept) if kept else None,
                   assistant_history=HistoryBudget.from_env("ASSISTANT", env),
                   answering_history=HistoryBudget.from_env("ANSWERING", env),
                   conversation_retention_days=conversation_days,
                   answer_summary=summary not in ("false", "0", "no", "off"), describing=describing,
                   investigating=InvestigationBudget.from_env(env))
