"""DB 역할과 RLS(마이그레이션 0005·0007·0008, app/core/db.py)를 실제 Postgres로 확인한다.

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
from app.modules.web.engagement import repository as engagement_repository

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db")]

INSUFFICIENT_PRIVILEGE = "42501"  # 권한 없음, RLS 위반 모두 이 코드
FOREIGN_KEY_VIOLATION = "23503"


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
    # ISBN 도서는 모두에게 보인다. DB를 세션 동안 함께 쓰므로 전체 개수 대신 픽스처의 ISBN으로 본다
    isbn_books = "SELECT count(*) AS n FROM books WHERE isbn13 = '9791100000001'"
    assert app_exec(isbn_books, "api_core", a)[0].n == 1
    assert_denied("INSERT INTO books (title, created_by) VALUES ('x', :b)", "api_core", a, b=b)


def test_manual_books_can_be_updated_only_by_owner_and_only_three_columns(members):
    """수정은 내가 만든 직접 입력 도서의 제목·저자·카테고리만(마이그레이션 0008)."""
    a, b = members  # 각자의 직접 입력 도서 id가 회원 id와 같다
    changed = app_exec(
        "UPDATE books SET title = 'new', authors = ARRAY['x'], category_code = 'ART'"
        " WHERE id = :a RETURNING id",
        "api_core",
        a,
        a=a,
    )
    assert [r.id for r in changed] == [a]

    # 남의 도서와 모두가 공유하는 ISBN 도서는 정책이 걸러 0행이다(오류 없이)
    assert (
        app_exec("UPDATE books SET title = 'x' WHERE id = :a RETURNING id", "api_core", b, a=a)
        == []
    )
    isbn_update = (
        "UPDATE books SET category_code = 'ART' WHERE isbn13 = '9791100000001' RETURNING id"
    )
    assert app_exec(isbn_update, "api_core", a) == []

    # isbn13·created_by는 컬럼 권한이 없어 ISBN 도서로 바뀌거나 남에게 넘어갈 수 없다
    assert_denied("UPDATE books SET isbn13 = '9791100000002' WHERE id = :a", "api_core", a, a=a)
    assert_denied("UPDATE books SET created_by = :b WHERE id = :a", "api_core", a, a=a, b=b)

    # 키즈 라우터는 수정·삭제 권한이 없다
    assert_denied("UPDATE books SET title = 'x' WHERE id = :a", "api_kids", a, a=a)
    assert_denied("DELETE FROM books WHERE id = :a", "api_kids", a, a=a)


def test_manual_books_can_be_deleted_only_by_owner_and_not_while_referenced(members):
    a, b = members
    # 남의 도서와 ISBN 도서는 정책이 걸러 0행이다
    assert app_exec("DELETE FROM books WHERE id = :a RETURNING id", "api_core", b, a=a) == []
    isbn_delete = "DELETE FROM books WHERE isbn13 = '9791100000001' RETURNING id"
    assert app_exec(isbn_delete, "api_core", a) == []

    # 기록이 쓰는 도서는 외래 키(NO ACTION)가 지우지 못하게 한다
    app_exec(
        "INSERT INTO reading_records (user_id, book_id, read_date, rating)"
        " VALUES (:a, :a, '2026-01-01', 4)",
        "api_core",
        a,
        a=a,
    )
    with pytest.raises(DBAPIError) as info:
        app_exec("DELETE FROM books WHERE id = :a", "api_core", a, a=a)
    assert sqlstate(info.value) == FOREIGN_KEY_VIOLATION

    app_exec("DELETE FROM reading_records WHERE user_id = :a", "api_core", a, a=a)
    deleted = app_exec("DELETE FROM books WHERE id = :a RETURNING id", "api_core", a, a=a)
    assert [r.id for r in deleted] == [a]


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


ISBN_BOOK = "SELECT id FROM books WHERE isbn13 = '9791100000001'"
INSERT_RECORD = (
    "INSERT INTO reading_records (user_id, book_id, read_date, rating)"
    " VALUES (:u, :bk, '2026-12-01', 4.5)"
)


def test_adult_records_are_closed_to_kids_role(members):
    """성인 독서 기록·목표는 api_core만 쓴다. 키즈 라우터는 읽지 못한다(0007)."""
    a, _ = members
    assert_denied("SELECT count(*) FROM reading_records", "api_kids", a)
    assert_denied("SELECT count(*) FROM reading_goals", "api_kids", a)


def test_records_visible_and_writable_only_by_owner(members):
    a, b = members
    isbn_book = app_exec(ISBN_BOOK, "api_core", a)[0].id
    app_exec(INSERT_RECORD, "api_core", a, u=a, bk=isbn_book)

    count = "SELECT count(*) AS n FROM reading_records"
    assert app_exec(count, "api_core", a)[0].n == 1
    assert app_exec(count, "api_core", b)[0].n == 0
    assert app_exec(count, "api_core", None)[0].n == 0  # 회원 id가 없으면 아무것도 안 보인다
    # 다른 회원 이름으로는 만들 수 없다
    assert_denied(INSERT_RECORD, "api_core", a, u=b, bk=isbn_book)
    # 다른 회원의 기록은 고치거나 지울 수 없다(보이지 않아 0행)
    app_exec("UPDATE reading_records SET rating = 1 WHERE user_id = :a", "api_core", b, a=a)
    app_exec("DELETE FROM reading_records WHERE user_id = :a", "api_core", b, a=a)
    assert app_exec("SELECT rating FROM reading_records", "api_core", a)[0].rating == 4.5
    # 기록을 내 것에서 남의 것으로 넘길 수도 없다
    assert_denied("UPDATE reading_records SET user_id = :b", "api_core", a, b=b)


def test_record_cannot_reference_other_members_manual_book(members):
    """FK 검사는 RLS를 거치지 않으므로 쓰기 정책이 다른 회원의 직접 입력 도서 참조를 막는다."""
    a, b = members
    app_exec(INSERT_RECORD, "api_core", a, u=a, bk=a)  # 내가 만든 직접 입력 도서(id가 회원 id)
    assert_denied(INSERT_RECORD, "api_core", a, u=a, bk=b)
    # 기록을 고쳐서 남의 직접 입력 도서로 옮길 수도 없다
    assert_denied("UPDATE reading_records SET book_id = :b", "api_core", a, b=b)


def test_goals_visible_and_writable_only_by_owner(members):
    a, b = members
    insert = "INSERT INTO reading_goals (user_id, year, target_count) VALUES (:u, 2026, 30)"
    app_exec(insert, "api_core", a, u=a)

    count = "SELECT count(*) AS n FROM reading_goals"
    assert app_exec(count, "api_core", a)[0].n == 1
    assert app_exec(count, "api_core", b)[0].n == 0
    assert_denied(insert, "api_core", a, u=b)
    app_exec("UPDATE reading_goals SET target_count = 5 WHERE user_id = :a", "api_core", b, a=a)
    assert app_exec("SELECT target_count FROM reading_goals", "api_core", a)[0].target_count == 30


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
