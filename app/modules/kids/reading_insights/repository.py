"""독서 분석·플랜에 쓰는 자녀 정보와 최근 독서 기록(최대 30건).

회원·자녀 조건을 모두 넣는다. 이름은 읽지만 AI에 보내지 않는다(서비스가 답에서만 바꾼다).
"""

from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book
from app.modules.kids.models import Child, ReadBook

MAX_RECORDS = 30


@dataclass(frozen=True)
class ChildInfo:
    name: str | None
    nickname: str | None
    birthdate: date | None
    age_group: str | None


@dataclass(frozen=True)
class Record:
    read_date: datetime
    isbn13: str | None
    title: str | None  # 직접 입력 도서 제목(ISBN 도서는 None, 예스24로 채움)
    rating: int | None
    difficulty: str | None
    observation: Any


async def get_child(session: AsyncSession, user_id: UUID, child_id: int) -> ChildInfo | None:
    stmt = select(Child.name, Child.nickname, Child.birthdate, Child.age_group).where(
        Child.id == child_id, Child.parent_id == user_id
    )
    row = (await session.execute(stmt)).first()
    return ChildInfo(*row) if row is not None else None


async def recent_records(session: AsyncSession, user_id: UUID, child_id: int) -> list[Record]:
    """최근 기록부터 최대 30건. 챌린지(책 없는 기록)는 뺀다."""
    stmt = (
        select(
            ReadBook.read_date,
            Book.isbn13,
            Book.title,
            ReadBook.rating,
            ReadBook.difficulty_rating,
            ReadBook.observation_data,
        )
        .select_from(ReadBook)
        .join(Book, Book.id == ReadBook.book_id)
        .where(ReadBook.user_id == user_id, ReadBook.child_id == child_id)
        .order_by(ReadBook.read_date.desc(), ReadBook.id.desc())
        .limit(MAX_RECORDS)
    )
    return [Record(*row) for row in await session.execute(stmt)]
