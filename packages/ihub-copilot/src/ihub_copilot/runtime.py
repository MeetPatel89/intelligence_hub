"""One GitHub Copilot runtime for this process, and the thread that speaks to it.

The Copilot SDK drives the Copilot CLI's agent runtime, a program of its own. It is started here at first use as
a child process, so it can fail without taking this process with it, in the SDK's empty mode: no built-in
tools, no MCP servers, no configuration read from the machine, and nothing the model asks for is allowed. The
SDK is asyncio only, so one thread runs an event loop for it and every caller waits on that loop.

A call runs on somebody's Copilot (`Account`): the sign-in of this machine, which the `copilot` CLI stored in
its home directory, or a token of one person, handed to each session. A runtime made without a home has no
sign-in: its files go to a private temporary directory and every session must bring a token.
"""
from __future__ import annotations

import asyncio
from collections import OrderedDict
from collections.abc import Callable, Mapping
import concurrent.futures
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from decimal import Decimal
import logging
import os
from pathlib import Path
import secrets
import tempfile
import threading
import time

from ihub_core import (
    AuthenticationError, ContentFilterError, ContextLengthError, InvalidRequestError, MissingDependencyError,
    ModelProfile, ProviderError, ProviderTimeoutError, RateLimitError, TokenPrices, UnavailableError,
)

logger = logging.getLogger(__name__)

# One AI credit is one US cent: what GitHub bills Copilot usage in.
CREDIT_USD = Decimal("0.01")
# What the child process is told of this process's environment: where programs and certificates are and how
# to reach the network. Keys and passwords of the application are not its business.
PASSED = ("PATH", "HOME", "USER", "LOGNAME", "LANG", "LC_ALL", "TZ", "TMPDIR", "TEMP", "TMP", "XDG_CACHE_HOME",
          "XDG_CONFIG_HOME", "XDG_DATA_HOME", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "SYSTEMROOT", "APPDATA",
          "LOCALAPPDATA", "USERPROFILE", "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy",
          "no_proxy", "SSL_CERT_FILE", "SSL_CERT_DIR", "NODE_EXTRA_CA_CERTS", "COPILOT_CLI_PATH")
# Tokens the runtime reads for itself, passed only where the machine's own sign-in is what a call runs on.
SIGN_IN = ("COPILOT_GITHUB_TOKEN", "GH_TOKEN", "GITHUB_TOKEN", "GH_HOST")


@dataclass(frozen=True)
class Token:
    """A GitHub token of one person and the seconds it still lasts. The runtime wants more than an hour."""
    value: str = field(repr=False)
    expires_in: int


@dataclass(frozen=True)
class Account:
    """Whose Copilot a call runs on, and so who pays for it. `token` is asked whenever a session needs one;
    without it the call runs on the sign-in of this machine. `name` keeps people apart (their limit of calls
    at once, their list of models) and is never a credential."""
    name: str = "machine"
    token: Callable[[], Token] | None = field(default=None, repr=False, compare=False)


MACHINE = Account()


@dataclass(frozen=True)
class CopilotModel:
    """A model a Copilot subscription offers, with its limits and its price in US dollars per million tokens."""
    id: str
    name: str
    vendor: str | None = None
    context_window: int | None = None
    max_output_tokens: int | None = None
    tools: bool = True
    enabled: bool = True
    prices: TokenPrices | None = None
    category: str | None = None
    efforts: tuple[str, ...] = ()

    def profile(self) -> ModelProfile:
        window, output = self.context_window, self.max_output_tokens
        if window and output and output >= window:
            output = None
        family = {"openai": "openai", "anthropic": "anthropic"}.get((self.vendor or "").lower())
        return ModelProfile(family=family, context_window=window or None, max_output_tokens=output or None,
                            prices=self.prices)


def _whole(value) -> int | None:
    return value if type(value) is int and value > 0 else None


def _prices(billing) -> TokenPrices | None:
    """Copilot prices a model in credits for a batch of tokens (a million): here as dollars per million."""
    listed = getattr(billing, "token_prices", None)
    if listed is None or listed.input_price is None or listed.output_price is None:
        return None
    batch = _whole(getattr(listed, "batch_size", None)) or 1_000_000

    def usd(credits):
        return None if credits is None else Decimal(str(credits)) * CREDIT_USD * 1_000_000 / batch
    try:
        return TokenPrices(usd(listed.input_price), usd(listed.output_price), usd(listed.cache_read_price),
                           usd(getattr(listed, "cache_write_price", None)))
    except ValueError:
        return None


