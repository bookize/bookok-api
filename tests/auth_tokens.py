"""테스트용 로그인 토큰. 실제 Firebase·Supabase 키가 아니라 테스트에서 만든 키로 서명한다."""

import time
from typing import Any

import jwt
import jwt.algorithms
import pytest
from cryptography.hazmat.primitives.asymmetric import rsa

from app.core import app_check, auth
from app.core.config import settings

PROJECT_ID = "test-project"
SUPABASE_URL = "https://test-ref.supabase.co"
SUPABASE_SECRET = "test-supabase-jwt-secret-at-least-32-bytes"
KID = "test-kid"
PROJECT_NUMBER = "123456789012"
KIDS_APP_ID = "1:123456789012:ios:kidsapp"
ADULT_APP_ID = "1:123456789012:android:adultapp"
WEB_APP_ID = "1:123456789012:web:webapp"

_private_key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(_private_key.public_key(), as_dict=True)
JWKS = {"keys": [{**_jwk, "kid": KID, "alg": "RS256", "use": "sig"}]}


def firebase_token(
    uid: str, provider: str = "google.com", *, kid: str = KID, **overrides: Any
) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": f"https://securetoken.google.com/{PROJECT_ID}",
        "aud": PROJECT_ID,
        "sub": uid,
        "iat": now,
        "exp": now + 3600,
        "auth_time": now,
        "firebase": {"sign_in_provider": provider},
    }
    claims.update(overrides)
    return jwt.encode(claims, _private_key, algorithm="RS256", headers={"kid": kid})


def supabase_token(sub: str, secret: str = SUPABASE_SECRET, **overrides: Any) -> str:
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": f"{SUPABASE_URL}/auth/v1",
        "aud": "authenticated",
        "sub": sub,
        "role": "authenticated",
        "iat": now,
        "exp": now + 3600,
        "app_metadata": {"provider": "kakao"},
    }
    claims.update(overrides)
    return jwt.encode(claims, secret, algorithm="HS256")


def app_check_token(app_id: str, *, typ: str = "JWT", **overrides: Any) -> str:
    """App Check 토큰(https://firebase.google.com/docs/app-check/custom-resource-backend 형식)."""
    now = int(time.time())
    claims: dict[str, Any] = {
        "iss": f"https://firebaseappcheck.googleapis.com/{PROJECT_NUMBER}",
        "aud": [f"projects/{PROJECT_NUMBER}", f"projects/{PROJECT_ID}"],
        "sub": app_id,
        "iat": now,
        "exp": now + 3600,
    }
    claims.update(overrides)
    return jwt.encode(claims, _private_key, algorithm="RS256", headers={"kid": KID, "typ": typ})


@pytest.fixture
def auth_settings(monkeypatch):
    """두 검증기를 테스트 키로 설정한다. Google 공개 키는 받지 않고 JWKS를 바로 넘긴다."""
    monkeypatch.setattr(settings, "firebase_project_id", PROJECT_ID)
    monkeypatch.setattr(settings, "supabase_url", SUPABASE_URL)
    monkeypatch.setattr(settings, "supabase_jwt_secret", SUPABASE_SECRET)

    async def fetch():
        return JWKS, 3600.0

    monkeypatch.setattr(auth, "firebase_keys", auth.FirebaseKeys(fetch=fetch))
    # App Check도 같은 테스트 키로 서명한다
    monkeypatch.setattr(settings, "firebase_project_number", PROJECT_NUMBER)
    monkeypatch.setattr(
        settings,
        "app_check_app_ids",
        {KIDS_APP_ID: "kids", ADULT_APP_ID: "adult", WEB_APP_ID: "web"},
    )
    monkeypatch.setattr(app_check, "app_check_keys", auth.FirebaseKeys(fetch=fetch))


@pytest.fixture
def memory_db(monkeypatch):
    """메모리 SQLite에 모든 테이블을 만들고 db.transaction()이 쓰게 한다."""
    import asyncio

    from sqlalchemy.ext.asyncio import async_sessionmaker
    from sqlalchemy.pool import StaticPool

    from app.core import db

    engine = db.make_engine(
        "sqlite+aiosqlite://", poolclass=StaticPool, connect_args={"check_same_thread": False}
    )

    async def create_all():
        async with engine.begin() as conn:
            await conn.run_sync(db.Base.metadata.create_all)

    asyncio.run(create_all())
    maker = async_sessionmaker(engine, expire_on_commit=False)
    monkeypatch.setattr(db, "get_sessionmaker", lambda: maker)
    yield maker
    asyncio.run(engine.dispose())
