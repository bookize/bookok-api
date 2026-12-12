"""DB 역할과 RLS(마이그레이션 0005, app/core/db.py transaction)를 실제 Postgres로 확인한다.

docs/09-shared-backend.md 3장의 세 겹 중 DB 쪽 두 겹이다.
- 역할: 성인·공통(api_core)은 kids 스키마를 못 읽는다. 역할을 안 걸면 아무것도 못 한다
- RLS: app.user_id의 행만 보이고 쓸 수 있다. 다른 회원의 직접 입력 도서는 참조할 수 없다
"""

import asyncio
from collections.abc import Awaitable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core import db
from app.core.config import settings
from app.core.users import TokenIdentity, find_or_create_user
from app.features.engagement import repository as engagement_repository

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db")]

INSUFFICIENT_PRIVILEGE = "42501"  # 권한 없음, RLS 위반 모두 이 코드


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


def sqlstate(exc: DBAPIError) -> str | None:
    return getattr(exc.orig, "sqlstate", None)


async def _owner(engine: AsyncEngine, sql: str, **params: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(sql), params)


def owner_exec(engine: AsyncEngine, sql: str, **params: Any) -> None:
    run(_owner(engine, sql, **params))


async def _app(sql: str, role: db.DbRole, user_id: UUID | None, **params: Any) -> list[Any]:
    async with db.transaction(role, user_id) as session:
        result = await session.execute(text(sql), params)
        return list(result.all()) if getattr(result, "returns_rows", False) else []


def app_exec(
    sql: str, role: db.DbRole = "api_core", user_id: UUID | None = None, **params: Any
) -> list[Any]:
    return run(_app(sql, role, user_id, **params))


def assert_denied(sql: str, role: db.DbRole = "api_core", user_id=None, **params: Any) -> None:
    with pytest.raises(DBAPIError) as info:
        app_exec(sql, role, user_id, **params)
    assert sqlstate(info.value) == INSUFFICIENT_PRIVILEGE, info.value


@pytest.fixture
def members(owner_engine) -> tuple[UUID, UUID]:
    """회원 두 명과 각자의 자녀, 직접 입력 도서, ISBN 도서 1권."""
    a, b = uuid4(), uuid4()
    for user_id in (a, b):
        owner_exec(
            owner_engine,
            "INSERT INTO users (id, auth_provider) VALUES (:id, 'google')",
            id=user_id,
        )
        owner_exec(
            owner_engine,
            "INSERT INTO kids.children (parent_id, nickname) VALUES (:id, 'test')",
            id=user_id,
        )
        owner_exec(
            owner_engine,
            "INSERT INTO books (id, title, created_by) VALUES (:book, 'manual', :id)",
            book=user_id,  # 테스트 편의상 직접 입력 도서 id를 회원 id와 같게 둔다
            id=user_id,
        )
    owner_exec(
        owner_engine,
        "INSERT INTO books (isbn13) VALUES ('9791100000001') ON CONFLICT DO NOTHING",
    )
    return a, b


def test_without_role_switch_login_role_has_no_privileges(members, monkeypatch):
    """역할을 거는 것을 잊으면 권한 오류로 끝난다(닫힌 쪽으로 실패)."""
    monkeypatch.setattr(settings, "db_role_switch", False)
    assert_denied("SELECT count(*) FROM users")
    assert_denied("SELECT count(*) FROM recommendation_request")


def test_core_role_cannot_touch_kids_schema(members):
    a, _ = members
    assert_denied("SELECT count(*) FROM kids.children", "api_core", a)


def test_kids_role_cannot_touch_adult_only_tables(members):
    a, _ = members
    assert_denied("SELECT count(*) FROM user_consents", "api_kids", a)
    assert_denied("SELECT count(*) FROM recommendation_request", "api_kids", a)
    assert_denied("UPDATE users SET nickname = 'x'", "api_kids", a)


