"""자녀 독서 기록 API 스키마(/api/v1/kids/children/{childId}/read-books).

기록은 두 종류다.
- 책 기록: 검색해서 고른 책(`isbn13`)과 평점·난이도·읽은 시간·관찰 기록
- 오늘의 독서 챌린지: 책 없이 제목과 한 줄 감상만(`challenge`), 자녀마다 한국 날짜로 하루 한 번

관찰 기록은 키즈 앱의 연령별 관찰 문항 답(자유 글)이다. 아동 정보라 로그에 남기지 않는다.
예스24 제목·저자·표지는 저장하지 않으므로 요청에서도 받지 않는다(옛 앱의 `book_title` 등).
"""

from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import BeforeValidator, Field, StringConstraints, model_validator

from app.core.schema import CamelModel
from app.modules.kids.books import KidsBook

LIST_DEFAULT_LIMIT = 30
# ISBN 도서마다 예스24를 조회하므로(초당 10회) 성인 기록과 같이 50까지
LIST_MAX_LIMIT = 50
SUMMARY_DATE_DAYS = 90  # 요약의 readDates 기간(연속 독서일 계산용)

# 키즈 앱 ReadingAnalysis의 연령별 관찰 문항 id
OBSERVATION_KEYS = (
    "interest",
    "interaction",
    "decoding",
    "phonics",
    "fluency",
    "independence",
    "critical",
    "vocabulary",
    "advanced",
    "preference",
)
ObservationKey = Literal[
    "interest",
    "interaction",
    "decoding",
    "phonics",
    "fluency",
    "independence",
    "critical",
    "vocabulary",
    "advanced",
    "preference",
]
ObservationText = Annotated[str, StringConstraints(strip_whitespace=True, max_length=500)]
DifficultyRating = Literal["쉬움", "적당", "어려움"]
_ISBN13 = r"^\d{13}$"


def _strict_int(value: Any) -> Any:
    """정수만 받는다. 문자열 '4'나 true, 4.5는 거부한다."""
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("정수여야 합니다.")
    return value


def _blank_as_none(value: Any) -> Any:
    return value.strip() or None if isinstance(value, str) else value


StrictInt = Annotated[int, BeforeValidator(_strict_int)]


class Challenge(CamelModel):
    title: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=300)]
    review: Annotated[
        Annotated[str, StringConstraints(max_length=500)] | None,
        BeforeValidator(_blank_as_none),
    ] = None


class CreateReadBookRequest(CamelModel):
    """`isbn13`(책 기록)과 `challenge`(오늘의 챌린지) 중 하나만 보낸다.

    평점·난이도·읽은 시간·관찰 기록은 책 기록에만 쓴다. 읽은 시각은 서버가 정한다(지금).
    """

    isbn13: Annotated[str, StringConstraints(pattern=_ISBN13)] | None = None
    rating: Annotated[StrictInt, Field(ge=1, le=5)] | None = None
    difficulty_rating: DifficultyRating | None = None
    reading_time_minutes: Annotated[StrictInt, Field(ge=0, le=1440)] | None = None
    observation: dict[ObservationKey, ObservationText] | None = None
    challenge: Challenge | None = None

    @model_validator(mode="after")
    def one_kind(self) -> Self:
        if (self.isbn13 is None) == (self.challenge is None):
            raise ValueError("isbn13과 challenge 중 하나만 보낸다")
        book_fields = ("rating", "difficulty_rating", "reading_time_minutes", "observation")
        if self.challenge is not None and any(getattr(self, f) is not None for f in book_fields):
            raise ValueError("챌린지에는 평점·난이도·읽은 시간·관찰 기록을 보내지 않는다")
        return self

    def observation_values(self) -> dict[str, str] | None:
        """빈 답은 뺀다. 남는 답이 없으면 None."""
        kept: dict[str, str] = {k: v for k, v in (self.observation or {}).items() if v}
        return kept or None


class ListReadBooksQuery(CamelModel):
    limit: int = Field(LIST_DEFAULT_LIMIT, ge=1, le=LIST_MAX_LIMIT)
    cursor: str | None = None
    isbn13: Annotated[str, StringConstraints(pattern=_ISBN13)] | None = None
    """이 책을 읽었는지 확인할 때(책 상세 화면)"""


class ReadBookItem(CamelModel):
    id: UUID
    read_date: datetime
    rating: int | None
    difficulty_rating: str | None
    reading_time_minutes: int | None
    observation: dict[str, str]
    is_challenge: bool
    challenge_title: str | None
    challenge_review: str | None
    book: KidsBook | None
    """챌린지는 null"""


class ReadBookListResponse(CamelModel):
    items: list[ReadBookItem]
    next_cursor: str | None


class CategoryCount(CamelModel):
    category: str
    count: int


class ReadBookSummary(CamelModel):
    """홈 연속 독서일·배지, 솔루션 화면 통계, 서재 권수용 요약. DB만 읽는다(예스24 호출 없음)."""

    total_count: int
    this_month_count: int
    last_month_count: int
    category_counts: list[CategoryCount]
    """책 기록의 표준 카테고리별 권수, 많은 순(챌린지 제외)"""
    read_dates: list[date]
    """최근 90일 동안 기록이 있는 한국 날짜, 최신순"""
