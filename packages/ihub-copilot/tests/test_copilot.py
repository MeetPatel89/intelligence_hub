"""`copilot:<model>` against a stand-in for the Copilot SDK: no network, no child process, no sign-in."""
import asyncio
from decimal import Decimal
import json
import threading
import time

import pytest

from ihub_core import (
    AuthenticationError, ChatRequest, InvalidRequestError, Message, ModelProfile, ProviderTimeoutError,
    RateLimitError, ResponseFormatError, RetryPolicy, ToolSpec, UnavailableError, Usage, load_plugin,
)
from ihub_core.errors import run_deadline
from ihub_copilot import MACHINE, Account, CopilotChat, Runtime, Token
from ihub_copilot.chat import JSON_RULE, NO_TOOLS_RULE, TRANSCRIPT_RULE
from ihub_copilot.testing import FakeSdk, listed
from ihub_providers import Direct

TOOLS = (ToolSpec("search", "Search the catalog.", {"type": "object", "properties": {"query": {"type": "string"}}}),
         ToolSpec("describe", "The fields of a dataset.", {"type": "object", "properties": {"name": {"type": "string"}}}))
ASK = (Message.from_text("system", "Rules"), Message.from_text("user", "Which datasets hold renewals?"))


@pytest.fixture
def made(tmp_path):
    runtimes = []

    def make(sdk=None, *, home=True, env=None, **options):
        sdk = sdk or FakeSdk()
        runtime = Runtime(tmp_path / "home" if home else None, sdk=sdk, env=env if env is not None else {}, **options)
        runtimes.append(runtime)
        return sdk, runtime
    yield make
    for runtime in runtimes:
        runtime.close()


def results(reply, text=lambda call: f"result of {call.name}"):
    return [Message.from_text("tool", text(call), tool_call_id=call.id) for call in reply.message.tool_calls]


def test_a_plain_call_is_one_session_with_our_instructions_and_nothing_else(made):
    sdk, runtime = made(env={"PATH": "/bin", "HOME": "/home/u", "OPENAI_API_KEY": "secret", "CATALOG_STORE": "postgresql://u:p@h/db",
                             "GH_TOKEN": "gh", "HTTPS_PROXY": "http://proxy"})
    chat = CopilotChat("small", runtime=runtime)
    reply = chat.complete(ChatRequest(ASK))
    assert reply.message.text == "ok" and reply.usage == Usage(10, 2) and reply.finish_reason == "stop"
    assert reply.served_model == "small" and chat.model_id == "copilot:small"
    client, (session,) = sdk.clients[0], sdk.sessions
    # Empty mode, a child process of its own, and only what a program needs of this process's environment.
    assert client.mode == "empty" and client.github == {"use_logged_in_user": True}
    assert client.connection["base_directory"] == str(runtime.home)
    assert client.connection["env"] == {"PATH": "/bin", "HOME": "/home/u", "GH_TOKEN": "gh", "HTTPS_PROXY": "http://proxy"}
    options = session.options
    assert options["model"] == "small" and options["system_message"] == {"mode": "replace", "content": "Rules"}
    assert options["tools"] == {"definitions": [], "available_tools": []}
    assert options["state"] == {"infinite_sessions": {"enabled": False}} and options["enable_config_discovery"] is False
    assert "permissions" not in options and "github" not in options and "inference" not in options
    assert session.heard == ["Which datasets hold renewals?"]
    # Nothing of the session is left: it was disconnected and deleted, and none waits.
    assert session.disconnected and client.deleted == [session.session_id] and not runtime.parked


