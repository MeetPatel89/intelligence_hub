"""GitHub Copilot models for Intelligence Hub, through the Copilot SDK (`copilot:<model>`).

Selected by name, a model runs on the sign-in of this machine. An application that serves several people makes
a `Runtime` without a home and a `CopilotChat` for each person's `Account`.
"""
import atexit
import os
from pathlib import Path
import threading

from ihub_providers import Direct

from .chat import CopilotChat
from .runtime import MACHINE, Account, CopilotModel, Runtime, Token
from .runtime import missing as runtime_missing

__all__ = ["MACHINE", "Account", "CopilotChat", "CopilotModel", "Runtime", "Token", "chat_model", "machine_runtime",
           "runtime_missing", "server_runtime"]

_lock = threading.Lock()
_machine: dict[str, Runtime] = {}


def _limit(env, name: str, default: int) -> int:
    value = (env.get(name) or "").strip()
    if not value:
        return default
    if not (value.isascii() and value.isdigit() and int(value) > 0):
        raise ValueError(f"{name} must be a positive whole number")
    return int(value)


def machine_runtime(env=None) -> Runtime:
    """The runtime that uses this machine's Copilot sign-in: one for the process, started at its first call."""
    env = os.environ if env is None else env
    home = str(Path(env.get("COPILOT_HOME") or Path.home() / ".copilot").expanduser())
    with _lock:
        runtime = _machine.get(home)
        if runtime is None or runtime.closed:
            runtime = _machine[home] = Runtime(home, env=env, max_calls=_limit(env, "COPILOT_MAX_CALLS", 8),
                                               max_per_account=_limit(env, "COPILOT_MAX_CALLS_PER_PERSON", 4))
        return runtime


def server_runtime(env=None) -> Runtime:
    """The runtime of a server whose people each bring their own token (`Account.token`): one for the process.
    It keeps its files in a directory of its own and trusts no Copilot sign-in of the machine."""
    env = os.environ if env is None else env
    with _lock:
        runtime = _machine.get("")
        if runtime is None or runtime.closed:
            runtime = _machine[""] = Runtime(None, env=env, max_calls=_limit(env, "COPILOT_MAX_CALLS", 8),
                                             max_per_account=_limit(env, "COPILOT_MAX_CALLS_PER_PERSON", 4))
        return runtime


@atexit.register
def _close() -> None:
    for runtime in list(_machine.values()):
        runtime.close()


def chat_model(model, env=None):
    """The `ihub.chat_models` entry point."""
    env = os.environ if env is None else env
    return Direct(lambda context: CopilotChat(
        model, runtime=machine_runtime(env), model_id=context.model_id, telemetry=context.telemetry,
        profile=context.profile, retry=context.retry, effort=(env.get("COPILOT_REASONING_EFFORT") or "").strip() or None))
