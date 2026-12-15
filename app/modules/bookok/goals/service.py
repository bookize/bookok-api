"""연간 독서 목표. DB만 읽고 쓴다(예스24를 부르지 않는다).

응답에는 그 해 읽은 기록 건수(`read_count`)를 함께 담는다. 같은 트랜잭션에서 세므로 목표와 진행
상황이 같은 시점의 값이다.
"""

from uuid import UUID

from app.core import db

from . import repository
from .errors import GoalNotFound
from .schemas import GoalItem


async def list_goals(user_id: UUID, year: int | None) -> list[GoalItem]:
    async with db.transaction("api_core", user_id) as session:
        goals = await repository.list_goals(session, user_id, year)
        read = await repository.count_records_by_year(session, user_id, [g.year for g in goals])
    return [
        GoalItem(year=g.year, target_count=g.target_count, read_count=read.get(g.year, 0))
        for g in goals
    ]


async def set_goal(user_id: UUID, year: int, target_count: int) -> GoalItem:
    async with db.transaction("api_core", user_id) as session:
        await repository.set_goal(session, user_id, year, target_count)
        read = await repository.count_records_by_year(session, user_id, [year])
    return GoalItem(year=year, target_count=target_count, read_count=read.get(year, 0))


async def delete_goal(user_id: UUID, year: int) -> None:
    async with db.transaction("api_core", user_id) as session:
        deleted = await repository.delete_goal(session, user_id, year)
    if not deleted:
        raise GoalNotFound
