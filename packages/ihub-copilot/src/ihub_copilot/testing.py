"""A stand-in for the Copilot SDK for offline tests: the part of it `ihub_copilot` uses, driven by a scripted
model. Give it to a runtime: `Runtime(home, sdk=FakeSdk(script=...))`.

A script is called with the session and what the model just heard (the prompt, then the tool results by call)
and returns ("text", text), ("tools", [(call, name, arguments), ...]) or ("tools", [...], text), or
("error", {...}) for a session error. It may also raise, or sleep.
"""
import asyncio
from dataclasses import dataclass, field
from types import SimpleNamespace
from typing import Any


@dataclass
class Tool:
    name: str
    description: str
    handler: Any = None
    parameters: dict | None = None
    skip_permission: bool = False


@dataclass
class ToolResult:
    text_result_for_llm: str
    result_type: str = "success"


@dataclass
class ModelsListRequest:
    git_hub_token: str | None = None


def listed(model_id, name=None, *, vendor="OpenAI", window=1_000_000, output=128_000, prices=(10.0, 50.0, 1.0),
           state="enabled", tools=True, category="lightweight"):
    limits = None if window is None else SimpleNamespace(max_context_window_tokens=window, max_output_tokens=output,
                                                       max_prompt_tokens=window - (output or 0))
    billing = None if prices is None else SimpleNamespace(token_prices=SimpleNamespace(
        input_price=prices[0], output_price=prices[1], cache_read_price=prices[2], cache_write_price=None,
        batch_size=1_000_000))
    return SimpleNamespace(id=model_id, name=name or model_id, vendor=vendor, billing=billing,
                           capabilities=SimpleNamespace(limits=limits, supports=SimpleNamespace(tool_calls=tools)),
                           policy=SimpleNamespace(state=SimpleNamespace(value=state)) if state else None,
                           model_picker_category=SimpleNamespace(value=category), supported_reasoning_efforts=["low", "high"])


class Session:
    def __init__(self, client, options, number):
        self.client, self.options, self.session_id = client, options, f"session-{number}"
        self.heard, self.aborted, self.disconnected, self.task = [], False, False, None

    def _emit(self, kind, **data):
        self.options["events"]["on_event"](SimpleNamespace(type=SimpleNamespace(value=kind), data=SimpleNamespace(**data)))

    async def send_and_wait(self, prompt, *, timeout=60.0):
        self.task = asyncio.current_task()
        heard, sdk = prompt, self.client.sdk
        while True:
            self.heard.append(heard)
            reply = sdk.script(self, heard)
            if asyncio.iscoroutine(reply):
                reply = await reply
            kind, body, *rest = reply
            if kind == "error":
                self._emit("session.error", **{"message": "failed", "status_code": None, "error_code": None,
                                               "retry_after_seconds": None, "dlp_block": None, **body})
                raise RuntimeError("Execution failed")
            usage = sdk.usage(self, heard)
            self._emit("assistant.usage", model=self.options["model"], response_model=None, **usage)
            if kind == "text":
                self._emit("assistant.message", content=body, tool_requests=None)
                return SimpleNamespace(type=SimpleNamespace(value="assistant.message"), data=SimpleNamespace(content=body))
            requests = [SimpleNamespace(tool_call_id=call, name=name, arguments=arguments) for call, name, arguments in body]
            self._emit("assistant.message", content=rest[0] if rest else "", tool_requests=requests)
            handlers = {tool.name: tool.handler for tool in self.options["tools"]["definitions"]}

            async def invoke(request):
                result = await handlers[request.name](SimpleNamespace(
                    tool_call_id=request.tool_call_id, tool_name=request.name, arguments=request.arguments))
                return request.tool_call_id, result.text_result_for_llm
            if sdk.one_at_a_time:  # the runtime may ask for one result before it asks for the next
                heard = dict([await invoke(request) for request in requests])
            else:
                heard = dict(await asyncio.gather(*map(invoke, requests)))

    async def abort(self):
        self.aborted = True
        if self.task is not None:
            self.task.cancel()

    async def disconnect(self):
        self.disconnected = True


class Client:
    def __init__(self, sdk, mode, runtime, github):
        self.sdk, self.mode, self.connection, self.github = sdk, mode, runtime, github
        self.started = self.stopped = self.forced = False
        self.sessions, self.deleted = [], []
        self.rpc = SimpleNamespace(models=SimpleNamespace(list=self._list_for))

    async def start(self):
        if self.sdk.start_error:
            raise self.sdk.start_error
        self.started = True

    async def stop(self):
        self.stopped = True

    async def force_stop(self):
        self.forced = True

    def _alive(self):
        if self.sdk.dead:
            raise RuntimeError("Client not connected")

    async def get_auth_status(self):
        self._alive()
        return SimpleNamespace(is_authenticated=self.sdk.login is not None, login=self.sdk.login, host="https://github.com")

    async def list_models(self):
        self._alive()
        self.sdk.listings.append(None)
        if self.sdk.login is None:
            raise RuntimeError("Request models.list failed with message: Not authenticated. Please authenticate first.")
        return list(self.sdk.models)

    async def _list_for(self, request):
        self._alive()
        self.sdk.listings.append(request.git_hub_token)
        return SimpleNamespace(models=list(self.sdk.models))

    async def create_session(self, **options):
        self._alive()
        provider = options.get("github", {}).get("token_provider")
        session = Session(self, options, len(self.sdk.sessions) + 1)
        session.token = provider({"host": "https://github.com", "session_id": session.session_id, "reason": "initial"}) if provider else None
        if asyncio.iscoroutine(session.token):
            session.token = await session.token
        self.sessions.append(session)
        self.sdk.sessions.append(session)
        return session

    async def delete_session(self, session_id):
        self._alive()
        self.deleted.append(session_id)


@dataclass
class FakeSdk:
    script: Any = lambda session, heard: ("text", "ok")
    usage: Any = lambda session, heard: {"input_tokens": 10, "output_tokens": 2, "cache_read_tokens": 0,
                                         "cache_write_tokens": 0, "reasoning_tokens": 0}
    models: list = field(default_factory=lambda: [listed("auto", window=None, prices=None, state=None), listed("small")])
    login: str | None = "octo"
    one_at_a_time: bool = False
    dead: bool = False
    start_error: Exception | None = None
    clients: list = field(default_factory=list)
    sessions: list = field(default_factory=list)
    listings: list = field(default_factory=list)

    def __post_init__(self):
        sdk = self
        self.Tool, self.ToolResult = Tool, ToolResult
        self.rpc = SimpleNamespace(ModelsListRequest=ModelsListRequest)

        class RuntimeConnection:
            @staticmethod
            def for_spawned_stdio(**options):
                return options
        self.RuntimeConnection = RuntimeConnection

        def client(*, mode, runtime, github=None):
            made = Client(sdk, mode, runtime, github)
            sdk.clients.append(made)
            return made
        self.CopilotClient = client