@pytest.mark.parametrize("one_at_a_time", [False, True])
def test_a_tool_loop_continues_the_session_that_waits_at_the_models_requests(made, one_at_a_time):
    def script(session, heard):
        if len(session.heard) == 1:
            return "tools", [("c1", "search", {"query": "renewals"}), ("c2", "search", {"query": "licenses"})], "Looking."
        if len(session.heard) == 2:
            return "tools", [("c3", "describe", {"name": "renewals"})]
        return "text", "The renewals dataset."
    sdk, runtime = made(FakeSdk(script=script, one_at_a_time=one_at_a_time,
                                usage=lambda session, heard: {"input_tokens": 100 * len(session.heard), "output_tokens": 7,
                                                              "cache_read_tokens": 40, "cache_write_tokens": 0, "reasoning_tokens": 3}))
    chat = CopilotChat("small", runtime=runtime)
    messages = list(ASK)
    first = chat.complete(ChatRequest(tuple(messages), TOOLS))
    assert [(c.id, c.name, c.parse_arguments()) for c in first.message.tool_calls] == [
        ("c1", "search", {"query": "renewals"}), ("c2", "search", {"query": "licenses"})]
    assert first.message.text == "Looking." and first.finish_reason == "tool_calls"
    assert first.usage == Usage(100, 7, cached_input_tokens=40, reasoning_tokens=3)
    assert len(runtime.parked) == 1 and first.message.provider_data["copilot"]["live"] in runtime.parked
    messages += [first.message, *results(first)]
    second = chat.complete(ChatRequest(tuple(messages), TOOLS))
    assert [c.id for c in second.message.tool_calls] == ["c3"] and second.usage.input_tokens == 200  # this call's own
    messages += [second.message, *results(second)]
    last = chat.complete(ChatRequest(tuple(messages), TOOLS))
    assert last.message.text == "The renewals dataset." and not last.message.tool_calls and last.usage.input_tokens == 300
    # One session heard the question, then each round of results: the app's messages were not sent again.
    (session,) = sdk.sessions
    assert session.heard == ["Which datasets hold renewals?", {"c1": "result of search", "c2": "result of search"},
                             {"c3": "result of describe"}]
    assert [tool.name for tool in session.options["tools"]["definitions"]] == ["search", "describe"]
    assert session.options["tools"]["available_tools"] == ["custom:*"]
    assert all(tool.skip_permission for tool in session.options["tools"]["definitions"])
    assert not runtime.parked and sdk.clients[0].deleted == ["session-1"]


def test_a_request_that_is_not_the_parked_conversation_starts_again_from_a_transcript(made):
    def script(session, heard):
        if isinstance(heard, str) and "Tool result" in heard:
            return "text", "Answered from the transcript."
        return "tools", [("c1", "search", {"query": "renewals"})]
    sdk, runtime = made(FakeSdk(script=script))
    chat = CopilotChat("small", runtime=runtime)
    first = chat.complete(ChatRequest(ASK, TOOLS))
    # The app shortened the question before it came back: the session that waits knows another conversation.
    rewritten = (ASK[0], Message.from_text("user", "Renewals?"), first.message, *results(first))
    reply = chat.complete(ChatRequest(rewritten, TOOLS))
    assert reply.message.text == "Answered from the transcript."
    old, new = sdk.sessions
    assert old.aborted and sdk.clients[0].deleted == ["session-1", "session-2"] and not runtime.parked
    assert new.options["system_message"]["content"] == "Rules\n\n" + TRANSCRIPT_RULE
    assert new.heard == ["User:\nRenewals?\n\nAssistant called tools:\n"
                         '[{"call": "c1", "name": "search", "arguments": {"query": "renewals"}}]\n\n'
                         "Tool result of search (call c1):\nresult of search"]


def test_results_for_other_calls_and_a_reply_without_its_provider_data_do_not_continue(made):
    sdk, runtime = made(FakeSdk(script=lambda session, heard: ("tools", [("c1", "search", {})])
                                if not isinstance(heard, str) or "Tool result" not in heard else ("text", "done")))
    chat = CopilotChat("small", runtime=runtime)
    first = chat.complete(ChatRequest(ASK, TOOLS))
    wrong = (*ASK, first.message, Message.from_text("tool", "x", tool_call_id="another"))
    assert chat.complete(ChatRequest(wrong, TOOLS)).message.text == "done"
    assert sdk.sessions[0].aborted and len(sdk.sessions) == 2
    again = chat.complete(ChatRequest(ASK, TOOLS))
    bare = (*ASK, Message("assistant", tool_calls=again.message.tool_calls), *results(again))
    assert chat.complete(ChatRequest(bare, TOOLS)).message.text == "done"
    assert len(sdk.sessions) == 4 and len(runtime.parked) == 1  # the one nobody named waits for the sweep


