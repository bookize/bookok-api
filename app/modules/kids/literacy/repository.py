"""문해력 진단 저장소(`kids.literacy_*`).

회원 데이터 쿼리에는 회원·자녀 조건을 모두 넣는다(RLS는 두 번째 방어선). 지문·문항은 콘텐츠라
검수된(`is_verified`) 문항과 쓰는(`is_active`) 지문만 읽는다. 정답은 이 모듈 밖으로 나가도 API
응답에는 채점 결과로만 실린다.
"""

from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select, tuple_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book
from app.modules.kids.models import (
    Child,
    LiteracyAssessment,
    LiteracyItemResponse,
    LiteracyPassage,
    LiteracyQuestion,
    LiteracyWordAnswer,
    ReadBook,
)

from .scoring import Question

RECENT_PASSAGES = 10  # 최근에 푼 지문은 다시 내지 않는다


class AlreadySubmitted(Exception):
    """이 세션은 이미 제출됐다. 409 already_submitted."""


@dataclass(frozen=True)
class ChildInfo:
    name: str | None
    nickname: str | None
    preferred_topics: list[str]


def _question(q: LiteracyQuestion) -> Question:
    options = q.options if isinstance(q.options, list) else []
    return Question(
        id=str(q.id),
        area=q.area,
        question=q.question,
        options=[str(o) for o in options],
        correct_answer=q.correct_answer,
        explanation=q.explanation,
        evidence=q.evidence or "",
        item_order=q.item_order,
        question_type=q.question_type,
    )


async def get_child(session: AsyncSession, user_id: UUID, child_id: int) -> ChildInfo | None:
    stmt = select(Child.name, Child.nickname, Child.preferred_topics).where(
        Child.id == child_id, Child.parent_id == user_id
    )
    row = (await session.execute(stmt)).first()
    if row is None:
        return None
    return ChildInfo(row.name, row.nickname, list(row.preferred_topics or []))


async def recent_passage_ids(session: AsyncSession, user_id: UUID, child_id: int) -> set[UUID]:
    stmt = (
        select(LiteracyAssessment.passage_id)
        .where(LiteracyAssessment.user_id == user_id, LiteracyAssessment.child_id == child_id)
        .order_by(LiteracyAssessment.created_at.desc())
        .limit(RECENT_PASSAGES)
    )
    return set((await session.execute(stmt)).scalars())


async def active_passages(session: AsyncSession, grade_level: int) -> list[LiteracyPassage]:
    stmt = select(LiteracyPassage).where(
        LiteracyPassage.grade_level == grade_level, LiteracyPassage.is_active.is_not(False)
    )
    return list((await session.execute(stmt)).scalars())


async def get_passage(session: AsyncSession, passage_id: UUID) -> LiteracyPassage | None:
    return await session.get(LiteracyPassage, passage_id)


async def passage_questions(session: AsyncSession, passage_id: UUID) -> list[Question]:
    stmt = select(LiteracyQuestion).where(
        LiteracyQuestion.passage_id == passage_id, LiteracyQuestion.is_verified.is_not(False)
    )
    return [_question(q) for q in (await session.execute(stmt)).scalars()]


async def word_pool(session: AsyncSession, grade_level: int) -> list[Question]:
    stmt = select(LiteracyQuestion).where(
        LiteracyQuestion.passage_id.is_(None),
        LiteracyQuestion.grade_level == grade_level,
        LiteracyQuestion.is_verified.is_not(False),
    )
    return [_question(q) for q in (await session.execute(stmt)).scalars()]


async def word_questions(session: AsyncSession, ids: list[UUID]) -> dict[str, Question]:
    if not ids:
        return {}
    stmt = select(LiteracyQuestion).where(
        LiteracyQuestion.id.in_(ids), LiteracyQuestion.passage_id.is_(None)
    )
    return {str(q.id): _question(q) for q in (await session.execute(stmt)).scalars()}


async def lock_word_answer(
    session: AsyncSession, nonce: UUID, question_id: UUID, selected: int
) -> int:
    """첫 답을 저장하고 돌려준다. 이미 답한 문항이면 저장된 첫 답을 돌려준다."""
    try:
        async with session.begin_nested():
            session.add(LiteracyWordAnswer(nonce=nonce, question_id=question_id, selected=selected))
            await session.flush()
    except IntegrityError:
        pass
    stmt = select(LiteracyWordAnswer.selected).where(
        LiteracyWordAnswer.nonce == nonce, LiteracyWordAnswer.question_id == question_id
    )
    return (await session.execute(stmt)).scalar_one()


async def locked_word_answers(session: AsyncSession, nonce: UUID) -> dict[str, int]:
    stmt = select(LiteracyWordAnswer.question_id, LiteracyWordAnswer.selected).where(
        LiteracyWordAnswer.nonce == nonce
    )
    return {str(qid): selected for qid, selected in (await session.execute(stmt)).all()}


async def is_submitted(session: AsyncSession, nonce: UUID) -> bool:
    stmt = select(LiteracyAssessment.id).where(LiteracyAssessment.session_nonce == nonce)
    return (await session.execute(stmt)).first() is not None


async def read_isbns(session: AsyncSession, user_id: UUID, child_id: int) -> set[str]:
    stmt = (
        select(Book.isbn13)
        .select_from(ReadBook)
        .join(Book, Book.id == ReadBook.book_id)
        .where(
            ReadBook.user_id == user_id,
            ReadBook.child_id == child_id,
            Book.isbn13.is_not(None),
        )
    )
    return {isbn for isbn in (await session.execute(stmt)).scalars() if isbn}


async def add_assessment(
    session: AsyncSession, values: dict[str, Any], item_logs: list[dict[str, Any]]
) -> None:
    """진단과 문항 응답 로그를 저장한다. 같은 세션이면 AlreadySubmitted."""
    try:
        async with session.begin_nested():
            session.add(LiteracyAssessment(**values))
            await session.flush()
    except IntegrityError:
        raise AlreadySubmitted from None
    session.add_all(LiteracyItemResponse(**log) for log in item_logs)
    await session.flush()


async def list_assessments(
    session: AsyncSession,
    user_id: UUID,
    child_id: int,
    *,
    limit: int,
    after: tuple[datetime, UUID] | None,
) -> tuple[list[LiteracyAssessment], bool]:
    stmt = select(LiteracyAssessment).where(
        LiteracyAssessment.user_id == user_id, LiteracyAssessment.child_id == child_id
    )
    if after is not None:
        key = tuple_(LiteracyAssessment.created_at, LiteracyAssessment.id)
        stmt = stmt.where(key < tuple_(*after))
    stmt = stmt.order_by(LiteracyAssessment.created_at.desc(), LiteracyAssessment.id.desc())
    rows = list((await session.execute(stmt.limit(limit + 1))).scalars())
    return rows[:limit], len(rows) > limit


async def passages_by_id(session: AsyncSession, ids: set[UUID]) -> dict[UUID, LiteracyPassage]:
    if not ids:
        return {}
    stmt = select(LiteracyPassage).where(LiteracyPassage.id.in_(ids))
    return {p.id: p for p in (await session.execute(stmt)).scalars()}
