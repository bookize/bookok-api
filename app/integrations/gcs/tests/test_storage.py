"""Cloud Storage 클라이언트. 메타데이터 서버와 JSON API를 MockTransport로 바꿔 끼운다."""

import asyncio

import httpx
import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.gcs import storage


@pytest.fixture(autouse=True)
def reset(monkeypatch):
    monkeypatch.setattr(storage, "_token", None)


def use(monkeypatch, respond) -> list[httpx.Request]:
    seen: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        if str(request.url) == storage.METADATA_TOKEN_URL:
            return httpx.Response(200, json={"access_token": "sa-token", "expires_in": 3599})
        return respond(request)

    monkeypatch.setattr(storage, "_transport", httpx.MockTransport(handler))
    return seen


def test_upload_creates_object_once(monkeypatch):
    seen = use(monkeypatch, lambda r: httpx.Response(200, json={"name": "posts/a.jpg"}))
    asyncio.run(storage.upload("b", "posts/a.jpg", b"img", "image/jpeg"))
    asyncio.run(storage.upload("b", "posts/c.jpg", b"img", "image/jpeg"))
    token, up, _ = seen
    assert token.headers["Metadata-Flavor"] == "Google"
    assert up.url.path == "/upload/storage/v1/b/b/o"
    assert dict(up.url.params) == {
        "uploadType": "media",
        "name": "posts/a.jpg",
        "ifGenerationMatch": "0",
    }
    assert up.headers["Authorization"] == "Bearer sa-token"
    assert up.headers["Content-Type"] == "image/jpeg"
    assert up.content == b"img"


def test_download(monkeypatch):
    seen = use(
        monkeypatch,
        lambda r: httpx.Response(200, content=b"img", headers={"Content-Type": "image/png"}),
    )
    assert asyncio.run(storage.download("b", "posts/a.png")) == (b"img", "image/png")
    assert seen[1].url.raw_path == b"/storage/v1/b/b/o/posts%2Fa.png?alt=media"


def test_download_missing_is_none(monkeypatch):
    use(monkeypatch, lambda r: httpx.Response(404))
    assert asyncio.run(storage.download("b", "posts/x.png")) is None


@pytest.mark.parametrize("status", [403, 412, 500])
def test_failures_are_upstream(monkeypatch, status):
    use(monkeypatch, lambda r: httpx.Response(status))
    with pytest.raises(UpstreamUnavailable) as err:
        asyncio.run(storage.upload("b", "n", b"x", "image/png"))
    assert err.value.source == "gcs"
    if status != 412:
        with pytest.raises(UpstreamUnavailable):
            asyncio.run(storage.download("b", "n"))


def test_no_metadata_server_is_upstream(monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("no metadata server")

    monkeypatch.setattr(storage, "_transport", httpx.MockTransport(handler))
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(storage.download("b", "n"))