def test_children_visible_only_to_parent(members):
    a, b = members
    rows = app_exec("SELECT parent_id FROM kids.children", "api_kids", a)
    assert [r.parent_id for r in rows] == [a]
    assert app_exec("SELECT count(*) AS n FROM kids.children", "api_kids", None)[0].n == 0
    # 다른 회원 아래에 자녀를 만들 수 없다
    assert_denied("INSERT INTO kids.children (parent_id) VALUES (:b)", "api_kids", a, b=b)
    # 다른 회원의 자녀는 고칠 수도 없다(보이지 않아 0행)
    app_exec(
        "UPDATE kids.children SET nickname = 'changed' WHERE parent_id = :b", "api_kids", a, b=b
    )
    rows = app_exec("SELECT nickname FROM kids.children", "api_kids", b)
    assert [r.nickname for r in rows] == ["test"]


def test_consents_visible_only_to_member(members):
    a, b = members
    app_exec(
        "INSERT INTO user_consents (user_id, consent_type, version, app)"
        " VALUES (:a, 'terms', 'v1', 'adult')",
        "api_core",
        a,
        a=a,
    )
    assert app_exec("SELECT count(*) AS n FROM user_consents", "api_core", a)[0].n == 1
    assert app_exec("SELECT count(*) AS n FROM user_consents", "api_core", b)[0].n == 0
    assert_denied(
        "INSERT INTO user_consents (user_id, consent_type, version, app)"
        " VALUES (:b, 'terms', 'v1', 'adult')",
        "api_core",
        a,
        b=b,
    )


def test_manual_books_visible_only_to_owner(members):
    a, b = members
    rows = app_exec("SELECT id FROM books WHERE isbn13 IS NULL", "api_core", a)
    assert [r.id for r in rows] == [a]
    assert (
        app_exec("SELECT count(*) AS n FROM books WHERE isbn13 IS NOT NULL", "api_core", a)[0].n
        == 1
    )
    assert_denied("INSERT INTO books (title, created_by) VALUES ('x', :b)", "api_core", a, b=b)


@pytest.mark.parametrize("role", ["api_core", "api_kids"])
def test_scrap_cannot_reference_other_members_manual_book(members, role):
    """FK 검사는 RLS를 거치지 않으므로 쓰기 정책이 다른 회원의 직접 입력 도서 참조를 막는다."""
    a, b = members
    isbn_book = app_exec("SELECT id FROM books WHERE isbn13 = '9791100000001'", role, a)[0].id
    app_exec("INSERT INTO book_scraps (user_id, book_id) VALUES (:a, :bk)", role, a, a=a, bk=a)
    app_exec(
        "INSERT INTO book_scraps (user_id, book_id) VALUES (:a, :bk)", role, a, a=a, bk=isbn_book
    )
    assert_denied("INSERT INTO book_scraps (user_id, book_id) VALUES (:a, :bk)", role, a, a=a, bk=b)
    assert app_exec("SELECT count(*) AS n FROM book_scraps", role, b)[0].n == 0
    app_exec("DELETE FROM book_scraps WHERE user_id = :a", role, a, a=a)


def test_app_paths_work_under_core_role(owner_engine):
    """지금 앱이 쓰는 경로(회원 생성, 추천 저장, 클릭, 90일 삭제)가 api_core 권한으로 동작한다."""

    async def sign_in() -> UUID:
        async with db.transaction() as session:
            user = await find_or_create_user(
                session, TokenIdentity(kind="firebase", subject="pgTestUid123", provider="google")
            )
            return user.id

    user_id = run(sign_in())
    assert run(sign_in()) == user_id

    request_id = uuid4()
    app_exec(
        "INSERT INTO recommendation_request"
        " (request_id, age_group, kdc, page_range, concern, result_count, latency_ms, degraded)"
        " VALUES (:id, '30', ARRAY['1'], 'any', 'test', 1, 1, ARRAY[]::text[])",
        id=request_id,
    )
    app_exec(
        "INSERT INTO recommendation_item (request_id, rank, isbn, reason_type)"
        " VALUES (:id, 1, '9791100000009', 'template')",
        id=request_id,
    )

    async def click() -> None:
        async with db.transaction() as session:
            await engagement_repository.add_click(session, request_id, "9791100000009", "buy")

    run(click())  # serial 시퀀스 권한
    app_exec(
        "UPDATE recommendation_request SET concern = NULL WHERE request_id = :id", id=request_id
    )
