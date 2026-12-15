"""AI 사서의 독서 기록 요약을 실제 Postgres(api_core 역할, RLS)로 확인한다(#70).

메모리 SQLite 테스트가 보지 못하는 것: Postgres의 `SUM(numeric)`·`COUNT`·`GROUP BY coalesce(...)`
결과 형식, 본인 행만 보이는 RLS 아래의 집계. 테스트 데이터는 가짜 uuid·ISBN만 쓴다.
"""

import asyncio
import secrets
from collections.abc import Awaitable
from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncEngine

from app.core import db
from app.modules.bookok.librarian import repository
from app.modules.bookok.librarian.repository import CategoryTally, ReadingSummary

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db")]


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


async def _owner(engine: AsyncEngine, sql: str, **params: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(sql), params)


def owner_exec(engine: AsyncEngine, sql: str, **params: Any) -> None:
    run(_owner(engine, sql, **params))


@pytest.fixture
def members(owner_engine: AsyncEngine) -> tuple[UUID, UUID]:
    a, b = uuid4(), uuid4()
    for user_id in (a, b):
        owner_exec(
            owner_engine, "INSERT INTO users (id, auth_provider) VALUES (:id, 'google')", id=user_id
        )
    return a, b


def read(
    engine: AsyncEngine,
    user_id: UUID,
    category: str,
    rating: str,
    day: date,
    override: str | None = None,
) -> None:
    """그 분야의 ISBN 도서 한 권을 그 날짜에 읽은 기록 1건(주인 접속으로 직접 넣는다)."""
    book_id = uuid4()
    owner_exec(
        engine,
        "INSERT INTO books (id, isbn13, category_code) VALUES (:id, :isbn, :cat)",
        id=book_id,
        isbn=f"979{secrets.randbelow(10**10):010d}",
        cat=category,
    )
    owner_exec(
        engine,
        "INSERT INTO reading_records (user_id, book_id, read_date, rating, category_override)"
        " VALUES (:u, :bk, :d, :r, :co)",
        u=user_id,
        bk=book_id,
        d=day,
        r=rating,
        co=override,
    )


def summary(user_id: UUID, year: int = 2026) -> ReadingSummary:
    async def go() -> ReadingSummary:
        async with db.transaction("api_core", user_id) as session:
            return await repository.reading_summary(session, user_id, year)

    return run(go())


def test_empty_member_has_an_empty_summary(members):
    a, _ = members
    assert summary(a) == ReadingSummary(total=0, this_year=0, avg_rating=None, top_categories=[])


def test_counts_average_and_top_categories(members, owner_engine):
    a, _ = members
    read(owner_engine, a, "SCIENCE", "4.5", date(2026, 3, 1))
    read(owner_engine, a, "SCIENCE", "4.0", date(2025, 3, 1))
    read(owner_engine, a, "NOVEL", "3.0", date(2026, 5, 1))
    read(owner_engine, a, "HISTORY", "5.0", date(2026, 6, 1))
    read(owner_engine, a, "ART", "2.0", date(2026, 7, 1))

    got = summary(a)
    assert (got.total, got.this_year, got.avg_rating) == (5, 4, 3.7)  # 18.5/5=3.7
    # 건수 내림차순, 동률은 표준 카테고리 순서(소설 < 역사 < 예술). 상위 3개만
    assert got.top_categories == [
        CategoryTally("SCIENCE", 2, 4.3),  # (4.5+4.0)/2=4.25는 통계 화면처럼 4.3으로 올린다
        CategoryTally("NOVEL", 1, 3.0),
        CategoryTally("HISTORY", 1, 5.0),
    ]


def test_this_year_uses_the_reading_date_boundaries(members, owner_engine):
    a, _ = members
    read(owner_engine, a, "NOVEL", "4", date(2025, 12, 31))
    read(owner_engine, a, "NOVEL", "4", date(2026, 1, 1))
    read(owner_engine, a, "NOVEL", "4", date(2026, 12, 31))
    read(owner_engine, a, "NOVEL", "4", date(2027, 1, 1))
    assert (summary(a, 2026).total, summary(a, 2026).this_year) == (4, 2)


def test_a_category_chosen_on_the_record_wins_over_the_books_default(members, owner_engine):
    a, _ = members
    read(owner_engine, a, "NOVEL", "4", date(2026, 1, 1), override="SCIENCE")
    read(owner_engine, a, "NOVEL", "4", date(2026, 1, 2))
    assert [(t.code, t.count) for t in summary(a).top_categories] == [("NOVEL", 1), ("SCIENCE", 1)]


def test_other_members_records_are_not_counted(members, owner_engine):
    a, b = members
    read(owner_engine, a, "SCIENCE", "5", date(2026, 1, 1))
    for day in (date(2026, 2, 1), date(2026, 3, 1)):
        read(owner_engine, b, "NOVEL", "1", day)

    got_a, got_b = summary(a), summary(b)
    assert (got_a.total, got_a.this_year, got_a.avg_rating) == (1, 1, 5.0)
    assert [t.code for t in got_a.top_categories] == ["SCIENCE"]
    assert (got_b.total, got_b.this_year, got_b.avg_rating) == (2, 2, 1.0)
