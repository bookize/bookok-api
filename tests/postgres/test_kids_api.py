"""키즈 Cloud SQL API(#50)를 실제 Postgres(`api_kids` 역할, RLS)로 확인한다.

메모리 SQLite 테스트가 보지 못하는 것: 역할 권한(서평 공개 읽기·본인 쓰기, 찜·도서 생성),
자녀 삭제의 연쇄 삭제, 연령 구분 CHECK, advisory lock, uuid·시각 키셋 비교.
예스24는 catalog.lookup 대역을 쓴다(실제 호출 없음). 테스트 데이터는 가짜 uuid·ISBN만 쓴다.
"""

import asyncio
import secrets
from collections.abc import Awaitable
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core.config import settings
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.modules.kids.children import service as children
from app.modules.kids.children.schemas import CreateChildRequest
from app.modules.kids.read_books import service as read_books
from app.modules.kids.read_books.repository import DuplicateRecord
from app.modules.kids.read_books.schemas import CreateReadBookRequest, ListReadBooksQuery
from app.modules.kids.reading_goals import service as goals
from app.modules.kids.reading_goals.schemas import CreateGoalRequest
from app.modules.kids.reviews import service as reviews
from app.modules.kids.reviews.repository import AlreadyReviewed
from app.modules.kids.reviews.schemas import ListReviewsQuery
from app.modules.kids.scraps import service as scraps
from app.modules.kids.scraps.schemas import ListScrapsQuery
from tests.postgres.test_roles_rls import app_exec, sqlstate

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db", "cloudsql")]

CHECK_VIOLATION = "23514"
RLS_VIOLATION = "42501"


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