def test_a_text_reply_is_asked_for_by_declaring_no_tools(made):
    sdk, runtime = made()
    chat = CopilotChat("small", runtime=runtime, effort="low")
    chat.complete(ChatRequest(ASK, TOOLS, tool_choice="none"))
    options = sdk.sessions[0].options
    assert options["tools"] == {"definitions": [], "available_tools": []}
    assert options["system_message"]["content"] == "Rules\n\n" + NO_TOOLS_RULE
    assert options["inference"] == {"reasoning_effort": "low"}


def test_json_is_asked_for_in_the_instructions_and_read_out_of_a_fence(made):
    sdk, runtime = made(FakeSdk(script=lambda session, heard: ("text", '```json\n{"city": "Paris"}\n```')))
    reply = CopilotChat("small", runtime=runtime).complete(ChatRequest((Message.from_text("user", "Where?"),), json_output=True))
    assert json.loads(reply.message.text) == {"city": "Paris"}
    assert sdk.sessions[0].options["system_message"]["content"] == JSON_RULE


def test_an_empty_reply_is_a_format_error_that_keeps_its_usage(made):
    sdk, runtime = made(FakeSdk(script=lambda session, heard: ("text", "  ")))
    with pytest.raises(ResponseFormatError) as caught:
        CopilotChat("small", runtime=runtime).complete(ChatRequest(ASK))
    assert caught.value.usage == Usage(10, 2) and sdk.clients[0].deleted == ["session-1"]


@pytest.mark.parametrize("error, kind, says", [
    ({"message": "Too many requests", "status_code": 429, "retry_after_seconds": 7.0}, RateLimitError, "rate limited"),
    ({"message": "Bad credentials", "status_code": 401}, AuthenticationError, "refused the sign-in"),
    ({"message": "You have no AI credits left", "status_code": 402}, InvalidRequestError, "no credits left"),
    ({"message": 'Execution failed: Model "none" is not available.'}, InvalidRequestError, "is not available"),
    ({"message": "Upstream failed", "status_code": 503}, UnavailableError, "HTTP 503"),
])
def test_what_the_runtime_says_went_wrong_becomes_this_apps_error(made, error, kind, says):
    sdk, runtime = made(FakeSdk(script=lambda session, heard: ("error", error)))
    with pytest.raises(kind, match=says) as caught:
        CopilotChat("small", runtime=runtime).complete(ChatRequest(ASK))
    if kind is RateLimitError:
        assert caught.value.retry_after == 7.0
    assert sdk.clients[0].deleted == ["session-1"] and not runtime.parked


def test_a_call_ends_at_the_runs_deadline_and_takes_its_session_with_it(made):
    async def slow(session, heard):
        await asyncio.sleep(30)
    sdk, runtime = made(FakeSdk(script=slow))
    chat = CopilotChat("small", runtime=runtime)
    token = run_deadline.set(time.monotonic() + 0.2)
    try:
        started = time.monotonic()
        with pytest.raises(ProviderTimeoutError):
            chat.complete(ChatRequest(ASK))
    finally:
        run_deadline.reset(token)
    assert time.monotonic() - started < 5
    assert sdk.sessions[0].aborted and sdk.clients[0].deleted == ["session-1"]


def test_a_runtime_that_died_is_started_again_by_the_next_call(made):
    sdk, runtime = made()
    chat = CopilotChat("small", runtime=runtime)
    parked = CopilotChat("small", runtime=runtime)
    sdk.script = lambda session, heard: ("tools", [("c1", "search", {})])
    waiting = parked.complete(ChatRequest(ASK, TOOLS))
    sdk.dead = True
    with pytest.raises(UnavailableError, match="starts it again"):
        chat.complete(ChatRequest(ASK))
    assert sdk.clients[0].forced and not runtime.parked
    sdk.dead, sdk.script = False, lambda session, heard: ("text", "back")
    assert chat.complete(ChatRequest(ASK)).message.text == "back" and len(sdk.clients) == 2
    # What waited in the process that died cannot be continued: the conversation starts again.
    assert parked.complete(ChatRequest((*ASK, waiting.message, *results(waiting)), TOOLS)).message.text == "back"


def test_a_runtime_that_does_not_start_is_unavailable(made):
    sdk, runtime = made(FakeSdk(start_error=OSError("no such file")))
    with pytest.raises(UnavailableError, match="did not start"):
        CopilotChat("small", runtime=runtime).complete(ChatRequest(ASK))


