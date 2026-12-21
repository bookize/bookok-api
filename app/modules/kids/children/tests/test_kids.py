"""키즈 API(/api/v1/kids/children, 구버전 /api/kids/children).

기본 꺼짐, 부모 조건, 수정 검증, App Check 모드.

Supabase 대신 메모리 SQLite에 기존 children 테이블 모양을 만든다. Supabase의 역할·RLS 설정은
tests/postgres/test_kids_supabase.py가 실제 Postgres로 확인한다. 데이터는 가짜 값만 쓴다.
"""

import asyncio
from contextlib import asynccontextmanager
from uuid import UUID, uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import exc as sa_exc
from sqlalchemy import insert
from sqlalchemy.ext.asyncio import async_sessionmaker
from sqlalchemy.pool import StaticPool

from app.core import app_check, auth, db
from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.main import app
from app.modules.kids import supabase
from app.modules.kids.children import repository
from tests.auth_tokens import ADULT_APP_ID, KIDS_APP_ID, app_check_token, supabase_token

pytestmark = pytest.mark.usefixtures("auth_settings", "memory_db")
client = TestClient(app)

PARENT = uuid4()
OTHER_PARENT = uuid4()


@pytest.fixture
def kids_db(monkeypatch):
    engine = db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def setup():
        async with engine.begin() as conn:
            await conn.run_sync(repository._supabase.create_all)
            await conn.execute(
                insert(repository.children),
                [
                    {"id": 1, "parent_id": PARENT, "name": "가", "nickname": "a"},
                    {"id": 2, "parent_id": PARENT, "name": "나", "nickname": "b"},
                    {"id": 3, "parent_id": OTHER_PARENT, "name": "다", "nickname": "c"},
                ],
            )

    asyncio.run(setup())
    monkeypatch.setattr(supabase, "get_kids_sessionmaker", lambda: maker)
    monkeypatch.setattr(settings, "kids_supabase_enabled", True)
    yield maker
    asyncio.run(engine.dispose())


def headers(user: UUID = PARENT, app_id: str | None = None) -> dict[str, str]:
    h = {"Authorization": f"Bearer {supabase_token(str(user))}"}
    if app_id:
        h["X-Firebase-AppCheck"] = app_check_token(app_id)
    return h


def test_disabled_by_default_returns_503_without_connecting(monkeypatch):
    def fail():
        raise AssertionError("Supabase에 연결하면 안 된다")

    monkeypatch.setattr(supabase, "get_kids_sessionmaker", fail)
    assert settings.kids_supabase_enabled is False
    resp = client.get("/api/v1/kids/children", headers=headers())
    assert resp.status_code == 503
    assert resp.json() == {"error": "upstream_unavailable"}


def test_requires_login(kids_db):
    assert client.get("/api/v1/kids/children").status_code == 401


def test_lists_only_my_children(kids_db):
    resp = client.get("/api/v1/kids/children", headers=headers())
    assert resp.status_code == 200
    body = resp.json()
    assert [c["id"] for c in body] == [1, 2]
    assert set(body[0]) == {
        "id",
        "name",
        "nickname",
        "birthdate",
        "gender",
        "preferredTopics",
        "ageGroup",
    }
    assert client.get("/api/v1/kids/children", headers=headers(uuid4())).json() == []


def test_update_my_child(kids_db):
    resp = client.patch(
        "/api/v1/kids/children/1", json={"nickname": "  새별명 "}, headers=headers()
    )
    assert resp.status_code == 200
    assert resp.json()["nickname"] == "새별명"
    assert resp.json()["name"] == "가"  # 보내지 않은 필드는 그대로


def test_cannot_update_other_parents_child(kids_db):
    resp = client.patch("/api/v1/kids/children/3", json={"nickname": "x"}, headers=headers())
    assert resp.status_code == 404
    assert resp.json() == {"error": "not_found"}
    other = client.get("/api/v1/kids/children", headers=headers(OTHER_PARENT)).json()
    assert other[0]["nickname"] == "c"
    assert (
        client.patch(
            "/api/v1/kids/children/999", json={"nickname": "x"}, headers=headers()
        ).status_code
        == 404
    )


@pytest.mark.parametrize("payload", [{}, {"nickname": "   "}, {"name": "가" * 31}])
def test_update_validation(kids_db, payload):
    resp = client.patch("/api/v1/kids/children/1", json=payload, headers=headers())
    assert resp.status_code == 400
    assert resp.json()["error"] == "invalid_input"


