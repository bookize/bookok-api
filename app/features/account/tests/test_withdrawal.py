"""탈퇴 요청과 복구(DELETE /api/me, POST /api/me/restore). Apple 해지는 가짜로 바꿔 끼운다."""

import asyncio
import time
from datetime import datetime, timedelta
from uuid import uuid4

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.core.users import User
from app.integrations.apple import client as apple
from app.main import app
from tests.auth_tokens import firebase_token, supabase_token

pytestmark = pytest.mark.usefixtures("auth_settings")

client = TestClient(app)


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


def deleted_at(maker, uid: str) -> datetime | None:
    async def read():
        async with maker() as session:
            return await session.scalar(select(User.deleted_at).where(User.firebase_uid == uid))

    return asyncio.run(read())


@pytest.fixture
def revoked(monkeypatch) -> list[tuple[str, str]]:
    """Apple 해지 호출을 기록만 한다."""
    calls: list[tuple[str, str]] = []

    async def fake(code: str, client_id: str) -> None:
        calls.append((code, client_id))

    monkeypatch.setattr(apple, "revoke_with_code", fake)
    monkeypatch.setattr(settings, "apple_client_ids", {"kids": "kr.example.kids"})
    return calls


def test_delete_then_blocked_then_restore(memory_db):
    headers = bearer(firebase_token("uidW1"))
    assert client.get("/api/me", headers=headers).status_code == 200

    resp = client.request("DELETE", "/api/me", headers=headers)
    assert resp.status_code == 200
    body = resp.json()
    requested = datetime.fromisoformat(body["deletedAt"])
    assert datetime.fromisoformat(body["purgeAfter"]) - requested == timedelta(days=7)
    assert deleted_at(memory_db, "uidW1") is not None

    for method, path in [("GET", "/api/me"), ("GET", "/api/me/consents"), ("DELETE", "/api/me")]:
        blocked = client.request(method, path, headers=headers)
        assert blocked.status_code == 403
        assert blocked.json() == {"error": "account_deleted"}

    restored = client.post("/api/me/restore", headers=headers)
    assert restored.status_code == 200
    assert deleted_at(memory_db, "uidW1") is None
    assert client.get("/api/me", headers=headers).status_code == 200


def test_restore_without_deletion_is_noop(memory_db):
    resp = client.post("/api/me/restore", headers=bearer(firebase_token("uidW2")))
    assert resp.status_code == 200
    assert deleted_at(memory_db, "uidW2") is None


def test_restore_requires_token(memory_db):
    assert client.post("/api/me/restore").status_code == 401


def test_supabase_token_cannot_delete(memory_db):
    sub = str(uuid4())
    resp = client.request("DELETE", "/api/me", headers=bearer(supabase_token(sub)))
    assert resp.status_code == 403
    assert resp.json() == {"error": "firebase_login_required"}
    assert client.get("/api/me", headers=bearer(supabase_token(sub))).status_code == 200


def test_requires_recent_login(memory_db):
    stale = int(time.time()) - 6 * 60
    resp = client.request(
        "DELETE", "/api/me", headers=bearer(firebase_token("uidW3", auth_time=stale))
    )
    assert resp.status_code == 401
    assert resp.json() == {"error": "reauth_required"}
    assert deleted_at(memory_db, "uidW3") is None


def test_non_apple_member_needs_no_code(memory_db, revoked):
    assert (
        client.request("DELETE", "/api/me", headers=bearer(firebase_token("uidW4"))).status_code
        == 200
    )
    assert revoked == []


def apple_token(uid: str, **overrides) -> str:
    return firebase_token(uid, provider="apple.com", **overrides)


def test_apple_member_revokes_before_deleting(memory_db, revoked):
    resp = client.request(
        "DELETE",
        "/api/me",
        json={"app": "kids", "appleAuthorizationCode": " code-1 "},
        headers=bearer(apple_token("uidA1")),
    )
    assert resp.status_code == 200
    assert revoked == [("code-1", "kr.example.kids")]
    assert deleted_at(memory_db, "uidA1") is not None


def test_apple_linked_member_signed_in_with_google_also_revokes(memory_db, revoked):
    token = firebase_token(
        "uidA2",
        firebase={
            "sign_in_provider": "google.com",
            "identities": {"google.com": ["g1"], "apple.com": ["a1"]},
        },
    )
    resp = client.request("DELETE", "/api/me", headers=bearer(token))
    assert resp.status_code == 400
    assert resp.json() == {"error": "invalid_input", "field": "appleAuthorizationCode"}

    resp = client.request(
        "DELETE",
        "/api/me",
        json={"app": "kids", "appleAuthorizationCode": "c"},
        headers=bearer(token),
    )
    assert resp.status_code == 200
    assert revoked == [("c", "kr.example.kids")]


@pytest.mark.parametrize(
    ("body", "field"),
    [
        (None, "appleAuthorizationCode"),
        ({"app": "kids"}, "appleAuthorizationCode"),
        ({"app": "kids", "appleAuthorizationCode": "   "}, "appleAuthorizationCode"),
        ({"appleAuthorizationCode": "c"}, "app"),
        ({"app": "other", "appleAuthorizationCode": "c"}, "app"),
    ],
)
def test_apple_member_input_errors(memory_db, revoked, body, field):
    resp = client.request("DELETE", "/api/me", json=body, headers=bearer(apple_token("uidA3")))
    assert resp.status_code == 400
    assert resp.json() == {"error": "invalid_input", "field": field}
    assert revoked == []
    assert deleted_at(memory_db, "uidA3") is None


def test_rejected_apple_code_is_400(memory_db, monkeypatch, revoked):
    async def reject(code: str, client_id: str) -> None:
        raise apple.AppleCodeRejected

    monkeypatch.setattr(apple, "revoke_with_code", reject)
    resp = client.request(
        "DELETE",
        "/api/me",
        json={"app": "kids", "appleAuthorizationCode": "expired"},
        headers=bearer(apple_token("uidA4")),
    )
    assert resp.status_code == 400
    assert resp.json() == {"error": "invalid_input", "field": "appleAuthorizationCode"}
    assert deleted_at(memory_db, "uidA4") is None


def test_apple_failure_does_not_delete(memory_db, monkeypatch, revoked):
    async def down(code: str, client_id: str) -> None:
        raise UpstreamUnavailable("apple", "revoke 500")

    monkeypatch.setattr(apple, "revoke_with_code", down)
    resp = client.request(
        "DELETE",
        "/api/me",
        json={"app": "kids", "appleAuthorizationCode": "c"},
        headers=bearer(apple_token("uidA5")),
    )
    assert resp.status_code == 503
    assert deleted_at(memory_db, "uidA5") is None


def test_apple_client_id_missing_for_app_is_503(memory_db, revoked):
    resp = client.request(
        "DELETE",
        "/api/me",
        json={"app": "adult", "appleAuthorizationCode": "c"},
        headers=bearer(apple_token("uidA6")),
    )
    assert resp.status_code == 503
    assert revoked == []
    assert deleted_at(memory_db, "uidA6") is None