def test_a_server_runs_each_persons_call_on_that_persons_token(made):
    sdk, runtime = made(home=False, env={"PATH": "/bin", "GH_TOKEN": "machine-token"})
    asked = []

    def token_of(name):
        def token():
            asked.append(name)
            return Token(f"token-of-{name}", 8 * 3600)
        return token
    chen, kim = Account("m.chen", token_of("m.chen")), Account("r.kim", token_of("r.kim"))
    sdk.script = lambda session, heard: ("tools", [("c1", "search", {})]) if isinstance(heard, str) else ("text", "done")
    first = CopilotChat("small", runtime=runtime, account=chen).complete(ChatRequest(ASK, TOOLS))
    client, session = sdk.clients[0], sdk.sessions[0]
    # No sign-in of the machine is used or passed on, and the files are in a directory of the runtime's own.
    assert client.github == {"use_logged_in_user": False} and client.connection["env"] == {"PATH": "/bin"}
    assert client.connection["base_directory"] != str(runtime.home) and "ihub-copilot-" in client.connection["base_directory"]
    assert session.token == {"kind": "token", "accessToken": "token-of-m.chen", "expiresIn": 28800} and asked == ["m.chen"]
    assert "token-of-m.chen" not in repr(chen) + repr(Token("token-of-m.chen", 1))
    # Another person cannot continue what waits for the first, even with the same messages.
    other = CopilotChat("small", runtime=runtime, account=kim)
    request = ChatRequest((*ASK, first.message, *results(first)), TOOLS)
    other.complete(request)
    assert sdk.sessions[0].aborted and sdk.sessions[1].token["accessToken"] == "token-of-r.kim"
    # Without a token there is nobody to run the call as.
    with pytest.raises(AuthenticationError, match="Connect your GitHub Copilot"):
        CopilotChat("small", runtime=runtime, account=MACHINE).complete(ChatRequest(ASK))


def test_the_models_an_account_offers_carry_limits_and_prices_in_dollars(made):
    sdk, runtime = made(FakeSdk(models=[
        listed("auto", window=None, prices=None, state=None),
        listed("small", "Small", prices=(10.0, 50.0, 1.0)),
        listed("big", "Big", vendor="Anthropic", window=200_000, output=64_000, prices=(200.0, 1000.0, 20.0), state="disabled",
               category="powerful"),
        listed("unpriced", prices=None, state=None)]))
    models = runtime.run(runtime.models())
    assert [m.id for m in models] == ["small", "big", "unpriced"] and [m.enabled for m in models] == [True, False, True]
    small, big, unpriced = models
    # 10 credits for a million tokens is ten cents: a credit is a cent.
    assert (small.prices.input, small.prices.output, small.prices.cached_input) == (Decimal("0.1"), Decimal("0.5"), Decimal("0.01"))
    assert small.profile() == ModelProfile(family="openai", context_window=1_000_000, max_output_tokens=128_000, prices=small.prices)
    assert big.profile().family == "anthropic" and big.category == "powerful" and unpriced.prices is None
    # A chat model reads its own profile from the list, once, unless the caller gave one.
    chat = CopilotChat("big", runtime=runtime)
    assert chat.profile == big.profile() and chat.profile is chat.profile and sdk.listings == [None]
    given = ModelProfile(context_window=5000)
    assert CopilotChat("big", runtime=runtime, profile=given).profile is given
    assert CopilotChat("unknown", runtime=runtime).profile == ModelProfile()


def test_a_persons_models_are_listed_with_their_token_and_kept_for_a_while(made):
    sdk, runtime = made(home=False, catalog_ttl=60)
    chen = Account("m.chen", lambda: Token("token-of-m.chen", 28800))
    assert [m.id for m in runtime.run(runtime.models(chen))] == ["small"]
    runtime.run(runtime.models(chen))
    runtime.run(runtime.models(Account("r.kim", lambda: Token("token-of-r.kim", 28800))))
    assert sdk.listings == ["token-of-m.chen", "token-of-r.kim"]
    runtime.catalog_ttl = 0
    runtime.run(runtime.models(chen))
    assert sdk.listings[-1] == "token-of-m.chen" and len(sdk.listings) == 3


