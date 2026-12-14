"""CORS: 브라우저가 직접 부르는 웹 앱이 API가 쓰는 모든 메서드를 호출할 수 있어야 한다.

DELETE가 빠져 있으면 웹 앱은 기록 삭제·탈퇴를, PUT이 빠져 있으면 연간 독서 목표 정하기를 호출할 수
없다(브라우저가 preflight에서 막는다).
"""

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.main import CORS_HEADERS, CORS_METHODS, add_cors, app

ORIGIN = "https://app.example.com"


def test_cors_allows_every_http_method_the_api_uses() -> None:
    # app.routes는 include_router로 붙인 라우터를 펴 주지 않는다. OpenAPI 스키마는 모두 담는다
    paths = app.openapi()["paths"]
    used = {method.upper() for operations in paths.values() for method in operations}
    assert {"GET", "POST", "PUT", "PATCH", "DELETE"} <= used  # 수집이 비어 있지 않다는 확인
    assert used <= set(CORS_METHODS), f"CORS가 허용하지 않는 메서드: {used - set(CORS_METHODS)}"


def small_app() -> TestClient:
    application = FastAPI()
    add_cors(application, [ORIGIN])

    @application.delete("/x")
    def delete_x() -> dict[str, bool]:
        return {"ok": True}

    return TestClient(application)


def preflight(client: TestClient, method: str, origin: str = ORIGIN):
    return client.options(
        "/x",
        headers={
            "Origin": origin,
            "Access-Control-Request-Method": method,
            "Access-Control-Request-Headers": "authorization,content-type",
        },
    )


def test_preflight_allows_delete_with_authorization_from_the_configured_origin() -> None:
    resp = preflight(small_app(), "DELETE")
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == ORIGIN
    assert "DELETE" in resp.headers["access-control-allow-methods"]
    allowed = resp.headers["access-control-allow-headers"].lower()
    assert "authorization" in allowed
    assert set(CORS_HEADERS) >= {"Authorization", "Content-Type"}


# 성인 앱의 출처(옛 Hono의 CORS 기본값): 웹, Capacitor iOS·Android WebView, 로컬 개발.
# WebView도 브라우저처럼 CORS를 적용하므로 운영 `CORS_ORIGINS`에 모두 있어야 앱이 호출할 수 있다.
ADULT_APP_ORIGINS = [
    "https://app.bookok.kr",
    "capacitor://localhost",
    "https://localhost",
    "http://localhost:3000",
]


@pytest.mark.parametrize("origin", ADULT_APP_ORIGINS)
def test_preflight_allows_each_adult_app_origin_when_configured(origin) -> None:
    application = FastAPI()
    add_cors(application, ADULT_APP_ORIGINS)

    @application.delete("/x")
    def delete_x() -> dict[str, bool]:
        return {"ok": True}

    resp = preflight(TestClient(application), "DELETE", origin=origin)
    assert resp.status_code == 200
    assert resp.headers["access-control-allow-origin"] == origin


def test_preflight_rejects_other_origins_and_unlisted_methods() -> None:
    client = small_app()
    assert preflight(client, "DELETE", origin="https://evil.example.com").status_code == 400
    assert preflight(client, "PUT").status_code == 200  # 연간 독서 목표 정하기가 쓴다
    assert preflight(client, "TRACE").status_code == 400  # API가 쓰지 않는 메서드는 막는다