def _model(listed) -> CopilotModel | None:
    """What the app keeps of a listed model. `auto`, which lets Copilot choose, has no limits or price to
    budget a run with, and is left out."""
    limits = getattr(getattr(listed, "capabilities", None), "limits", None)
    if listed.id == "auto" or limits is None:
        return None
    supports = getattr(listed.capabilities, "supports", None)
    state = getattr(getattr(listed, "policy", None), "state", None)
    category = getattr(listed, "model_picker_category", None)
    return CopilotModel(
        listed.id, listed.name or listed.id, getattr(listed, "vendor", None),
        _whole(limits.max_context_window_tokens), _whole(limits.max_output_tokens),
        tools=getattr(supports, "tool_calls", None) is not False,
        enabled=state is None or getattr(state, "value", state) == "enabled",
        prices=_prices(getattr(listed, "billing", None)),
        category=getattr(category, "value", category),
        efforts=tuple(getattr(listed, "supported_reasoning_efforts", None) or ()))


def failure(message: str, *, status: int | None = None, code: str | None = None,
            retry_after: float | None = None, filtered: bool = False) -> ProviderError:
    """The error of this app for what the runtime said went wrong. The text is the runtime's own, which names
    models and limits and no credential."""
    text, low, code = message.strip(), message.lower(), (code or "").lower()
    if status in (401, 403) or "not authenticated" in low or "authenticate first" in low or "unauthorized" in low:
        return AuthenticationError(f"GitHub Copilot refused the sign-in: {text}")
    if status == 429 or code == "rate_limited":
        return RateLimitError(f"GitHub Copilot is rate limited: {text}", retry_after=retry_after)
    if status == 402 or "quota" in code or "quota" in low or "credits" in low or "billing" in code:
        return InvalidRequestError(f"GitHub Copilot has no credits left for this account: {text}")
    if filtered or "content_filter" in code or "content filter" in low:
        return ContentFilterError(f"GitHub Copilot filtered the request: {text}")
    if "context_length" in code or "prompt_too_long" in code or "context window" in low or "too long" in low:
        return ContextLengthError(f"The request is too long for this Copilot model: {text}")
    if status is not None and status >= 500:
        return UnavailableError(f"GitHub Copilot is unavailable (HTTP {status}): {text}")
    return InvalidRequestError(f"GitHub Copilot refused the request: {text}")


def _lost(exc: BaseException) -> bool:
    """Whether this says the child process is gone, so the next call needs a new one."""
    if isinstance(exc, (ConnectionError, EOFError)) or type(exc).__name__ == "ProcessExitedError":
        return True
    return isinstance(exc, RuntimeError) and "connect" in str(exc).lower()


def load_sdk():
    try:
        import copilot
    except ImportError as exc:  # the package declares it: only a broken installation gets here
        raise MissingDependencyError("microsoft-copilot-sdk") from exc
    return copilot


NO_RUNTIME = ("This deployment holds no GitHub Copilot runtime and downloads none (COPILOT_SKIP_CLI_DOWNLOAD), "
              "so nobody here can use their own Copilot.")


# What the SDK finds its runtime by, in this process's environment. To tell which runtime a machine takes it
# starts a program of the system (`ldd`), so its answer is kept for a while and not asked for at every request.
PLACED = ("COPILOT_CLI_PATH", "COPILOT_SKIP_CLI_DOWNLOAD", "COPILOT_CLI_EXTRACT_DIR", "XDG_CACHE_HOME", "HOME")
LOOK_S = 60.0
_looked: tuple[tuple, float, str | None] | None = None


def missing(*, now: bool = False) -> str | None:
    """Why no Copilot runtime can be started here, when none can: no setting names the program
    (`COPILOT_CLI_PATH`), this machine keeps none, and the SDK may not download one
    (`COPILOT_SKIP_CLI_DOWNLOAD`), as in an image that was built without it. The runtime is not started and
    the network is not asked. What was found is kept for a minute under the same settings; `now` looks again."""
    global _looked
    asked, kept = tuple(os.environ.get(name) for name in PLACED), _looked
    if not now and kept is not None and kept[0] == asked and time.monotonic() - kept[1] < LOOK_S:
        return kept[2]
    found = _look()
    _looked = (asked, time.monotonic(), found)
    return found


