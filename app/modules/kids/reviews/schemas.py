"""서평 API 스키마(/api/v1/kids/books/{isbn13}/reviews).

서평은 책별로 모든 회원에게 공개된다(옛 앱과 같다). 작성자는 닉네임만 보인다. 회원당 같은 책에
한 편이다(#50 결정). 서평 본문은 로그에 남기지 않는다.
"""

from datetime import datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import BeforeValidator, Field, StringConstraints

from app.core.schema import CamelModel

LIST_DEFAULT_LIMIT = 20
LIST_MAX_LIMIT = 50
REVIEW_MAX_LENGTH = 1000


def _strict_int(value: Any) -> Any:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("정수여야 합니다.")
    return value


class CreateReviewRequest(CamelModel):
    """평점과 본문 모두 필요하다(옛 앱과 같다)."""

    rating: Annotated[int, BeforeValidator(_strict_int), Field(ge=1, le=5)]
    review_text: Annotated[
        str, StringConstraints(strip_whitespace=True, min_length=1, max_length=REVIEW_MAX_LENGTH)
    ]


class ListReviewsQuery(CamelModel):
    limit: int = Field(LIST_DEFAULT_LIMIT, ge=1, le=LIST_MAX_LIMIT)
    cursor: str | None = None


class ReviewItem(CamelModel):
    id: UUID
    rating: int | None
    review_text: str | None
    nickname: str | None
    """작성자 닉네임. 없으면 null(앱이 "사용자"로 보여 준다)"""
    created_at: datetime
    is_mine: bool


class RatingCount(CamelModel):
    rating: int
    count: int


class ReviewListResponse(CamelModel):
    """`averageRating`·`totalCount`·`ratingCounts`는 이 책의 서평 전체 기준이다(페이지와 무관)."""

    average_rating: float | None
    total_count: int
    rating_counts: list[RatingCount]
    """5점부터 1점까지 5개"""
    items: list[ReviewItem]
    next_cursor: str | None
