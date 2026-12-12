"""토큰으로 회원 찾기·만들기(app/core/users.py, docs/09-shared-backend.md 2장)."""

import asyncio
from uuid import UUID, uuid4

import pytest
from sqlalchemy import func, select

from app.core.users import TokenIdentity, User, canonical_uuid, find_or_create_user


def run(maker, identity: TokenIdentity) -> User:
    async def go():
        async with maker() as session, session.begin():
            return await find_or_create_user(session, identity)

    return asyncio.run(go())


def count(maker) -> int:
    async def go():
        async with maker() as session:
            return await session.scalar(select(func.count()).select_from(User))

    return asyncio.run(go())


def supabase(sub: str) -> TokenIdentity:
    return TokenIdentity(kind="supabase", subject=sub, provider="kakao")


def firebase(uid: str) -> TokenIdentity:
    return TokenIdentity(kind="firebase", subject=uid, provider="google")


def test_canonical_uuid():
    value = str(uuid4())
    assert canonical_uuid(value) == UUID(value)
    assert canonical_uuid(value.upper()) is None
    assert canonical_uuid(value.replace("-", "")) is None
    assert canonical_uuid("aB3dE5fG7hJ9kL1mN3pQ5rS7tU9v") is None  # 일반 Firebase uid


def test_supabase_first_login_creates_row_with_sub_as_id(memory_db):
    sub = str(uuid4())
    user = run(memory_db, supabase(sub))
    assert user.id == UUID(sub)
    assert user.firebase_uid is None
    assert user.auth_provider == "kakao"
    assert run(memory_db, supabase(sub)).id == user.id
    assert count(memory_db) == 1


def test_firebase_new_member_gets_random_id(memory_db):
    user = run(memory_db, firebase("aB3dE5fG7hJ9kL1mN3pQ5rS7tU9v"))
    assert user.firebase_uid == "aB3dE5fG7hJ9kL1mN3pQ5rS7tU9v"
    assert str(user.id) != user.firebase_uid
    assert run(memory_db, firebase("aB3dE5fG7hJ9kL1mN3pQ5rS7tU9v")).id == user.id


def test_firebase_uuid_uid_links_row_made_by_supabase_token(memory_db):
    """전환기에 Supabase 토큰으로 만든 행에 #53 이후 Firebase 로그인이 이어진다."""
    sub = str(uuid4())
    before = run(memory_db, supabase(sub))
    after = run(memory_db, firebase(sub))
    assert after.id == before.id
    assert after.firebase_uid == sub
    assert count(memory_db) == 1


def test_firebase_uuid_uid_first_login_uses_uid_as_id(memory_db):
    """#52보다 먼저 Firebase로 처음 로그인한 이관 회원도 원래 id로 행이 생긴다."""
    uid = str(uuid4())
    user = run(memory_db, firebase(uid))
    assert user.id == UUID(uid)
    # 그 뒤 Supabase 토큰(전환기)으로 들어와도 같은 행이다
    assert run(memory_db, supabase(uid)).id == user.id
    assert count(memory_db) == 1


def test_supabase_subject_must_be_uuid(memory_db):
    with pytest.raises(ValueError, match="uuid"):
        run(memory_db, supabase("not-a-uuid"))
