"""통계가 읽는 독서 기록. 모든 쿼리에 회원 조건(`user_id`)을 직접 넣는다(RLS는 두 번째 방어선).

통계에는 날짜·평점·카테고리만 필요하다. 카테고리는 기록의 직접 지정을 우선하고 없으면 책의
카테고리다. 제목·쪽수 같은 예스24 정보는 쓰지 않아 외부 호출이 없다.
"""

from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book
from app.modules.bookok.models import ReadingRecord

from .schemas import StatRecord


async def list_stat_records(session: AsyncSession, user_id: UUID) -> list[StatRecord]:
    """내 기록 전체. 연도 목록(`availableYears`)이 기간과 무관해서 기간으로 거르지 않는다."""
    stmt = (
        select(
            ReadingRecord.read_date,
            ReadingRecord.rating,
            func.coalesce(ReadingRecord.category_override, Book.category_code).label("category"),
        )
        .select_from(ReadingRecord)
        .join(Book, Book.id == ReadingRecord.book_id)
        .where(ReadingRecord.user_id == user_id)
    )
    return [
        StatRecord(read_date=r.read_date, rating=r.rating, category=r.category)
        for r in await session.execute(stmt)
    ]
