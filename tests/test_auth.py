"""로그인 토큰 검증(app/core/auth.py). 테스트 키로 서명한 토큰만 쓴다."""

import asyncio
import time
from uuid import uuid4

import jwt
import pytest

from app.core import auth
from app.core.config import settings
from app.core.errors import Unauthorized, UpstreamUnavailable
from tests.auth_tokens import (
    JWKS,
    PROJECT_ID,
    SUPABASE_SECRET,
    firebase_token,
    supabase_token,
)

pytestmark = pytest.mark.usefixtures("auth_settings")


def verify(token: str):
    return asyncio.run(auth.verify_token(token))


def test_firebase_token_maps_uid_provider_and_auth_time():
    identity = verify(firebase_token("abcDEF123", provider="apple.com"))
    assert identity.kind == "firebase"
    assert identity.subject == "abcDEF123"
    assert identity.provider == "apple"
    assert identity.auth_time is not None


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("google.com", "google"),
        ("password", "email"),
        ("oidc.kakao", "kakao"),
        ("custom", "custom"),
    ],
)
def test_firebase_provider_names(raw, expected):
    assert verify(firebase_token("u1", provider=raw)).provider == expected


@pytest.mark.parametrize(
    ("identities", "expected"),
    [
        ({"oidc.kakao": ["44"]}, "kakao"),
        ({"google.com": ["1"], "oidc.kakao": ["44"]}, "kakao"),
        ({"google.com": ["1"]}, "custom"),
        ({}, "custom"),
        (None, "custom"),
    ],
)
def test_custom_token_login_with_kakao_link_is_kakao(identities, expected):
    """웹 카카오 로그인(#119)은 커스텀 토큰이라 sign_in_provider가 custom으로 온다."""
    firebase = {"sign_in_provider": "custom", "identities": identities}
    assert verify(firebase_token("u1", firebase=firebase)).provider == expected


def test_kakao_link_does_not_change_other_sign_in_providers():
    firebase = {"sign_in_provider": "google.com", "identities": {"oidc.kakao": ["44"]}}
    assert verify(firebase_token("u1", firebase=firebase)).provider == "google"


@pytest.mark.parametrize(
    "overrides",
    [
        {"aud": "other-project"},
        {"exp": int(time.time()) - 3600},
        {"auth_time": int(time.time()) + 3600},
        {"sub": ""},
    ],
    ids=["wrong-aud", "expired", "future-auth-time", "empty-sub"],
)
def test_firebase_token_rejected(overrides):
    with pytest.raises(Unauthorized):
        verify(firebase_token("u1", **overrides))


def test_firebase_unknown_kid_rejected():
    with pytest.raises(Unauthorized):
        verify(firebase_token("u1", kid="unknown-kid"))


def test_firebase_issuer_with_hs256_signature_rejected():
    """Firebase iss인데 HS256으로 서명한 토큰(알고리즘 바꿔치기)은 받지 않는다."""
    now = int(time.time())
    forged = jwt.encode(
        {
            "iss": f"https://securetoken.google.com/{PROJECT_ID}",
            "aud": PROJECT_ID,
            "sub": "u1",
            "iat": now,
            "exp": now + 60,
            "auth_time": now,
        },
        SUPABASE_SECRET,
        algorithm="HS256",
        headers={"kid": "test-kid"},
    )
    with pytest.raises(Unauthorized):
        verify(forged)


def test_supabase_token_maps_sub_and_provider():
    sub = str(uuid4())
    identity = verify(supabase_token(sub))
    assert identity.kind == "supabase"
    assert identity.subject == sub
    assert identity.provider == "kakao"
    assert identity.auth_time is None


@pytest.mark.parametrize(
    ("sub", "kwargs"),
    [
        (str(uuid4()), {"secret": "wrong-secret-wrong-secret-wrong-secret"}),
        (str(uuid4()), {"role": "anon"}),
        (str(uuid4()), {"aud": "other"}),
        (str(uuid4()), {"exp": int(time.time()) - 3600}),
        ("not-a-uuid", {}),
        (str(uuid4()).upper(), {}),
    ],
    ids=["wrong-secret", "anon-role", "wrong-aud", "expired", "non-uuid-sub", "uppercase-uuid"],
)
def test_supabase_token_rejected(sub, kwargs):
    with pytest.raises(Unauthorized):
        verify(supabase_token(sub, **kwargs))


def test_unknown_issuer_and_garbage_rejected():
    with pytest.raises(Unauthorized):
        verify(firebase_token("u1", iss="https://securetoken.google.com/other"))
    with pytest.raises(Unauthorized):
        verify("not-a-jwt")


def test_unconfigured_verifiers_reject_everything(monkeypatch):
    monkeypatch.setattr(settings, "firebase_project_id", None)
    monkeypatch.setattr(settings, "supabase_jwt_secret", None)
    with pytest.raises(Unauthorized):
        verify(firebase_token("u1"))
    with pytest.raises(Unauthorized):
        verify(supabase_token(str(uuid4())))


def test_firebase_keys_cached_and_refetched_on_expiry_or_unknown_kid():
    calls = 0
    now = [0.0]

    async def fetch():
        nonlocal calls
        calls += 1
        return JWKS, 100.0

    keys = auth.FirebaseKeys(fetch=fetch, clock=lambda: now[0])

    async def get(kid):
        return await keys.get(kid)

    assert asyncio.run(get("test-kid")) is not None
    assert asyncio.run(get("test-kid")) is not None
    assert calls == 1
    # 모르는 kid: 1분이 지나야 다시 받는다(공개 키 엔드포인트를 두드리지 않게)
    assert asyncio.run(get("rotated-kid")) is None
    assert calls == 1
    now[0] = 61.0
    assert asyncio.run(get("rotated-kid")) is None
    assert calls == 2
    # 만료되면 다시 받는다
    now[0] = 200.0
    asyncio.run(get("test-kid"))
    assert calls == 3


def test_firebase_keys_keep_stale_keys_and_back_off_when_refetch_fails():
    calls = 0
    fail = False
    now = [0.0]

    async def fetch():
        nonlocal calls
        calls += 1
        if fail:
            raise UpstreamUnavailable("firebase", "jwks")
        return JWKS, 100.0

    keys = auth.FirebaseKeys(fetch=fetch, clock=lambda: now[0])

    async def get(kid):
        return await keys.get(kid)

    assert asyncio.run(get("test-kid")) is not None
    # 만료 후 다시 받기에 실패해도 가진 키로 통과한다
    fail = True
    now[0] = 200.0
    assert asyncio.run(get("test-kid")) is not None
    assert calls == 2
    # 실패 직후에는 만료·모르는 kid여도 1분 동안 다시 받지 않는다
    assert asyncio.run(get("test-kid")) is not None
    assert asyncio.run(get("random-kid")) is None
    assert calls == 2
    now[0] = 261.0
    assert asyncio.run(get("test-kid")) is not None
    assert calls == 3


def test_firebase_keys_without_cache_raise_upstream_unavailable():
    calls = 0

    async def fetch():
        nonlocal calls
        calls += 1
        return {"keys": "not-a-list"}, 100.0

    keys = auth.FirebaseKeys(fetch=fetch, clock=lambda: 0.0)
    for _ in range(2):
        with pytest.raises(UpstreamUnavailable):
            asyncio.run(keys.get("test-kid"))
    assert calls == 1
