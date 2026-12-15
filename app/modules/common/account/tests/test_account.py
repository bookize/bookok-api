"""계정 공통 API(/api/v1/me): 인증, 회원 생성, 닉네임, 약관 동의.

메모리 SQLite와 테스트 키를 쓴다.
"""

import asyncio
from datetime import UTC, datetime
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import update

from app.core.users import User
from app.main import app
from tests.auth_tokens import firebase_token, supabase_token

pytestmark = pytest.mark.usefixtures("auth_settings")

client = TestClient(app)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


@pytest.mark.parametrize(
    "headers",
    [{}, {"Authorization": "Bearer not-a-jwt"}, {"Authorization": "Basic abc"}],
    ids=["missing", "garbage", "basic"],
)
def test_requires_valid_token(memory_db, headers):
    resp = client.get("/api/v1/me", headers=headers)
    assert resp.status_code == 401
    assert resp.json() == {"error": "unauthorized"}


def test_first_call_creates_member_and_returns_me(memory_db):
    resp = client.get("/api/v1/me", headers=bearer(firebase_token("uidA", provider="apple.com")))
    assert resp.status_code == 200
    body = resp.json()
    assert set(body) == {"id", "nickname", "authProvider", "createdAt"}
    assert body["nickname"] is None
    assert body["authProvider"] == "apple"
    again = client.get("/api/v1/me", headers=bearer(firebase_token("uidA")))
    assert again.json()["id"] == body["id"]


def test_supabase_token_member_id_is_sub(memory_db):
    sub = str(uuid4())
    resp = client.get("/api/v1/me", headers=bearer(supabase_token(sub)))
    assert resp.status_code == 200
    assert resp.json()["id"] == sub


def test_update_nickname_strips_and_validates(memory_db):
    headers = bearer(firebase_token("uidB"))
    resp = client.patch("/api/v1/me", json={"nickname": "  책벌레  "}, headers=headers)
    assert resp.status_code == 200
    assert resp.json()["nickname"] == "책벌레"
    assert client.get("/api/v1/me", headers=headers).json()["nickname"] == "책벌레"

    for bad in ["", "   ", "가" * 21]:
        resp = client.patch("/api/v1/me", json={"nickname": bad}, headers=headers)
        assert resp.status_code == 400
        assert resp.json() == {"error": "invalid_input", "field": "nickname"}


def test_consents_are_appended_per_user(memory_db):
    mine, other = bearer(firebase_token("uidC")), bearer(firebase_token("uidD"))
    first = client.post(
        "/api/v1/me/consents",
        json={"consentType": "terms", "version": "2026-12", "app": "adult"},
        headers=mine,
    )
    assert first.status_code == 201
    assert first.json()["consentType"] == "terms"
    assert first.json()["withdrawnAt"] is None
    client.post(
        "/api/v1/me/consents",
        json={"consentType": "kids_terms", "version": "v1", "app": "kids"},
        headers=mine,
    )

    listed = client.get("/api/v1/me/consents", headers=mine).json()
    assert [(c["consentType"], c["app"]) for c in listed] == [
        ("terms", "adult"),
        ("kids_terms", "kids"),
    ]
    assert client.get("/api/v1/me/consents", headers=other).json() == []


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({"consentType": "unknown", "version": "v1", "app": "adult"}, "consentType"),
        ({"consentType": "terms", "version": "v1", "app": "desktop"}, "app"),
        ({"consentType": "terms", "version": "", "app": "web"}, "version"),
    ],
)
def test_consent_validation(memory_db, payload, field):
    resp = client.post("/api/v1/me/consents", json=payload, headers=bearer(firebase_token("uidE")))
    assert resp.status_code == 400
    assert resp.json()["field"] == field


def test_member_in_deletion_grace_period_is_blocked(memory_db):
    headers = bearer(firebase_token("uidF"))
    assert client.get("/api/v1/me", headers=headers).status_code == 200

    async def mark_deleted():
        async with memory_db() as session, session.begin():
            await session.execute(
                update(User).where(User.firebase_uid == "uidF").values(deleted_at=datetime.now(UTC))
            )

    asyncio.run(mark_deleted())
    resp = client.get("/api/v1/me", headers=headers)
    assert resp.status_code == 403
    assert resp.json() == {"error": "account_deleted"}


def test_legacy_routes_return_deprecation_header(memory_db):
    headers = bearer(firebase_token("uidLegacy"))
    get_res = client.get("/api/me", headers=headers)
    assert get_res.status_code == 200
    assert get_res.headers["deprecation"] == "true"

    patch_res = client.patch("/api/me", json={"nickname": "구버전"}, headers=headers)
    assert patch_res.status_code == 200
    assert patch_res.headers["deprecation"] == "true"

    post_res = client.post(
        "/api/me/consents",
        json={"consentType": "terms", "version": "v1", "app": "adult"},
        headers=headers,
    )
    assert post_res.status_code == 201
    assert post_res.headers["deprecation"] == "true"

    list_res = client.get("/api/me/consents", headers=headers)
    assert list_res.status_code == 200
    assert list_res.headers["deprecation"] == "true"
