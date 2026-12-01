"""call(): 파라미터 부착, 재시도 범위, 실패 시 예외."""

import asyncio

import httpx
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client

OK_BODY = {"response": {"resultNum": 0, "docs": []}}


@pytest.fixture
def transport(monkeypatch):
    """handler(request, attempt) → Response | Exception 을 받아 MockTransport를 끼운다."""
    monkeypatch.setattr(settings, "data4library_key", "test-key")
    calls: list[httpx.Request] = []

    def install(handler):
        def wrapped(request: httpx.Request) -> httpx.Response:
            calls.append(request)
            result = handler(request, len(calls))
            if isinstance(result, Exception):
                raise result
            return result

        monkeypatch.setattr(client, "_transport", httpx.MockTransport(wrapped))
        return calls

    return install


def run(endpoint="loanItemSrch", params=None):
    return asyncio.run(client.call(endpoint, params or {"age": "30"}))


def test_adds_auth_key_and_json_format(transport):
    calls = transport(lambda req, n: httpx.Response(200, json=OK_BODY))
    assert run() == OK_BODY
    assert len(calls) == 1
    q = calls[0].url.params
    assert calls[0].url.path == "/api/loanItemSrch"
    assert q["authKey"] == "test-key"
    assert q["format"] == "json"
    assert q["age"] == "30"


@pytest.mark.parametrize(
    "exc",
    [httpx.ReadTimeout("t"), httpx.ConnectTimeout("t"), httpx.ConnectError("c")],
)
def test_retries_once_on_timeout_or_connection_error(transport, exc):
    calls = transport(lambda req, n: exc if n == 1 else httpx.Response(200, json=OK_BODY))
    assert run() == OK_BODY
    assert len(calls) == 2


def test_raises_after_second_timeout(transport):
    calls = transport(lambda req, n: httpx.ReadTimeout("t"))
    with pytest.raises(UpstreamUnavailable) as e:
        run()
    assert e.value.source == "data4library"
    assert len(calls) == 2


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"response": {"error": "인증키가 유효하지 않습니다"}}),
        httpx.Response(200, text="<response><error>x</error></response>"),
        httpx.Response(200, json=["not", "a", "dict"]),
        httpx.Response(500, json=OK_BODY),
    ],
    ids=["error-body", "xml", "unexpected-shape", "http-500"],
)
def test_bad_response_raises_without_retry(transport, response):
    calls = transport(lambda req, n: response)
    with pytest.raises(UpstreamUnavailable) as e:
        run()
    assert e.value.source == "data4library"
    assert len(calls) == 1


def test_error_message_does_not_leak_key(transport):
    transport(lambda req, n: httpx.ConnectError("c", request=req))
    with pytest.raises(UpstreamUnavailable) as e:
        run()
    assert "test-key" not in str(e.value)


def test_missing_key_raises(monkeypatch):
    monkeypatch.setattr(settings, "data4library_key", None)
    with pytest.raises(UpstreamUnavailable):
        run()
