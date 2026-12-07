"""call(): 파라미터 부착, 재시도 범위, 실패 시 예외."""

import asyncio
import json
from pathlib import Path

import httpx
import pytest

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client

FIXTURES = Path(client.__file__).parent / "fixtures"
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


def test_error_message_does_not_leak_key(transport, caplog):
    # httpx 예외 메시지에 URL(authKey 포함)이 들어가도 체인·로그에 남지 않아야 한다
    transport(lambda req, n: httpx.ConnectError(f"failed {req.url}", request=req))
    with caplog.at_level("WARNING"), pytest.raises(UpstreamUnavailable) as e:
        run()
    assert "test-key" not in str(e.value)
    assert e.value.__cause__ is None
    assert e.value.__context__ is None
    assert "test-key" not in caplog.text
    assert "ConnectError after retry" in caplog.text


def test_error_body_reports_err_code(transport, caplog):
    body = json.loads((FIXTURES / "error_region.json").read_text())
    transport(lambda req, n: httpx.Response(200, json=body))
    with caplog.at_level("WARNING"), pytest.raises(UpstreamUnavailable) as e:
        run("libSrchByBook")
    assert "errCode=regionCodeErr" in str(e.value)
    assert "libSrchByBook" in caplog.text
    assert "regionCodeErr" in caplog.text


def test_err_code_without_error_message_is_error(transport):
    transport(lambda req, n: httpx.Response(200, json={"response": {"errCode": "authErr"}}))
    with pytest.raises(UpstreamUnavailable, match="errCode=authErr"):
        run()


def test_missing_key_raises(monkeypatch):
    monkeypatch.setattr(settings, "data4library_key", None)
    with pytest.raises(UpstreamUnavailable):
        run()


@pytest.mark.parametrize("name", ["error_auth.json", "error_region.json", "error_isbn.json"])
def test_real_error_bodies_raise_without_retry(transport, name):
    """실제 오류 응답: HTTP 200 + {"response": {"errCode", "error"}}."""
    body = json.loads((FIXTURES / name).read_text())
    calls = transport(lambda req, n: httpx.Response(200, json=body))
    with pytest.raises(UpstreamUnavailable):
        run()
    assert len(calls) == 1


@pytest.mark.parametrize(
    "name", ["loanItemSrch_age30_kdc1.json", "libSrchByBook.json", "bookExist.json"]
)
def test_real_ok_bodies_pass(transport, name):
    body = json.loads((FIXTURES / name).read_text())
    transport(lambda req, n: httpx.Response(200, json=body))
    assert run() == body
