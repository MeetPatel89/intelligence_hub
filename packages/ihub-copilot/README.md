# ihub-copilot

GitHub Copilot models as an Intelligence Hub chat model, for someone who has a
Copilot subscription and no API key for a model provider. Installing this
wheel registers `copilot` in the chat entry-point group:

```dotenv
IHUB_CHAT_MODEL=copilot:gpt-6-luna
```

Copilot offers no embedding model. Select an embedder apart from it, for
example the one that runs inside the application
([ihub-fastembed](../ihub-fastembed/README.md)).

## What it is, and is not

GitHub does not offer Copilot's models as a model API. It offers the
[Copilot SDK](https://docs.github.com/en/copilot/how-tos/copilot-sdk), which
drives the Copilot CLI's agent runtime: a program that runs a whole turn of an
agent, with its own tools, instructions and files. This package makes one
model call out of it:

- The runtime is started in the SDK's empty mode, as a child process, at the
  first call. A session gets the request's system prompt in place of the
  runtime's own, no built-in tool, no MCP server and no configuration from the
  machine. Nothing the model could ask the runtime for is allowed, and the
  only tools it sees are the ones the request offers.
- The child process is given the part of the environment a program needs
  (`PATH`, `HOME`, proxy and certificate settings). The application's keys
  and connection strings are not passed to it.
- A session is deleted when the model has answered, when a call fails, and
  when nobody comes back for it. While a call runs, the runtime keeps the
  session's events, the prompt among them, in a file under the Copilot home.

Billing is GitHub's: each call spends AI credits of the account it runs on, at
the price GitHub lists for the model. The model list carries those prices and
each model's limits, so a Copilot model needs no entry in the
`IHUB_MODEL_PROFILES_FILE`. An entry there still wins.

## Sign in

Selected by name, a model runs on the Copilot sign-in of this machine. Install
the Copilot CLI and sign in once, in your own terminal:

```sh
npm install -g @github/copilot      # Node.js 22 or later
copilot login                       # or: copilot login --device-code
uv run python -m ihub_copilot       # who is signed in, and the models with their prices
uv run python -m ihub_copilot --ask "What is 2 + 2?"
```

The SDK downloads the runtime it was built for (about 250 MB) from GitHub
Releases at the first call and keeps it in `~/.cache/copilot-sdk`. The SDK's
own settings place or replace that download: `COPILOT_CLI_EXTRACT_DIR`,
`COPILOT_CLI_DOWNLOAD_BASE_URL`, `COPILOT_SKIP_CLI_DOWNLOAD` and
`COPILOT_CLI_PATH`.

A machine that is told not to download (`COPILOT_SKIP_CLI_DOWNLOAD=1`), keeps
no runtime where the SDK looks and names none with `COPILOT_CLI_PATH` can start
none. `runtime_missing()` returns that as a sentence, or `None`, without
starting the runtime or asking the network, so an application can say it
before it offers Copilot to anyone. It keeps what it found for a minute. A
call made anyway fails as `UnavailableError`.

| Setting | Meaning |
| --- | --- |
| `COPILOT_HOME` | The Copilot home that holds the sign-in. Default `~/.copilot` |
| `COPILOT_REASONING_EFFORT` | Reasoning effort asked of the model, when it offers the level. Default: the model's own |
| `COPILOT_MAX_CALLS` | Model calls at once in this process. Default 8 |
| `COPILOT_MAX_CALLS_PER_PERSON` | Model calls at once for one account. Default 4 |

## Tool calls

The runtime runs the tools of a turn itself. The application runs its own
between two model calls, so a session is made to wait. The tools of a request
are declared to the session with a handler that only waits. When the model
asks for tools, `complete` returns them, and the session stays parked at that
point. The next `complete` continues it when its messages are the same
conversation followed by the results of exactly those calls: keep the returned
assistant `Message` in the history, because its `provider_data` names the
session. The model then goes on with what it had reasoned.

Any other request starts a new session, and the earlier turns are sent as a
transcript: a follow-up question, a history the caller rewrote, a call that
arrives in another process. A parked session nobody comes back to is closed
after ten minutes, and at most 64 wait at once.

Declared tools are used rather than tool calls written in the prompt, because
through the runtime a model that wrote a call in text went on writing after it.
JSON output is asked for in the instructions and read out of a Markdown fence
when the model adds one. `max_output_tokens` is not enforced: the SDK has no
setting for it.

## Several people on one server

A server does not use a sign-in of its own. Make a `Runtime` without a home
and a `CopilotChat` for each person's `Account`, whose `token` returns that
person's GitHub token whenever a session needs one:

```python
from ihub_copilot import Account, CopilotChat, Runtime, Token

runtime = Runtime()                       # no sign-in of the machine, files in a private temporary directory
account = Account("m.chen", lambda: Token(stored_token_of("m.chen"), expires_in=8 * 3600))
chat = CopilotChat("gpt-6-luna", runtime=runtime, account=account)
models = runtime.run(runtime.models(account))
```

Such a runtime ignores the machine's sign-in and the token variables of the
environment, and refuses a call without a token. A call is billed to the
account its token belongs to. A parked session is continued only for the
account that started it. `Account.name` keeps people apart and is never a
credential. The runtime wants a token with more than an hour left.

`token` is called on a worker thread, never on the runtime's own loop, so it
may read a store and renew a token that is running out. `server_runtime()`
gives the one such runtime of a process, and `runtime.forget(account)` drops
the model list kept for an account that disconnected. The catalog app keeps
each person's token and renews it: see
[Connect GitHub Copilot on a shared server](../../apps/catalog/README.md#connect-github-copilot-on-a-shared-server).

## Verification

```sh
uv run pytest packages/ihub-copilot
```

The tests run against a stand-in for the SDK (`ihub_copilot.testing.FakeSdk`,
a scripted model behind the part of the SDK this package uses): no network,
no child process and no sign-in. An application's tests can use it too.