def test_a_machine_that_is_not_signed_in_says_so(made):
    sdk, runtime = made(FakeSdk(login=None))
    assert runtime.run(runtime.status()) == {"signed_in": False, "login": None, "host": "https://github.com"}
    with pytest.raises(AuthenticationError, match="refused the sign-in"):
        runtime.run(runtime.models())
    assert CopilotChat("small", runtime=runtime).profile == ModelProfile()  # asked again once someone signs in
    sdk.login = "octo"
    assert CopilotChat("small", runtime=runtime).profile.context_window == 1_000_000


def test_sessions_nobody_came_back_for_are_closed(made):
    sdk, runtime = made(FakeSdk(script=lambda session, heard: ("tools", [("c1", "search", {})])), idle_s=1000, max_parked=2)
    chat = CopilotChat("small", runtime=runtime)
    for _ in range(3):
        chat.complete(ChatRequest(ASK, TOOLS))
    assert len(runtime.parked) == 3  # the sweep runs before a call, so the third is found by the next one
    chat.complete(ChatRequest(ASK, TOOLS))
    assert len(runtime.parked) == 3 and sdk.sessions[0].aborted and sdk.clients[0].deleted == ["session-1"]
    runtime.idle_s = 0
    sdk.script = lambda session, heard: ("text", "done")
    chat.complete(ChatRequest(ASK))
    assert not runtime.parked and sorted(sdk.clients[0].deleted) == [f"session-{n}" for n in range(1, 6)]


