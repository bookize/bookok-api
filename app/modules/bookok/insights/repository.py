"""AI 인사이트가 읽는 최근 독서 기록. 회원 조건(`user_id`)을 직접 넣는다(RLS는 두 번째 방어선).

분야와 평점만 읽는다. 제목은 DB에 없고, 후기는 회원의 사적인 글이라 외부 AI에 보내지 않는다.
"""

from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book
from app.modules.bookok.models import ReadingRecord

MAX_RECORDS = 30


@dataclass(frozen=True)
class RecentRecord:
    category: str  # 기록의 직접 지정을 우선하고 없으면 책의 카테고리(통계와 같다)
    rating: float


async def recent_records(session: AsyncSession, user_id: UUID) -> list[RecentRecord]:
    stmt = (
        select(
            func.coalesce(ReadingRecord.category_override, Book.category_code), ReadingRecord.rating
        )
        .select_from(ReadingRecord)
        .join(Book, Book.id == ReadingRecord.book_id)
        .where(ReadingRecord.user_id == user_id)
        .order_by(ReadingRecord.read_date.desc(), ReadingRecord.id.desc())
        .limit(MAX_RECORDS)
    )
    return [RecentRecord(*row) for row in await session.execute(stmt)]
