"""app/integrations/llm/client.py 단위 테스트 (httpx2 MockTransport 기반)."""

import asyncio
import json

import httpx2
import openai
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client


@pytest.fixture(autouse=True)
def _ai_settings(monkeypatch):
    monkeypatch.setattr(settings, "ai_api_key", "sk-secret-test-key")
    monkeypatch.setattr(settings, "ai_base_url", None)
    monkeypatch.setattr(settings, "embedding_model", "text-embedding-3-small")
    monkeypatch.setattr(settings, "llm_model", "gpt-4o-mini")


def _make_http_client(handler) -> httpx2.AsyncClient:
    return openai.DefaultAsyncHttpxClient(transport=httpx2.MockTransport(handler))


def test_embed_orders_by_index_and_skips_empty_input():
    called = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal called
        called += 1
        assert request.url.path == "/v1/embeddings"
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "text-embedding-3-small"
        assert body["input"] == ["고민", "책1"]
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "model": "text-embedding-3-small",
                "data": [
                    {"object": "embedding", "index": 1, "embedding": [0.1, 0.9]},
                    {"object": "embedding", "index": 0, "embedding": [0.8, 0.2]},
                ],
                "usage": {"prompt_tokens": 5, "total_tokens": 5},
            },
        )

    assert asyncio.run(llm_client.embed([], http_client=_make_http_client(handler))) == []
    assert called == 0

    vectors = asyncio.run(llm_client.embed(["고민", "책1"], http_client=_make_http_client(handler)))
    assert called == 1
    assert vectors == [[0.8, 0.2], [0.1, 0.9]]


def test_embed_supports_openrouter_base_url(monkeypatch):
    monkeypatch.setattr(settings, "ai_base_url", "https://openrouter.ai/api/v1")
    monkeypatch.setattr(settings, "embedding_model", "openai/text-embedding-3-small")
    seen_url: list[str] = []

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_url.append(str(request.url))
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "openai/text-embedding-3-small"
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "model": "openai/text-embedding-3-small",
                "data": [{"object": "embedding", "index": 0, "embedding": [1.0, 0.0]}],
            },
        )

    vectors = asyncio.run(llm_client.embed(["테스트"], http_client=_make_http_client(handler)))
    assert seen_url == ["https://openrouter.ai/api/v1/embeddings"]
    assert vectors == [[1.0, 0.0]]


def test_embed_retries_once_then_succeeds():
    attempts = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx2.Response(500, json={"error": {"message": "server error"}})
        return httpx2.Response(
            200,
            json={
                "object": "list",
                "model": "text-embedding-3-small",
                "data": [{"object": "embedding", "index": 0, "embedding": [0.5, 0.5]}],
            },
        )

    vectors = asyncio.run(llm_client.embed(["고민"], http_client=_make_http_client(handler)))
    assert attempts == 2
    assert vectors == [[0.5, 0.5]]


def test_embed_raises_upstream_unavailable_after_retry_exhausted():
    attempts = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        return httpx2.Response(500, json={"error": {"message": "still down"}})

    with pytest.raises(UpstreamUnavailable) as exc_info:
        asyncio.run(llm_client.embed(["고민"], http_client=_make_http_client(handler)))

    assert exc_info.value.source == "embedding"
    assert attempts == 2


def test_embed_missing_api_key_raises_immediately(monkeypatch):
    monkeypatch.setattr(settings, "ai_api_key", "")
    with pytest.raises(UpstreamUnavailable) as exc_info:
        asyncio.run(llm_client.embed(["고민"]))
    assert exc_info.value.source == "embedding"


def test_chat_json_sends_schema_and_supports_openrouter(monkeypatch):
    monkeypatch.setattr(settings, "ai_base_url", "https://openrouter.ai/api/v1")
    monkeypatch.setattr(settings, "llm_model", "openai/gpt-4o-mini")
    seen_url: list[str] = []

    schema = {
        "type": "object",
        "properties": {"ok": {"type": "boolean"}},
        "required": ["ok"],
        "additionalProperties": False,
    }

    def handler(request: httpx2.Request) -> httpx2.Response:
        seen_url.append(str(request.url))
        body = json.loads(request.content.decode("utf-8"))
        assert body["model"] == "openai/gpt-4o-mini"
        assert body["response_format"]["type"] == "json_schema"
        assert body["response_format"]["json_schema"]["strict"] is True
        return httpx2.Response(
            200,
            json={
                "id": "chatcmpl-1",
                "object": "chat.completion",
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '{"ok": true}'},
                        "finish_reason": "stop",
                    }
                ],
            },
        )

    result = asyncio.run(
        llm_client.chat_json(
            "sys",
            "usr",
            json_schema=schema,
            schema_name="check",
            http_client=_make_http_client(handler),
        )
    )
    assert seen_url == ["https://openrouter.ai/api/v1/chat/completions"]
    assert result == {"ok": True}


def test_chat_json_retries_once_and_fails_on_second_error():
    attempts = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            return httpx2.Response(500, json={"error": {"message": "temporary"}})
        return httpx2.Response(
            200,
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '{"ok": true}'},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    assert asyncio.run(llm_client.chat_json("s", "u", http_client=_make_http_client(handler))) == {
        "ok": True
    }
    assert attempts == 2

    def always_fail(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(503, json={"error": {"message": "down"}})

    with pytest.raises(UpstreamUnavailable) as exc_info:
        asyncio.run(llm_client.chat_json("s", "u", http_client=_make_http_client(always_fail)))
    assert exc_info.value.source == "llm"


def test_chat_json_invalid_json_raises_upstream_unavailable():
    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": "not-json"},
                        "finish_reason": "stop",
                    }
                ]
            },
        )

    with pytest.raises(UpstreamUnavailable) as exc_info:
        asyncio.run(llm_client.chat_json("s", "u", http_client=_make_http_client(handler)))
    assert exc_info.value.source == "llm"


