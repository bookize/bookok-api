"""AI 사서가 대화 맥락으로 쓰는 독서 기록 요약.

모든 쿼리에 회원 조건(`user_id`)을 직접 넣는다. RLS는 두 번째 방어선이다(docs/09-shared-backend.md
3장). 기록은 `bookok/models.py`의 테이블을 읽고 다른 하위 기능을 import하지 않는다.
요약에는 개수·평점·분야만 담고 제목과 후기는 읽지 않는다(후기는 회원의 사적인 글이고
제목은 DB에 없다). 회원 id와 요약 내용은 로그에 남기지 않는다.
"""

from dataclasses import dataclass
from datetime import date
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.books import Book
from app.core.categories import CATEGORIES
from app.modules.bookok.models import ReadingRecord

TOP_CATEGORIES = 3
_CATEGORY_ORDER = {c.code: i for i, c in enumerate(CATEGORIES)}


def _avg_rating(rating_sum: float, n: int) -> float:
    """소수 1자리 평균(0.05 이상 올림).

    통계(`GET /api/v1/reading-records/stats`)와 같은 반올림이라 앱의 통계 화면과 숫자가 다르지
    않다. 0.5 단위 평점의 합의 2배는 정수라 부동소수 오차 없이 계산한다.
    """
    doubled = round(rating_sum * 2)
    return ((10 * doubled + n) // (2 * n)) / 10


@dataclass(frozen=True)
class CategoryTally:
    code: str
    count: int
    avg_rating: float


@dataclass(frozen=True)
class ReadingSummary:
    total: int
    this_year: int
    avg_rating: float | None
    top_categories: list[CategoryTally]


async def reading_summary(session: AsyncSession, user_id: UUID, year: int) -> ReadingSummary:
    """내 기록의 전체·올해 건수, 평균 평점, 많이 읽은 분야 상위 3개.

    분야는 기록에서 직접 지정한 값을 우선하고 없으면 책의 카테고리다(통계와 같은 기준).
    """
    category = func.coalesce(ReadingRecord.category_override, Book.category_code)
    by_category = (
        select(
            category.label("category"),
            func.count().label("n"),
            func.sum(ReadingRecord.rating).label("rating_sum"),
        )
        .select_from(ReadingRecord)
        .join(Book, Book.id == ReadingRecord.book_id)
        .where(ReadingRecord.user_id == user_id)
        .group_by(category)
    )
    rows = [(r.category, r.n, float(r.rating_sum)) for r in await session.execute(by_category)]
    total = sum(n for _, n, _ in rows)

    this_year_stmt = select(func.count()).where(
        ReadingRecord.user_id == user_id,
        ReadingRecord.read_date >= date(year, 1, 1),
        ReadingRecord.read_date < date(year + 1, 1, 1),
    )
    this_year = (await session.execute(this_year_stmt)).scalar_one()

    ranked = sorted(rows, key=lambda r: (-r[1], _CATEGORY_ORDER.get(r[0], len(_CATEGORY_ORDER))))
    return ReadingSummary(
        total=total,
        this_year=this_year,
        avg_rating=_avg_rating(sum(s for _, _, s in rows), total) if total else None,
        top_categories=[
            CategoryTally(code=code, count=n, avg_rating=_avg_rating(rating_sum, n))
            for code, n, rating_sum in ranked[:TOP_CATEGORIES]
        ],
    )
