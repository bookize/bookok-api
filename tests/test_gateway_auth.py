"""require_gateway_secret: 맞는 시크릿만 통과하고, 설정이 없으면 전부 거절한다."""

import logging

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient

from app.core.auth import GATEWAY_HEADER, require_gateway_secret
from app.core.config import settings
from app.core.errors import register_error_handlers


def make_client() -> TestClient:
    """의존성만 걸린 작은 앱. 실제 라우터에 거는 것은 test_gateway_auth_routes가 본다."""
    mini = FastAPI()
    register_error_handlers(mini)

    @mini.get("/ping", dependencies=[Depends(require_gateway_secret)])
    async def ping() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(mini)


def without_header() -> TestClient:
    client = make_client()
    del client.headers[GATEWAY_HEADER]
    return client


def test_correct_secret_passes(gateway_secret):
    res = make_client().get("/ping")

    assert res.status_code == 200
    assert res.json() == {"ok": True}


def test_missing_header_is_rejected():
    res = without_header().get("/ping")

    assert res.status_code == 401
    assert res.json() == {"error": "unauthorized"}


@pytest.mark.parametrize("given", ["wrong", "test-gateway-secre", "test-gateway-secret ", ""])
def test_wrong_header_is_rejected(given):
    res = TestClient(make_client().app, headers={GATEWAY_HEADER: given}).get("/ping")

    assert res.status_code == 401
    assert res.json() == {"error": "unauthorized"}


def test_header_name_is_case_insensitive(gateway_secret):
    client = without_header()

    res = client.get("/ping", headers={GATEWAY_HEADER.lower(): gateway_secret})

    assert res.status_code == 200


@pytest.mark.parametrize("configured", [None, "", "   "])
def test_unconfigured_secret_rejects_everything(monkeypatch, configured):
    """설정이 없으면 헤더가 비었든 무엇이든 통과시키지 않는다(빈 값끼리 일치해 열리면 안 된다)."""
    monkeypatch.setattr(settings, "gateway_shared_secret", configured)

    for given in ("anything", "", "   "):
        res = TestClient(make_client().app, headers={GATEWAY_HEADER: given}).get("/ping")
        assert res.status_code == 401
    assert without_header().get("/ping").status_code == 401


def test_secret_is_not_leaked_in_response_or_logs(caplog, gateway_secret):
    attempt = "guess-that-must-not-be-logged"
    client = TestClient(make_client().app, headers={GATEWAY_HEADER: attempt})

    with caplog.at_level(logging.DEBUG):
        rejected = client.get("/ping")

    assert rejected.status_code == 401
    for secret in (attempt, gateway_secret):
        assert secret not in rejected.text
        assert secret not in caplog.text
