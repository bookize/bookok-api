"""연간 독서 목표 서비스를 실제 Postgres(api_core 역할, RLS)로 확인한다(#73).

메모리 SQLite 테스트(app/modules/bookok/goals/tests/test_router.py)가 보지 못하는 것:
본인 행만 보이는 RLS 아래의 덮어쓰기(UPDATE ... RETURNING)·삭제, 같은 해를 동시에 처음 정할 때의
기본키 충돌 복구, Postgres의 `EXTRACT(year ...)`(numeric)로 센 연도별 기록 수. 테스트 데이터는 가짜
uuid·ISBN만 쓴다.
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

from app.modules.bookok.goals import service
from app.modules.bookok.goals.errors import GoalNotFound

pytestmark = [pytest.mark.postgres, pytest.mark.usefixtures("app_db")]


def run(coro: Awaitable[Any]) -> Any:
    return asyncio.run(coro)  # ty: ignore[invalid-argument-type]


async def _owner_exec(engine: AsyncEngine, sql: str, **params: Any) -> None:
    async with engine.begin() as conn:
        await conn.execute(text(sql), params)


def owner_exec(engine: AsyncEngine, sql: str, **params: Any) -> None:
    run(_owner_exec(engine, sql, **params))


@pytest.fixture
def members(owner_engine: AsyncEngine) -> tuple[UUID, UUID]:
    a, b = uuid4(), uuid4()
    for user_id in (a, b):
        owner_exec(
            owner_engine,
            "INSERT INTO users (id, auth_provider) VALUES (:id, 'google')",
            id=user_id,
        )
    return a, b


def read_books(engine: AsyncEngine, user_id: UUID, *days: date) -> None:
    """그 회원이 한 권을 그 날짜들에 읽은 기록을 주인 접속으로 직접 넣는다."""
    book_id = uuid4()
    owner_exec(
        engine,
        "INSERT INTO books (id, isbn13) VALUES (:id, :isbn)",
        id=book_id,
        isbn=f"979{secrets.randbelow(10**10):010d}",
    )
    for day in days:
        owner_exec(
            engine,
            "INSERT INTO reading_records (user_id, book_id, read_date, rating)"
            " VALUES (:u, :bk, :d, 4)",
            u=user_id,
            bk=book_id,
            d=day,
        )


def test_set_creates_then_overwrites(members):
    a, _ = members
    created = run(service.set_goal(a, 2026, 12))
    assert (created.year, created.target_count, created.read_count) == (2026, 12, 0)

    run(service.set_goal(a, 2026, 30))
    assert [(g.year, g.target_count) for g in run(service.list_goals(a, None))] == [(2026, 30)]


def test_list_is_newest_first_and_can_filter_one_year(members):
    a, _ = members
    for year in (2024, 2026, 2025):
        run(service.set_goal(a, year, 10))
    assert [g.year for g in run(service.list_goals(a, None))] == [2026, 2025, 2024]
    assert [g.year for g in run(service.list_goals(a, 2025))] == [2025]
    assert run(service.list_goals(a, 2023)) == []


def test_goals_are_hidden_from_other_members(members):
    a, b = members
    run(service.set_goal(a, 2026, 12))

    assert run(service.list_goals(b, None)) == []
    with pytest.raises(GoalNotFound):  # 남의 목표는 지울 수 없다(없는 것과 같다)
        run(service.delete_goal(b, 2026))

    run(service.set_goal(b, 2026, 99))  # 같은 해를 정해도 A의 행은 건드려지지 않는다
    assert run(service.list_goals(a, None))[0].target_count == 12
    assert run(service.list_goals(b, None))[0].target_count == 99


def test_delete_removes_the_goal(members):
    a, _ = members
    run(service.set_goal(a, 2026, 12))
    run(service.delete_goal(a, 2026))
    assert run(service.list_goals(a, None)) == []
    with pytest.raises(GoalNotFound):
        run(service.delete_goal(a, 2026))


def test_read_count_counts_my_records_by_reading_year(members, owner_engine):
    a, b = members
    read_books(
        owner_engine,
        a,
        date(2024, 12, 31),
        date(2025, 1, 1),
        date(2025, 6, 15),
        date(2025, 12, 31),
        date(2026, 1, 1),
    )
    read_books(owner_engine, b, date(2025, 5, 5), date(2025, 5, 6))  # 다른 회원의 기록
    for year in (2023, 2024, 2025, 2026):
        run(service.set_goal(a, year, 10))

    by_year = {g.year: g.read_count for g in run(service.list_goals(a, None))}
    assert by_year == {2026: 1, 2025: 3, 2024: 1, 2023: 0}
    assert run(service.set_goal(a, 2025, 20)).read_count == 3


def test_concurrent_first_set_of_the_same_year_ends_with_one_row(members):
    """두 요청이 같은 해를 처음 정하면 한쪽의 INSERT가 기본키 충돌로 실패한다. 그때는 먼저
    들어간 행을 고친다.

    실제로 겹치지 않고 차례로 처리돼도 결과는 같다. 어느 쪽이든 예외 없이 행 하나가 남아야 한다.
    """
    a, _ = members

    async def both() -> None:
        await asyncio.gather(service.set_goal(a, 2026, 10), service.set_goal(a, 2026, 20))

    run(both())
    goals = run(service.list_goals(a, None))
    assert len(goals) == 1
    assert goals[0].target_count in (10, 20)