async def _owner_scalar(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    async with engine.begin() as conn:
        return (await conn.execute(text(sql), params)).scalar_one()


def owner_scalar(engine: AsyncEngine, sql: str, **params: Any) -> Any:
    return run(_owner_scalar(engine, sql, **params))


@pytest.fixture
def cloudsql(monkeypatch) -> None:
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", True)


@pytest.fixture
def parents(owner_engine: AsyncEngine) -> tuple[UUID, UUID]:
    a, b = uuid4(), uuid4()
    for user_id in (a, b):
        owner_scalar(
            owner_engine,
            "INSERT INTO users (id, auth_provider) VALUES (:id, 'google') RETURNING 1",
            id=user_id,
        )
    return a, b


@pytest.fixture
def isbn(monkeypatch) -> str:
    """이 테스트에서만 예스24에 있는 ISBN(DB는 세션 동안 공유되므로 테스트마다 새로 만든다)."""
    value = f"979{secrets.randbelow(10**10):010d}"

    async def lookup(isbn13: str) -> Yes24Book | None:
        if isbn13 != value:
            return None
        return Yes24Book(isbn13=value, title="가짜 책", source_category="국내도서>어린이")

    monkeypatch.setattr(catalog, "lookup", lookup)
    monkeypatch.setattr(catalog, "lookup_cached", lookup)
    return value


def new_child(parent: UUID, name: str = "가") -> int:
    req = CreateChildRequest(name=name, guardian_consent_version="test-v1")
    return run(children.create_child(parent, req)).id


def test_create_child_writes_consent_and_is_private(parents, owner_engine):
    a, b = parents
    child_id = new_child(a)
    assert (
        owner_scalar(
            owner_engine,
            "SELECT count(*) FROM kids.guardian_consents WHERE child_id = :c AND user_id = :u",
            c=child_id,
            u=a,
        )
        == 1
    )
    assert [c.id for c in run(children.list_children(a))] == [child_id]
    assert run(children.list_children(b)) == []
    with pytest.raises(children.NotFound):
        run(children.delete_child(b, child_id))


def test_child_limit_holds_under_concurrency(parents):
    a, _ = parents

    async def many() -> list[Any]:
        reqs = [
            CreateChildRequest(name=f"아이{i}", guardian_consent_version="v") for i in range(14)
        ]
        return await asyncio.gather(
            *(children.create_child(a, r) for r in reqs), return_exceptions=True
        )

    results = run(many())
    assert sum(1 for r in results if isinstance(r, children.ChildLimitReached)) == 4
    assert len(run(children.list_children(a))) == 10


def test_age_group_check(parents):
    a, _ = parents
    child_id = new_child(a)
    with pytest.raises(DBAPIError) as info:
        app_exec(
            "UPDATE kids.children SET age_group = '중학생' WHERE id = :id",
            "api_kids",
            a,
            id=child_id,
        )
    assert sqlstate(info.value) == CHECK_VIOLATION


def test_read_books_goals_and_cascade(parents, owner_engine, isbn):
    a, b = parents
    child_id = new_child(a)
    row = run(read_books.create(a, child_id, CreateReadBookRequest(isbn13=isbn, rating=4)))
    assert row.isbn13 == isbn
    with pytest.raises(DuplicateRecord):  # savepoint 뒤에도 트랜잭션이 이어진다
        run(read_books.create(a, child_id, CreateReadBookRequest(isbn13=isbn)))
    challenge = CreateReadBookRequest.model_validate({"challenge": {"title": "오늘"}})
    run(read_books.create(a, child_id, challenge))
    with pytest.raises(read_books.ChallengeAlreadyDone):
        run(read_books.create(a, child_id, challenge))
    with pytest.raises(read_books.ChildNotFound):
        run(read_books.create(b, child_id, challenge))

    first = run(read_books.list_page(a, child_id, ListReadBooksQuery(limit=1)))
    assert first.next_cursor is not None
    second = run(
        read_books.list_page(a, child_id, ListReadBooksQuery(limit=1, cursor=first.next_cursor))
    )
    assert [r.isbn13 for r in second.items] == [isbn]
    assert run(read_books.summary(a, child_id)).total_count == 2

    goal = CreateGoalRequest.model_validate(
        {
            "goalType": "monthly",
            "targetBooks": 3,
            "startDate": "2026-01-01",
            "endDate": "2026-01-31",
        }
    )
    assert run(goals.create_goal(a, child_id, goal)).read_count == 0

    run(children.delete_child(a, child_id))
    for table in ("read_books", "reading_goals", "guardian_consents"):
        assert (
            owner_scalar(
                owner_engine,
                f"SELECT count(*) FROM kids.{table} WHERE child_id = :c",  # noqa: S608  고정 목록
                c=child_id,
            )
            == 0
        )


def test_scraps_through_kids_role(parents, isbn):
    a, b = parents
    run(scraps.add(a, isbn))
    run(scraps.add(a, isbn))
    page = run(scraps.list_page(a, ListScrapsQuery()))
    assert [r.isbn13 for r in page.items] == [isbn]
    assert run(scraps.list_page(b, ListScrapsQuery())).items == []
    run(scraps.remove(a, isbn))
    assert run(scraps.list_page(a, ListScrapsQuery())).items == []


def test_reviews_public_read_and_own_write(parents, isbn):
    a, b = parents
    run(reviews.create(a, isbn, 5, "좋아요"))
    with pytest.raises(AlreadyReviewed):
        run(reviews.create(a, isbn, 4, "다시"))
    seen_by_b = run(reviews.list_reviews(b, isbn, ListReviewsQuery()))
    assert seen_by_b.total_count == 1
    assert seen_by_b.items[0].is_mine is False

    book_id = app_exec("SELECT id FROM books WHERE isbn13 = :i", "api_kids", b, i=isbn)[0][0]
    with pytest.raises(DBAPIError) as info:  # 남의 이름으로는 쓰지 못한다
        app_exec(
            "INSERT INTO kids.reviews (user_id, book_id, rating, review_text)"
            " VALUES (:u, :b, 1, 'x')",
            "api_kids",
            b,
            u=a,
            b=book_id,
        )
    assert sqlstate(info.value) == RLS_VIOLATION
    with pytest.raises(DBAPIError):  # 고치거나 지우는 권한은 없다
        app_exec("DELETE FROM kids.reviews WHERE book_id = :b", "api_kids", a, b=book_id)
