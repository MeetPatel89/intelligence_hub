"""A plug-in may make its own client instead of an HTTP binding (`Direct`)."""
import hashlib

from ihub_core import ChatCapabilities, ChatResponse, Embeddings, Message, ModelProfile, RetryPolicy, Usage
from ihub_providers import Context, Direct, HttpTransport, call_span, create_chat_model, create_embedder
from ihub_providers import runner


class Recorded:
    capture_content = False

    def __init__(self):
        self.calls = []

    def start_call(self, operation, model_id, *, input=None):
        calls = self.calls

        class Span:
            def finish(self, *, usage=None, output=None, error=None):
                calls.append((operation, model_id, usage, error))
        return Span()


class Own:
    capabilities = ChatCapabilities(tools=True)
    max_batch_size = 4
    namespace = "inside"

    def __init__(self, context: Context, model: str):
        self.context, self.model_id, self.model = context, context.model_id, model
        self.profile = context.profile or ModelProfile(context_window=1000)

    def complete(self, request):
        with call_span(self.context.telemetry, self.model_id, "chat", request) as finish:
            reply = ChatResponse(Message.from_text("assistant", self.model), Usage(3, 1))
            finish(reply)
            return reply

    def embed(self, texts, *, purpose="document"):
        return Embeddings(tuple((1.0, 0.0) for _ in texts), Usage(len(texts)))


def plugins(monkeypatch, seen):
    def load(group, provider):
        def factory(model, env):
            seen.append((group, provider, model, env))
            return Direct(lambda context: Own(context, model))
        return factory
    monkeypatch.setattr(runner, "load_plugin", load)


def test_a_plugin_makes_its_own_chat_model_and_embedder(monkeypatch):
    seen, telemetry = [], Recorded()
    plugins(monkeypatch, seen)
    profile, retry = ModelProfile(context_window=2000), RetryPolicy(deadline=5)
    chat = create_chat_model("own:small", env={"KEY": "v"}, telemetry=telemetry, profile=profile, retry=retry)
    assert isinstance(chat, Own) and chat.model_id == "own:small" and chat.profile is profile
    assert chat.context.retry is retry and seen == [("ihub.chat_models", "own", "small", {"KEY": "v"})]
    assert chat.complete(None).message.text == "small"
    assert telemetry.calls == [("chat", "own:small", Usage(3, 1), None)]

    embedder = create_embedder("own:vectors")
    assert embedder.namespace == "inside" and embedder.embed(["a", "b"]).usage == Usage(2)
    assert embedder.profile == ModelProfile(context_window=1000)  # the client's own when the caller gave none


def test_a_failed_call_is_reported_with_its_error():
    telemetry = Recorded()
    try:
        with call_span(telemetry, "own:small", "chat", None):
            raise RuntimeError("down")
    except RuntimeError:
        pass
    assert telemetry.calls == [("chat", "own:small", None, "RuntimeError")]


def test_an_http_embedder_keeps_its_vectors_by_endpoint():
    env = {"OPENAI_API_KEY": "k", "OPENAI_BASE_URL": "https://gateway.example/v1/"}
    embedder = create_embedder("openai:small", env=env, transport=HttpTransport())
    assert embedder.namespace == hashlib.sha256(b"https://gateway.example/v1").hexdigest()
    other = create_embedder("openai:small", env={**env, "OPENAI_BASE_URL": "https://other.example/v1"}, transport=HttpTransport())
    assert other.namespace != embedder.namespace
