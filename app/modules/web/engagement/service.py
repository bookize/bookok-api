"""피드백·클릭·프로필 저장 규칙: 있는 추천·책에만 받고, 피드백은 책당·프로필은 추천당 1회."""

from uuid import UUID

from sqlalchemy.exc import IntegrityError

from app.modules.web import db

from . import repository
from .schemas import AgeGroup, ClickTarget, Gender, Vote

UNIQUE_VIOLATION = "23505"  # Postgres SQLSTATE
CHILD_AGE_GROUP: AgeGroup = "8"  # 초등(만 14세 미만)


class NotFound(Exception):
    """그 추천이 없거나, 그 추천에 그 책이 없었다."""


class AlreadySubmitted(Exception):
    """같은 책에 이미 피드백을, 또는 같은 추천에 이미 프로필을 보냈다."""


async def submit_feedback(request_id: UUID, isbn: str, vote: Vote) -> None:
    try:
        async with db.transaction() as session:
            if not await repository.item_exists(session, request_id, isbn):
                raise NotFound
            await repository.add_feedback(session, request_id, isbn, vote)
    except IntegrityError as exc:
        # 중복(PK)만 409다. FK·CHECK 위반은 다른 원인이라 그대로 올려 원인을 숨기지 않는다.
        if _is_duplicate(exc):
            raise AlreadySubmitted from exc
        raise


def _is_duplicate(exc: IntegrityError) -> bool:
    """유니크·PK 위반인지. Postgres(asyncpg)는 sqlstate 23505, SQLite는 메시지로 구분한다."""
    orig = exc.orig
    if getattr(orig, "sqlstate", None) == UNIQUE_VIOLATION:
        return True
    return "unique constraint failed" in str(orig).lower()


async def record_click(request_id: UUID, isbn: str, target: ClickTarget) -> None:
    async with db.transaction() as session:
        if not await repository.item_exists(session, request_id, isbn):
            raise NotFound
        await repository.add_click(session, request_id, isbn, target)


async def submit_profile(
    request_id: UUID, gender: Gender, age_group: AgeGroup, email: str | None
) -> None:
    """프로필을 저장한다. 초등이면 고민 원문·LLM 이유를 함께 지우고 이메일은 저장하지 않는다.

    만 14세 미만의 개인정보는 법정대리인 동의가 필요한데 웹에는 동의 절차가 없다(#130).
    """
    is_child = age_group == CHILD_AGE_GROUP
    try:
        async with db.transaction() as session:
            if not await repository.request_exists(session, request_id):
                raise NotFound
            await repository.add_profile(
                session, request_id, gender, age_group, None if is_child else email
            )
            if is_child:
                await repository.delete_concern_texts(session, request_id)
    except IntegrityError as exc:
        if _is_duplicate(exc):
            raise AlreadySubmitted from exc
        raise