def test_calls_at_once_are_limited_for_each_account_and_for_the_process(made):
    running, most = {"chen": 0, "kim": 0, "all": 0}, {"chen": 0, "kim": 0, "all": 0}

    async def script(session, heard):
        who = session.token["accessToken"]
        for key in (who, "all"):
            running[key] += 1
            most[key] = max(most[key], running[key])
        await asyncio.sleep(0.05)
        for key in (who, "all"):
            running[key] -= 1
        return "text", "ok"
    sdk, runtime = made(FakeSdk(script=script), home=False, max_calls=3, max_per_account=2)
    chats = [CopilotChat("small", runtime=runtime, account=Account(name, lambda name=name: Token(name, 28800)))
             for name in ("chen", "kim")]
    threads = [threading.Thread(target=chats[n % 2].complete, args=(ChatRequest(ASK),)) for n in range(10)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(20)
    assert most == {"chen": 2, "kim": 2, "all": 3} and len(sdk.sessions) == 10 and not runtime._each


def test_an_async_caller_waits_without_blocking_its_own_loop(made):
    sdk, runtime = made()
    chat = CopilotChat("small", runtime=runtime)

    async def both():
        return await asyncio.gather(chat.acomplete(ChatRequest(ASK)), chat.acomplete(ChatRequest(ASK)))
    assert [reply.message.text for reply in asyncio.run(both())] == ["ok", "ok"]


def test_a_call_is_reported_and_counted_as_text(made):
    class Recorded:
        capture_content, calls = False, []

        def start_call(self, operation, model_id, *, input=None):
            class Span:
                def finish(span, *, usage=None, output=None, error=None):
                    self.calls.append((operation, model_id, usage, error))
            return Span()
    sdk, runtime = made(FakeSdk(script=lambda session, heard: ("tools", [("c1", "search", {})])))
    telemetry = Recorded()
    chat = CopilotChat("small", runtime=runtime, model_id="copilot:small", telemetry=telemetry, retry=RetryPolicy(deadline=30))
    reply = chat.complete(ChatRequest(ASK, TOOLS))
    assert telemetry.calls == [("chat", "copilot:small", Usage(10, 2), None)]
    # The reply carries the key of its session, yet all of it is text the estimate can count.
    request = ChatRequest((*ASK, reply.message, *results(reply)), TOOLS)
    count = chat.estimate_tokens(request)
    assert count.opaque_messages == 0 and count.method == "heuristic" and count.tokens > chat.estimate_tokens(ChatRequest(ASK, TOOLS)).tokens
    assert chat.capabilities.tools and chat.capabilities.json_output


def test_the_entry_point_selects_the_machines_sign_in(monkeypatch, tmp_path):
    import ihub_copilot
    sdk = FakeSdk()
    made = []

    def machine(env):
        runtime = Runtime(tmp_path, sdk=sdk, env={})
        made.append(runtime)
        return runtime
    monkeypatch.setattr(ihub_copilot, "machine_runtime", machine)
    direct = load_plugin("ihub.chat_models", "copilot")("small", {"COPILOT_REASONING_EFFORT": "high"})
    assert isinstance(direct, Direct)
    from ihub_providers import create_chat_model
    chat = create_chat_model("copilot:small", env={"COPILOT_REASONING_EFFORT": "high"})
    try:
        assert isinstance(chat, CopilotChat) and chat.model_id == "copilot:small" and chat.effort == "high"
        assert chat.complete(ChatRequest(ASK)).message.text == "ok"
    finally:
        for runtime in made:
            runtime.close()


def test_the_machines_runtime_is_one_for_a_home_and_made_again_once_closed(tmp_path):
    from ihub_copilot import machine_runtime
    env = {"COPILOT_HOME": str(tmp_path), "COPILOT_MAX_CALLS": "3", "COPILOT_MAX_CALLS_PER_PERSON": "2"}
    runtime = machine_runtime(env)
    assert machine_runtime(env) is runtime and (runtime.max_calls, runtime.max_per_account) == (3, 2)
    assert runtime.home == tmp_path
    runtime.close()
    assert machine_runtime(env) is not runtime
    with pytest.raises(ValueError, match="COPILOT_MAX_CALLS"):
        machine_runtime({"COPILOT_HOME": str(tmp_path / "other"), "COPILOT_MAX_CALLS": "many"})


def test_a_machine_that_keeps_no_runtime_and_may_download_none_says_so_without_starting_anything(tmp_path, monkeypatch):
    from copilot import _cli_download, _cli_version

    from ihub_copilot import runtime_missing
    from ihub_copilot.runtime import NO_RUNTIME

    def asked(*args, **options):
        raise AssertionError("asked the network for the Copilot runtime")

    monkeypatch.setattr(_cli_download, "_fetch_url_bytes", asked)
    monkeypatch.setattr(_cli_download, "urlopen", asked)
    for name in ("COPILOT_CLI_PATH", "COPILOT_SKIP_CLI_DOWNLOAD", "COPILOT_CLI_DOWNLOAD_BASE_URL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("COPILOT_CLI_EXTRACT_DIR", str(tmp_path / "kept"))
    # Left to itself the SDK downloads its runtime at a first call, so none is missing yet.
    assert runtime_missing() is None
    # Told not to download, as a container is, with nothing kept: nobody can use their Copilot here, and the
    # reason names the setting. Looking asks nobody.
    for told in ("1", "true", "YES"):
        monkeypatch.setenv("COPILOT_SKIP_CLI_DOWNLOAD", told)
        assert runtime_missing() == NO_RUNTIME and "COPILOT_SKIP_CLI_DOWNLOAD" in NO_RUNTIME
    # The files the locked SDK starts its runtime from, where it keeps them: an image that was built with it.
    kept = tmp_path / "kept" / "prebuilds" / _cli_version.get_runtime_platform()
    kept.mkdir(parents=True)
    for name in ("copilot-runtime", "runtime.node", ".hostless-runtime-assets-v2"):
        (kept / name).write_bytes(b"x")
    # The SDK starts a program to tell which runtime a machine takes, so what was found is kept for a minute
    # and a request does not look again. `now` does.
    assert runtime_missing() == NO_RUNTIME and runtime_missing(now=True) is None
    (kept / "runtime.node").unlink()
    assert runtime_missing() is None
    assert runtime_missing(now=True) == NO_RUNTIME  # half a runtime starts nothing
    # A program somebody names is theirs to get right, and is not looked for.
    monkeypatch.setenv("COPILOT_CLI_PATH", "/opt/own/copilot")
    assert runtime_missing() is None
    monkeypatch.delenv("COPILOT_CLI_PATH")
    # An SDK that keeps its runtime another way is not second-guessed: a first call finds out.
    monkeypatch.setitem(__import__("sys").modules, "copilot._cli_download", None)
    assert runtime_missing(now=True) is None
