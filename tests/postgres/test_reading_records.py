"""독서 기록·목표 테이블의 DB 제약(마이그레이션 0007)을 실제 Postgres로 확인한다.

값 범위(평점 0.5 단위)와 중복 방지는 DB가 마지막으로 막는다. API 검증(`records/schemas.py`)이
뚫려도 잘못된 값이 저장되지 않아야 한다. 테스트 데이터는 가짜 uuid·ISBN만 쓴다.
"""

import asyncio
import secrets
from collections.abc import Awaitable
from datetime import date
from decimal import Decimal
from typing import Any, NamedTuple
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine

pytestmark = pytest.mark.postgres

UNIQUE_VIOLATION = "23505"
CHECK_VIOLATION = "23514"
FOREIGN_KEY_VIOLATION = "23503"

INSERT_RECORD = (
    "INSERT INTO reading_records (user_id, book_id, read_date, rating, review, category_override)"
    " VALUES (:u, :bk, :d, :r, :rv, :co)"
)
INSERT_GOAL = "INSERT INTO reading_goals (user_id, year, target_count) VALUES (:u, :y, :t)"
DAY = date(2026, 12, 1)


class Member(NamedTuple):
    user_id: UUID
    book_id: UUID


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


async def _exec(engine: AsyncEngine, sql: str, **params: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(sql), params)


def owner_exec(engine: AsyncEngine, sql: str, **params: Any) -> None:
    run(_exec(engine, sql, **params))


def assert_rejected(engine: AsyncEngine, sqlstate: str, sql: str, **params: Any) -> None:
    with pytest.raises(IntegrityError) as info:
        owner_exec(engine, sql, **params)
    assert getattr(info.value.orig, "sqlstate", None) == sqlstate, info.value


def record(
    m: Member,
    rating: str = "4",
    day: date = DAY,
    review: str | None = None,
    category_override: str | None = None,
) -> dict[str, Any]:
    return {
        "u": m.user_id,
        "bk": m.book_id,
        "d": day,
        "r": Decimal(rating),
        "rv": review,
        "co": category_override,
    }


@pytest.fixture
def member(owner_engine: AsyncEngine) -> Member:
    """회원 한 명과 그 회원이 읽은 ISBN 도서 한 권."""
    user_id, book_id = uuid4(), uuid4()
    owner_exec(
        owner_engine, "INSERT INTO users (id, auth_provider) VALUES (:id, 'google')", id=user_id
    )
    owner_exec(
        owner_engine,
        "INSERT INTO books (id, isbn13) VALUES (:id, :isbn)",
        id=book_id,
        isbn=f"979{secrets.randbelow(10**10):010d}",
    )
    return Member(user_id, book_id)


@pytest.mark.parametrize("rating", ["0.5", "1", "3.5", "4.5", "5"])
def test_valid_ratings_are_stored(owner_engine, member, rating):
    owner_exec(owner_engine, INSERT_RECORD, **record(member, rating))


@pytest.mark.parametrize("rating", ["0", "0.4", "0.75", "4.25", "5.5", "-1"])
def test_ratings_off_the_half_step_or_range_are_rejected(owner_engine, member, rating):
    # 0.75·4.25는 numeric(2,1)이 0.8·4.3으로 반올림해 저장하려 하므로 0.5 단위 검사에 걸린다
    assert_rejected(owner_engine, CHECK_VIOLATION, INSERT_RECORD, **record(member, rating))


def test_same_book_same_day_is_rejected_but_another_day_is_allowed(owner_engine, member):
    owner_exec(owner_engine, INSERT_RECORD, **record(member, "4"))
    assert_rejected(owner_engine, UNIQUE_VIOLATION, INSERT_RECORD, **record(member, "5"))
    owner_exec(owner_engine, INSERT_RECORD, **record(member, "5", day=date(2026, 12, 2)))  # 재독


def test_review_limit_is_2000_characters(owner_engine, member):
    owner_exec(owner_engine, INSERT_RECORD, **record(member, review="가" * 2000))
    assert_rejected(
        owner_engine,
        CHECK_VIOLATION,
        INSERT_RECORD,
        **record(member, day=date(2026, 12, 2), review="가" * 2001),
    )


def test_category_override_must_be_a_standard_category(owner_engine, member):
    owner_exec(owner_engine, INSERT_RECORD, **record(member, category_override="NOVEL"))
    assert_rejected(
        owner_engine,
        FOREIGN_KEY_VIOLATION,
        INSERT_RECORD,
        **record(member, day=date(2026, 12, 2), category_override="NOT_A_CATEGORY"),
    )


@pytest.mark.parametrize(
    ("year", "target"),
    [(1899, 10), (2101, 10), (2026, 0), (2026, 1001)],
    ids=["year-low", "year-high", "target-zero", "target-over"],
)
def test_goal_out_of_range_is_rejected(owner_engine, member, year, target):
    assert_rejected(owner_engine, CHECK_VIOLATION, INSERT_GOAL, u=member.user_id, y=year, t=target)


def test_goal_is_one_per_year(owner_engine, member):
    owner_exec(owner_engine, INSERT_GOAL, u=member.user_id, y=2026, t=30)
    assert_rejected(owner_engine, UNIQUE_VIOLATION, INSERT_GOAL, u=member.user_id, y=2026, t=10)
    owner_exec(owner_engine, INSERT_GOAL, u=member.user_id, y=2027, t=10)