def _look() -> str | None:
    if (os.environ.get("COPILOT_CLI_PATH") or "").strip():
        return None  # a program somebody names is theirs to get right
    if (os.environ.get("COPILOT_SKIP_CLI_DOWNLOAD") or "").strip().lower() not in ("1", "true", "yes"):
        return None  # the SDK downloads the runtime it was built for at a first call
    try:
        from copilot._cli_download import ensure_runtime_wrapper
    except ImportError:  # an SDK that keeps its runtime another way: a first call finds out
        return None
    try:
        ensure_runtime_wrapper()  # the SDK's own look at what it keeps, which fetches nothing with downloads off
    except Exception:
        return NO_RUNTIME
    return None


class Runtime:
    """The Copilot runtime of this process. `home` is the Copilot home that holds this machine's sign-in
    (`~/.copilot`); without one the runtime is a server's, which trusts no sign-in of the machine."""

    def __init__(self, home: str | os.PathLike | None = None, *, sdk=None, env: Mapping[str, str] | None = None,
                 max_calls: int = 8, max_per_account: int = 4, catalog_ttl: float = 600.0, idle_s: float = 600.0,
                 max_parked: int = 64):
        self.home = Path(home).expanduser() if home is not None else None
        self.max_calls, self.max_per_account = max(1, max_calls), max(1, max_per_account)
        self.catalog_ttl, self.idle_s, self.max_parked = catalog_ttl, idle_s, max_parked
        self._sdk, self._env = sdk, dict(os.environ if env is None else env)
        self._lock = threading.Lock()
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._client = None
        self._private: tempfile.TemporaryDirectory | None = None
        # Made here and first awaited on the runtime's loop, which is the loop they then belong to.
        self._starting, self._all = asyncio.Lock(), asyncio.Semaphore(self.max_calls)
        self._each: dict[str, tuple[asyncio.Semaphore, int]] = {}
        self._catalogs: OrderedDict[str, tuple[float, tuple[CopilotModel, ...]]] = OrderedDict()
        # Sessions waiting at the model's tool requests for the app to come back with the results.
        self.parked: OrderedDict[str, object] = OrderedDict()
        self.closed = False

    # ------------------------------------------------------------ the loop

    @property
    def sdk(self):
        if self._sdk is None:
            self._sdk = load_sdk()
        return self._sdk

    def _running(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self.closed:
                raise UnavailableError("The GitHub Copilot runtime of this process was closed")
            if self._loop is None:
                loop = asyncio.new_event_loop()
                thread = threading.Thread(target=loop.run_forever, name="copilot-runtime", daemon=True)
                thread.start()
                self._loop, self._thread = loop, thread
            return self._loop

    def submit(self, coroutine) -> concurrent.futures.Future:
        """Run this on the runtime's loop. Its result is waited for from any thread."""
        try:
            return asyncio.run_coroutine_threadsafe(coroutine, self._running())
        except BaseException:
            coroutine.close()
            raise

    def run(self, coroutine, timeout: float | None = None):
        future = self.submit(coroutine)
        try:
            return future.result(timeout)
        except concurrent.futures.TimeoutError:
            future.cancel()
            raise ProviderTimeoutError("GitHub Copilot did not answer in time") from None

    # ------------------------------------------------------------ the child process

    def _child_env(self) -> dict[str, str]:
        names = PASSED + (SIGN_IN if self.home is not None else ())
        return {name: self._env[name] for name in names if self._env.get(name)}

    async def client(self):
        """The SDK client, started when first asked for and again after the child process died."""
        async with self._starting:
            if self._client is None:
                sdk, home = self.sdk, self.home
                if home is None:
                    self._private = self._private or tempfile.TemporaryDirectory(prefix="ihub-copilot-")
                    home = Path(self._private.name)
                connection = sdk.RuntimeConnection.for_spawned_stdio(base_directory=str(home), env=self._child_env())
                client = sdk.CopilotClient(mode="empty", runtime=connection,
                                           github={"use_logged_in_user": self.home is not None})
                try:
                    await client.start()
                except Exception as exc:
                    raise UnavailableError(f"The GitHub Copilot runtime did not start ({type(exc).__name__})") from exc
                self._client = client
            return self._client

    async def dropped(self, client, exc: BaseException) -> ProviderError | None:
        """If `exc` says the child process is gone, forget it so the next call starts another, and say so."""
        if not _lost(exc):
            return None
        if self._client is client:
            self._client = None
            for live in list(self.parked.values()):
                live.dead = True
            self.parked.clear()
            try:
                await asyncio.wait_for(client.force_stop(), 5)
            except Exception:
                pass
        return UnavailableError("The GitHub Copilot runtime stopped; the next call starts it again")

    def signed_in(self, account: Account) -> None:
        if account.token is None and self.home is None:
            raise AuthenticationError("Connect your GitHub Copilot: this server uses no sign-in of its own")

    def session_auth(self, account: Account) -> dict:
        """What a new session is told about whose it is."""
        self.signed_in(account)
        if account.token is None:
            return {}

        async def provide(_args):
            # Off the runtime's loop: an application reads the token from its store, and may renew it first.
            token = await asyncio.to_thread(account.token)
            return {"kind": "token", "accessToken": token.value, "expiresIn": int(token.expires_in)}
        return {"github": {"token_provider": provide}}

    # ------------------------------------------------------------ limits

    @asynccontextmanager
    async def slot(self, account: Account):
        """Room for one model call: a limit for this process and one for each account."""
        own, users = self._each.get(account.name) or (asyncio.Semaphore(self.max_per_account), 0)
        self._each[account.name] = (own, users + 1)
        try:
            async with own, self._all:
                yield
        finally:
            own, users = self._each[account.name]
            if users <= 1:
                del self._each[account.name]
            else:
                self._each[account.name] = (own, users - 1)

    # ------------------------------------------------------------ what the account offers

    async def status(self) -> dict:
        """Whether this machine is signed in to Copilot, and as whom."""
        if self.home is None:
            return {"signed_in": False, "login": None, "host": None}
        client = await self.client()
        try:
            auth = await client.get_auth_status()
        except Exception as exc:
            raise (await self.dropped(client, exc)) or failure(str(exc)) from exc
        return {"signed_in": bool(auth.is_authenticated), "login": auth.login, "host": auth.host}

    async def models(self, account: Account = MACHINE) -> tuple[CopilotModel, ...]:
        """The models this account may use, asked of Copilot at most once in `catalog_ttl` seconds."""
        self.signed_in(account)
        kept = self._catalogs.get(account.name)
        if kept and time.monotonic() - kept[0] < self.catalog_ttl:
            return kept[1]
        client = await self.client()
        try:
            if account.token is None:
                listed = await client.list_models()
            else:
                token = await asyncio.to_thread(account.token)
                request = self.sdk.rpc.ModelsListRequest(git_hub_token=token.value)
                listed = (await client.rpc.models.list(request)).models
        except ProviderError:
            raise
        except Exception as exc:
            raise (await self.dropped(client, exc)) or failure(str(exc)) from exc
        models = tuple(model for model in map(_model, listed) if model is not None)
        self._catalogs[account.name] = (time.monotonic(), models)
        self._catalogs.move_to_end(account.name)
        while len(self._catalogs) > 512:
            self._catalogs.popitem(last=False)
        return models

    def forget(self, account: Account) -> None:
        """Drop what is kept of an account that is no longer connected: the models it lists."""
        self._catalogs.pop(account.name, None)

    # ------------------------------------------------------------ parked sessions

    def park(self, live) -> str:
        key = secrets.token_hex(12)
        live.parked_at = time.monotonic()
        self.parked[key] = live
        return key

    async def sweep(self) -> None:
        """Close the sessions nobody came back to: those parked longer than `idle_s`, and the oldest beyond
        `max_parked`."""
        now, stale = time.monotonic(), []
        for key, live in list(self.parked.items()):
            if now - live.parked_at > self.idle_s or len(self.parked) - len(stale) > self.max_parked:
                stale.append(self.parked.pop(key))
        for live in stale:
            await live.close()

    # ------------------------------------------------------------ the end

    async def _stop(self) -> None:
        for live in list(self.parked.values()):
            await live.close()
        self.parked.clear()
        client, self._client = self._client, None
        if client is not None:
            try:
                await asyncio.wait_for(client.stop(), 10)
            except BaseException:
                try:
                    await asyncio.wait_for(client.force_stop(), 5)
                except BaseException:
                    pass

    def close(self) -> None:
        """Stop the child process and the loop. Sessions still parked are deleted."""
        with self._lock:
            if self.closed:
                return
            loop, thread = self._loop, self._thread
        if loop is not None:
            try:
                asyncio.run_coroutine_threadsafe(self._stop(), loop).result(20)
            except BaseException:
                logger.warning("The GitHub Copilot runtime did not stop cleanly", exc_info=True)
            loop.call_soon_threadsafe(loop.stop)
            thread.join(5)
            if not thread.is_alive():
                loop.close()
        with self._lock:
            self.closed, self._loop, self._thread = True, None, None
        if self._private is not None:
            self._private.cleanup()
            self._private = None
