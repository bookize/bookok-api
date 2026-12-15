"""자녀 독서 목표 목록·추가·수정·삭제와 진행(그 기간의 기록 수)."""

from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import InvalidField
from app.modules.kids import store
from app.modules.kids.kst import as_utc, kst_date, kst_day_start
from app.modules.kids.models import KidsReadingGoal

from . import repository
from .schemas import CreateGoalRequest, GoalItem, UpdateGoalRequest, period_error


class ChildNotFound(Exception):
    """자녀가 없거나 내 자녀가 아니다. 404 not_found."""


class GoalNotFound(Exception):
    """목표가 없거나 내 목표가 아니다. 404 not_found."""


async def _items(
    session: AsyncSession, user_id: UUID, goals: Sequence[KidsReadingGoal]
) -> list[GoalItem]:
    """목표마다 그 기간(한국 날짜, 시작·끝 포함)의 기록 수를 센다. 자녀마다 한 번만 읽는다."""
    counts: dict[UUID, int] = {}
    for child_id in {g.child_id for g in goals}:
        own = [g for g in goals if g.child_id == child_id]
        since = kst_day_start(min(g.start_date for g in own))
        until = kst_day_start(max(g.end_date for g in own) + timedelta(days=1))
        days = [
            kst_date(t)
            for t in await repository.read_times(session, user_id, child_id, since, until)
        ]
        for g in own:
            counts[g.id] = sum(1 for d in days if g.start_date <= d <= g.end_date)
    return [
        GoalItem(
            id=g.id,
            child_id=g.child_id,
            goal_type=g.goal_type,  # ty: ignore[invalid-argument-type]  DB CHECK가 두 값만 허용
            target_books=g.target_books,
            start_date=g.start_date,
            end_date=g.end_date,
            is_active=g.is_active is not False,
            read_count=counts[g.id],
            created_at=as_utc(g.created_at) if g.created_at is not None else None,
        )
        for g in goals
    ]


async def list_goals(user_id: UUID, child_id: int, active: bool | None) -> list[GoalItem]:
    async with store.transaction(user_id) as session:
        if not await store.owns_child(session, user_id, child_id):
            raise ChildNotFound
        goals = await repository.list_goals(session, user_id, child_id, active)
        return await _items(session, user_id, goals)


async def create_goal(user_id: UUID, child_id: int, req: CreateGoalRequest) -> GoalItem:
    async with store.transaction(user_id) as session:
        if not await store.owns_child(session, user_id, child_id):
            raise ChildNotFound
        goal = await repository.add_goal(session, user_id, child_id, req.model_dump())
        return (await _items(session, user_id, [goal]))[0]


async def update_goal(user_id: UUID, goal_id: UUID, req: UpdateGoalRequest) -> GoalItem:
    changes = req.changes()
    async with store.transaction(user_id) as session:
        goal = await repository.get_goal(session, user_id, goal_id)
        if goal is None:
            raise GoalNotFound
        field = period_error(
            changes.get("goal_type", goal.goal_type),
            changes.get("start_date", goal.start_date),
            changes.get("end_date", goal.end_date),
        )
        if field is not None:
            raise InvalidField(field)
        await repository.update_goal(session, user_id, goal_id, changes)
        updated = await repository.get_goal(session, user_id, goal_id)
        if updated is None:
            raise GoalNotFound
        return (await _items(session, user_id, [updated]))[0]


async def delete_goal(user_id: UUID, goal_id: UUID) -> None:
    async with store.transaction(user_id) as session:
        if not await repository.delete_goal(session, user_id, goal_id):
            raise GoalNotFound
