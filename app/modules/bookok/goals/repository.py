"""연간 독서 목표 저장과 그 해 읽은 기록 수.

모든 쿼리에 회원 조건(`user_id`)을 직접 넣는다. RLS(마이그레이션 0007의 `own_rows`)는 두 번째
방어선이다(docs/09-shared-backend.md 3장). 목표 테이블은 성인 기록과 같은 core 모듈에 있어 기능끼리
import하지 않고 읽는다. 회원 id와 목표 값은 로그에 남기지 않는다.
"""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import delete, extract, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookok.models import ReadingGoal, ReadingRecord


@dataclass(frozen=True)
class GoalRow:
    year: int
    target_count: int


async def list_goals(session: AsyncSession, user_id: UUID, year: int | None) -> list[GoalRow]:
    """내 목표를 연도 내림차순으로. `year`가 있으면 그 해 하나(없으면 빈 목록)."""
    stmt = select(ReadingGoal.year, ReadingGoal.target_count).where(ReadingGoal.user_id == user_id)
    if year is not None:
        stmt = stmt.where(ReadingGoal.year == year)
    stmt = stmt.order_by(ReadingGoal.year.desc())
    rows = await session.execute(stmt)
    return [GoalRow(year=r.year, target_count=r.target_count) for r in rows]


async def set_goal(session: AsyncSession, user_id: UUID, year: int, target_count: int) -> None:
    """그 해 목표를 정한다. 없으면 만들고 있으면 덮어쓴다.

    고치기부터 시도하고, 없으면 savepoint 안에서 넣는다. 같은 해를 처음 정하는 요청이 동시에
    들어오면 한쪽의 넣기가 기본키 충돌로 실패하므로, 그때는 먼저 들어간 행을 고친다.
    """
    update_stmt = (
        update(ReadingGoal)
        .where(ReadingGoal.user_id == user_id, ReadingGoal.year == year)
        .values(target_count=target_count)
        .returning(ReadingGoal.year)
    )
    if (await session.execute(update_stmt)).first() is not None:
        return
    try:
        async with session.begin_nested():
            session.add(ReadingGoal(user_id=user_id, year=year, target_count=target_count))
            await session.flush()
    except IntegrityError:
        if (await session.execute(update_stmt)).first() is None:
            raise


async def delete_goal(session: AsyncSession, user_id: UUID, year: int) -> bool:
    """내 목표면 지우고 True, 없으면 False."""
    stmt = (
        delete(ReadingGoal)
        .where(ReadingGoal.user_id == user_id, ReadingGoal.year == year)
        .returning(ReadingGoal.year)
    )
    return (await session.execute(stmt)).first() is not None


async def count_records_by_year(
    session: AsyncSession, user_id: UUID, years: list[int]
) -> dict[int, int]:
    """내 기록 건수를 연도별로. 읽은 날짜(KST 달력 날짜)의 연도 기준이고, 기록이 없는 해는 빠진다.

    `years`의 가장 이른 해부터 가장 늦은 해까지 한 번에 세고 필요한 해만 돌려준다.
    """
    if not years:
        return {}
    year_of = extract("year", ReadingRecord.read_date)
    stmt = (
        select(year_of.label("year"), func.count().label("n"))
        .where(
            ReadingRecord.user_id == user_id,
            ReadingRecord.read_date >= date(min(years), 1, 1),
            ReadingRecord.read_date < date(max(years) + 1, 1, 1),
        )
        .group_by(year_of)
    )
    wanted = set(years)
    # Postgres의 EXTRACT는 numeric이라 int로 바꿔 비교한다
    return {int(r.year): r.n for r in await session.execute(stmt) if int(r.year) in wanted}