@pytest.mark.parametrize("child_id", [0, -1, 2**63])
def test_invalid_child_id_is_400(kids_db, monkeypatch, child_id):
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", True)
    patch_resp = client.patch(
        f"/api/v1/kids/children/{child_id}", json={"nickname": "x"}, headers=headers()
    )
    assert patch_resp.status_code == 400
    assert patch_resp.json() == {"error": "invalid_input", "field": "child_id"}

    delete_resp = client.delete(f"/api/v1/kids/children/{child_id}", headers=headers())
    assert delete_resp.status_code == 400
    assert delete_resp.json() == {"error": "invalid_input", "field": "child_id"}


def test_app_check_enforce_allows_only_kids_apps(kids_db, monkeypatch):
    monkeypatch.setattr(settings, "app_check_mode_kids", "enforce")
    missing = client.get("/api/v1/kids/children", headers=headers())
    assert missing.status_code == 401
    assert missing.json() == {"error": "app_check_required"}
    adult = client.get("/api/v1/kids/children", headers=headers(app_id=ADULT_APP_ID))
    assert adult.status_code == 403
    assert adult.json() == {"error": "app_not_allowed"}
    assert (
        client.get("/api/v1/kids/children", headers=headers(app_id=KIDS_APP_ID)).status_code == 200
    )


def test_app_check_log_mode_does_not_block(kids_db, monkeypatch):
    monkeypatch.setattr(settings, "app_check_mode_kids", "log")
    assert (
        client.get("/api/v1/kids/children", headers=headers(app_id=ADULT_APP_ID)).status_code == 200
    )
    assert client.get("/api/v1/kids/children", headers=headers()).status_code == 200


def test_app_check_log_mode_passes_without_keys(kids_db, monkeypatch):
    """log 모드는 App Check 키(JWKS)를 받지 못해도 요청을 막지 않는다. enforce는 503."""

    async def down():
        raise UpstreamUnavailable("firebase", "jwks")

    monkeypatch.setattr(app_check, "app_check_keys", auth.FirebaseKeys(fetch=down))
    monkeypatch.setattr(settings, "app_check_mode_kids", "log")
    assert (
        client.get("/api/v1/kids/children", headers=headers(app_id=KIDS_APP_ID)).status_code == 200
    )
    monkeypatch.setattr(settings, "app_check_mode_kids", "enforce")
    assert (
        client.get("/api/v1/kids/children", headers=headers(app_id=KIDS_APP_ID)).status_code == 503
    )


class _Canceled(Exception):
    sqlstate = "57014"


@pytest.mark.parametrize(
    "error",
    [
        sa_exc.TimeoutError("pool"),
        sa_exc.OperationalError("SELECT 1", None, Exception("down")),
        sa_exc.DBAPIError("SELECT 1", None, _Canceled("canceled")),
        ConnectionRefusedError(),
    ],
)
def test_store_failures_return_503(kids_db, monkeypatch, error):
    """풀 대기 초과·연결 실패·statement_timeout 취소는 500이 아니라 503이다."""

    @asynccontextmanager
    async def broken(_user_id):
        raise error
        yield

    monkeypatch.setattr(supabase, "_open", broken)
    resp = client.get("/api/v1/kids/children", headers=headers())
    assert resp.status_code == 503
    assert resp.json() == {"error": "upstream_unavailable"}


def test_legacy_routes_return_deprecation_and_enforce_kids_app(kids_db, monkeypatch):
    resp = client.get("/api/kids/children", headers=headers())
    assert resp.status_code == 200
    assert resp.headers["deprecation"] == "true"
    assert [c["id"] for c in resp.json()] == [1, 2]

    patch_resp = client.patch(
        "/api/kids/children/1", json={"nickname": "구버전별명"}, headers=headers()
    )
    assert patch_resp.status_code == 200
    assert patch_resp.headers["deprecation"] == "true"
    assert patch_resp.json()["nickname"] == "구버전별명"

    monkeypatch.setattr(settings, "app_check_mode_kids", "enforce")
    adult = client.get("/api/kids/children", headers=headers(app_id=ADULT_APP_ID))
    assert adult.status_code == 403
    assert adult.json() == {"error": "app_not_allowed"}

    kids_resp = client.get("/api/kids/children", headers=headers(app_id=KIDS_APP_ID))
    assert kids_resp.status_code == 200
    assert kids_resp.headers["deprecation"] == "true"