def test_failures_do_not_log_concern_or_api_key(caplog):
    secret_concern = "아주 은밀한 개인 고민 원문"

    def handler(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            400,
            json={
                "error": {"message": f"bad request for {secret_concern} with sk-secret-test-key"}
            },
        )

    with caplog.at_level("WARNING"):
        with pytest.raises(UpstreamUnavailable) as emb_exc:
            asyncio.run(llm_client.embed([secret_concern], http_client=_make_http_client(handler)))
        with pytest.raises(UpstreamUnavailable) as llm_exc:
            asyncio.run(
                llm_client.chat_json("sys", secret_concern, http_client=_make_http_client(handler))
            )

    assert secret_concern not in caplog.text
    assert "sk-secret-test-key" not in caplog.text
    assert secret_concern not in str(emb_exc.value)
    assert "sk-secret-test-key" not in str(emb_exc.value)
    assert secret_concern not in str(llm_exc.value)
    assert "sk-secret-test-key" not in str(llm_exc.value)


def test_caller_http_client_is_not_closed_across_calls():
    def handler(request: httpx2.Request) -> httpx2.Response:
        if request.url.path == "/v1/embeddings":
            return httpx2.Response(
                200,
                json={
                    "object": "list",
                    "data": [{"object": "embedding", "index": 0, "embedding": [1.0, 0.0]}],
                },
            )
        return httpx2.Response(
            200,
            json={
                "choices": [{"index": 0, "message": {"role": "assistant", "content": '{"ok": 1}'}}]
            },
        )

    shared_client = _make_http_client(handler)
    assert asyncio.run(llm_client.embed(["하나"], http_client=shared_client)) == [[1.0, 0.0]]
    assert asyncio.run(llm_client.chat_json("s", "u", http_client=shared_client)) == {"ok": 1}
    assert not shared_client.is_closed


def test_embed_rejects_duplicate_or_shifted_indices_and_null_data():
    def duplicate_index(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "data": [
                    {"index": 0, "embedding": [1.0, 0.0]},
                    {"index": 0, "embedding": [0.0, 1.0]},
                ]
            },
        )

    with pytest.raises(UpstreamUnavailable) as exc1:
        asyncio.run(llm_client.embed(["a", "b"], http_client=_make_http_client(duplicate_index)))
    assert exc1.value.source == "embedding"

    def null_data(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(200, json={"data": None})

    with pytest.raises(UpstreamUnavailable) as exc2:
        asyncio.run(llm_client.embed(["a"], http_client=_make_http_client(null_data)))
    assert exc2.value.source == "embedding"


def test_embed_retries_once_on_read_timeout():
    attempts = 0

    def handler(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise httpx2.ReadTimeout("timed out", request=request)
        return httpx2.Response(
            200,
            json={"data": [{"index": 0, "embedding": [0.3, 0.7]}]},
        )

    vectors = asyncio.run(llm_client.embed(["고민"], http_client=_make_http_client(handler)))
    assert attempts == 2
    assert vectors == [[0.3, 0.7]]


def test_chat_json_handles_fences_and_malformed_choices():
    def fenced(request: httpx2.Request) -> httpx2.Response:
        return httpx2.Response(
            200,
            json={
                "choices": [
                    {
                        "index": 0,
                        "message": {"role": "assistant", "content": '```json\n{"ok": true}\n```'},
                    }
                ]
            },
        )

    assert asyncio.run(llm_client.chat_json("s", "u", http_client=_make_http_client(fenced))) == {
        "ok": True
    }

    for bad_body in (
        {"choices": []},
        {"choices": [{"index": 0, "message": {"role": "assistant", "content": None}}]},
        {"choices": [{"index": 0, "message": {"role": "assistant", "content": "[1, 2]"}}]},
    ):
        with pytest.raises(UpstreamUnavailable) as exc:
            asyncio.run(
                llm_client.chat_json(
                    "s",
                    "u",
                    http_client=_make_http_client(
                        lambda req, b=bad_body: httpx2.Response(200, json=b)
                    ),
                )
            )
        assert exc.value.source == "llm"


def test_chat_json_respects_max_retries_zero():
    attempts = 0

    def always_500(request: httpx2.Request) -> httpx2.Response:
        nonlocal attempts
        attempts += 1
        return httpx2.Response(500, json={"error": {"message": "down"}})

    with pytest.raises(UpstreamUnavailable) as exc_info:
        asyncio.run(
            llm_client.chat_json(
                "s",
                "u",
                timeout_seconds=5.0,
                max_retries=0,
                http_client=_make_http_client(always_500),
            )
        )
    assert exc_info.value.source == "llm"
    assert attempts == 1


def test_loop_client_cache_drops_closed_loops_and_closes_on_shutdown(monkeypatch):
    monkeypatch.setattr(llm_client, "_loop_clients", {})

    async def get_one():
        return llm_client._get_client("llm")

    first = asyncio.run(get_one())
    assert len(llm_client._loop_clients) == 1

    async def get_and_close():
        client = llm_client._get_client("llm")
        # 앞 루프는 닫혔으므로 캐시에서 빠지고 현재 루프 항목만 남는다
        assert len(llm_client._loop_clients) == 1
        assert client is not first
        await llm_client.aclose_clients()
        assert llm_client._loop_clients == {}
        return client

    second = asyncio.run(get_and_close())
    assert second.is_closed()
