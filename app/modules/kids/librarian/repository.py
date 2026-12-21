"""고민 상담에 쓰는 자녀 프로필: 나이, 기록 수, 최근 읽은 책(최대 5권).

회원·자녀 조건을 모두 넣는다. 이름은 읽지만 LLM에 보내지 않는다(서비스가 답에서만 바꾼다).
책은 ISBN(제목은 예스24에서), 직접 입력 도서 제목, 챌린지 제목만 읽는다.
"""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book
from app.modules.kids.models import Child, ReadBook

RECENT_BOOKS = 5


@dataclass(frozen=True)
class RecentBook:
    isbn13: str | None
    title: str | None  # 직접 입력 도서 제목이나 챌린지 제목. ISBN 도서는 None(예스24로 채움)


@dataclass(frozen=True)
class ChildProfile:
    name: str | None
    nickname: str | None
    birthdate: date | None
    age_group: str | None
    total_books: int
    recent: list[RecentBook]


async def child_profile(session: AsyncSession, user_id: UUID, child_id: int) -> ChildProfile | None:
    stmt = select(Child.name, Child.nickname, Child.birthdate, Child.age_group).where(
        Child.id == child_id, Child.parent_id == user_id
    )
    child = (await session.execute(stmt)).first()
    if child is None:
        return None
    mine = (ReadBook.user_id == user_id, ReadBook.child_id == child_id)
    total = (await session.execute(select(func.count()).where(*mine))).scalar_one()
    recent_stmt = (
        select(Book.isbn13, Book.title, ReadBook.observation_data)
        .select_from(ReadBook)
        .outerjoin(Book, Book.id == ReadBook.book_id)
        .where(*mine)
        .order_by(ReadBook.read_date.desc(), ReadBook.id.desc())
        .limit(RECENT_BOOKS)
    )
    recent = []
    for isbn13, title, observation in await session.execute(recent_stmt):
        if isbn13:
            recent.append(RecentBook(isbn13, None))
            continue
        challenge = observation.get("book_title") if isinstance(observation, dict) else None
        text = title or (challenge if isinstance(challenge, str) else None)
        if text:
            recent.append(RecentBook(None, text))
    return ChildProfile(child.name, child.nickname, child.birthdate, child.age_group, total, recent)
