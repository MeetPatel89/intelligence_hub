import json

from fastapi.testclient import TestClient
import httpx

from catalog_api.app import app
from catalog_api.settings import Settings
from catalog_api.wiring import open_services
from ihub_providers import HttpTransport
from ihub_semantic import ai, retrieval, store


def test_precedence_and_independent_legacy_endpoints():
    env = {"LLM_BASE_URL": "https://chat.invalid/v1", "LLM_API_KEY": "chat-key", "LLM_MODEL": "old",
           "EMBEDDING_MODEL": "vec", "EMBEDDING_BASE_URL": "https://embed.invalid/v1", "EMBEDDING_API_KEY": "emb-key"}
    settings = Settings.from_env(env)
    assert settings.chat_model == "openai:old" and settings.embedding_model == "openai:vec"
    assert settings.chat_env["OPENAI_BASE_URL"] == env["LLM_BASE_URL"]
    assert settings.embedding_env["OPENAI_BASE_URL"] == env["EMBEDDING_BASE_URL"]
    assert settings.embedding_env["OPENAI_API_KEY"] == env["EMBEDDING_API_KEY"]
    modern = Settings.from_env(env | {"IHUB_CHAT_MODEL": "anthropic:new", "IHUB_EMBEDDING_MODEL": "openai:new",
                                      "OPENAI_BASE_URL": "https://new.invalid/v1"})
    assert modern.chat_model == "anthropic:new" and modern.embedding_env["OPENAI_BASE_URL"] == "https://new.invalid/v1"
    assert Settings.from_env({"LLM_MODEL": "missing-endpoint"}).chat_model is None


def test_lifespan_propagates_capabilities_to_sync_routes(monkeypatch):
    monkeypatch.setenv("IHUB_CHAT_MODEL", "anthropic:fixture")
    with TestClient(app) as client:
        info = client.get("/api/status").json()["llm"]
        assert info == {"model": "anthropic:fixture", "configured": True, "embeddings_configured": False,
                        "tools": True, "json_output": True}
    assert ai.current().chat is None


def test_persistent_retrieval_across_restarts_and_endpoint_change(tmp_path):
    calls = []

    def handle(request):
        texts = json.loads(request.content)["input"]
        calls.append(texts)
        return httpx.Response(200, json={"data": [{"index": i, "embedding": [1, 0]} for i in range(len(texts))]})

    transport = HttpTransport(transport=httpx.MockTransport(handle))
    env = {"IHUB_EMBEDDING_MODEL": "openai:alias"}
    model = store.published_model()
    for host, requests in [("one", 2), ("one", 1), ("two", 2)]:
        settings = Settings.from_env(env | {"OPENAI_BASE_URL": f"https://{host}.invalid/v1"})
        calls.clear()
        with open_services(settings, directory=tmp_path, transport=transport):
            assert retrieval.search(model, "status", kinds=["vocabulary"])["mode"] == "hybrid"
        assert len(calls) == requests
    transport.close()
