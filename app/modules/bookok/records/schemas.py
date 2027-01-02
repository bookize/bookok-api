"""독서 기록 요청 계약과 입력 검증 (성인 앱 Hono의 `packages/shared`의 records·record-api 이전).

내부 타입은 snake_case, API 스키마는 CamelModel. 요청(입력)과 응답이 모두 여기 있다.
기록에는 검색해서 고른 책(ISBN)과 직접 입력한 책(`CreateManualBookRequest`)이 쓰인다.
응답의 책 정보(`RecordBook`)는 예스24 데이터를 DB에 저장하지 않는 설계(#47)에 따라 ISBN 도서는
응답을 만들 때 예스24에서 채우고(service.py), 조회에 실패하면 `title` 등이 null이다.
"""

from datetime import date, datetime
from typing import Annotated, Any
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from app.core.categories import CATEGORY_CODES, DEFAULT_CATEGORY
from app.core.dates import today_kst
from app.core.schema import CamelModel

REVIEW_MAX_LENGTH = 2000
# 한 번에 받는 기록 수. ISBN 도서마다 예스24를 조회하므로(초당 10회) 최대를 50으로 막는다(#56 결정)
LIST_DEFAULT_LIMIT = 30
LIST_MAX_LIMIT = 50
# 내 직접 입력 도서 목록은 페이지 없이 최신순 이만큼만 준다(#72 결정). 늘어나면 커서 방식으로 바꾼다
MANUAL_BOOK_LIST_MAX = 100
TITLE_MAX_LENGTH = 300  # books.title의 CHECK(app/core/books.py)와 같다
AUTHOR_MAX_LENGTH = 100
AUTHORS_MAX_COUNT = 10
_ISBN13 = r"^\d{13}$"
_CATEGORY_ENUM: list[JsonValue] = [*sorted(CATEGORY_CODES)]


def _strict_iso_date(value: Any) -> Any:
    """YYYY-MM-DD 문자열만 받는다(pydantic 기본은 타임스탬프 숫자 등도 날짜로 받는다)."""
    if not (isinstance(value, str) and len(value) == 10 and value[4] == value[7] == "-"):
        raise ValueError("날짜 형식이 올바르지 않습니다.")
    return value


def _not_future(value: date) -> date:
    if value > today_kst():
        raise ValueError("미래 날짜는 기록할 수 없습니다.")
    return value


def _number_only(value: Any) -> Any:
    """숫자만 받는다. 문자열 '4'나 true는 거부한다(zod의 number와 같다)."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise ValueError("평점은 숫자여야 합니다.")
    return value


def _clean_review(value: Any) -> Any:
    """앞뒤 공백을 자르고, 비면 None(후기 없음)."""
    if value is None:
        return None
    if not isinstance(value, str):
        raise ValueError("후기는 문자열이어야 합니다.")
    return value.strip() or None


def _strip(value: Any) -> Any:
    """문자열이면 앞뒤 공백을 자른다. 문자열이 아니면 그대로 두어 타입 검증이 거부한다."""
    return value.strip() if isinstance(value, str) else value


def _empty_list_as_none(value: Any) -> Any:
    """저자 없음은 null, 생략, 빈 목록 모두 같다. DB에는 null로 저장한다(빈 배열은 쓰지 않는다)."""
    return None if value == [] else value


def _default_category(value: Any) -> Any:
    """고르지 않았다(null)면 기타. 생략하면 필드 기본값이 같은 값이다."""
    return DEFAULT_CATEGORY if value is None else value


def _known_category(value: str) -> str:
    if value not in CATEGORY_CODES:
        raise ValueError("알 수 없는 카테고리입니다.")
    return value


ReadDate = Annotated[
    date,
    BeforeValidator(_strict_iso_date),
    AfterValidator(_not_future),
    Field(description="읽은 날짜(KST) YYYY-MM-DD. 오늘 이후는 불가", examples=["2026-12-01"]),
]
Rating = Annotated[
    float,
    BeforeValidator(_number_only),
    Field(ge=0.5, le=5, multiple_of=0.5, description="평점 0.5~5.0, 0.5 단위", examples=[4.5]),
]
Review = Annotated[
    Annotated[str, Field(max_length=REVIEW_MAX_LENGTH)] | None,
    BeforeValidator(_clean_review),
    Field(description="후기(최대 2000자). 공백뿐이면 없는 것으로 본다"),
]
CategoryCode = Annotated[
    str,
    AfterValidator(_known_category),
    Field(
        description="표준 카테고리 코드(`GET /api/v1/categories`)",
        json_schema_extra={"enum": _CATEGORY_ENUM},
    ),
]
Isbn13 = Annotated[str, Field(pattern=_ISBN13, description="ISBN-13(숫자 13자리)")]
Title = Annotated[
    str,
    BeforeValidator(_strip),
    Field(
        min_length=1,
        max_length=TITLE_MAX_LENGTH,
        description="제목(앞뒤 공백 제거 후 1~300자)",
        examples=["우리 동네 그림책"],
    ),
]
Author = Annotated[
    str,
    BeforeValidator(_strip),
    Field(min_length=1, max_length=AUTHOR_MAX_LENGTH, examples=["홍길동"]),
]
Authors = Annotated[
    Annotated[list[Author], Field(max_length=AUTHORS_MAX_COUNT)] | None,
    BeforeValidator(_empty_list_as_none),
    Field(description="저자 이름 목록(최대 10명, 이름마다 1~100자). 없으면 생략·null·빈 목록"),
]
ManualCategory = Annotated[
    CategoryCode,
    BeforeValidator(_default_category),
    Field(description="표준 카테고리 코드. 고르지 않으면(생략·null) 기타(ETC)"),
]


class CreateRecordRequest(CamelModel):
    """POST 본문. 책은 `isbn13`(검색해서 고른 책) 또는 `bookId`(직접 입력한 책) 중 하나로 지정한다.

    둘 다 보내거나 둘 다 빠지면 400이다(#56 결정). `bookId`는 직접 입력 도서 등록 응답의 id이고,
    다른 회원이 만든 직접 입력 도서나 없는 id는 400이다.
    """

    isbn13: Isbn13 | None = None
    book_id: UUID | None = Field(default=None, description="직접 입력 도서의 id")
    read_date: ReadDate
    rating: Rating
    review: Review = None
    category_override: CategoryCode | None = Field(
        default=None, description="이 기록의 카테고리를 책 기본값 대신 직접 지정"
    )

    @model_validator(mode="after")
    def _exactly_one_book(self) -> "CreateRecordRequest":
        if (self.isbn13 is None) == (self.book_id is None):
            raise ValueError("isbn13 또는 bookId 중 하나만 보내야 합니다.")
        return self


class CreateManualBookRequest(CamelModel):
    """직접 입력 도서 등록 본문. 검색에 없는 책(ISBN 없는 책)을 회원이 직접 만든다.

    만든 회원만 볼 수 있고 탈퇴하면 함께 지워진다. 쪽수·표지는 받지
    않는다(보내도 무시한다). 같은 제목·저자로 다시 등록해도 막지 않고 새 도서가 생긴다(#56 결정).
    """

    title: Title
    authors: Authors = None
    category: ManualCategory = DEFAULT_CATEGORY


class UpdateManualBookRequest(CamelModel):
    """직접 입력 도서 PATCH 본문. 보낸 필드만 바꾼다.

    `title`·`category`는 비울 수 없다(null이면 400). `authors`는 null 또는 빈 목록으로 지운다.
    바꿀 내용이 하나도 없으면 400이다. 이미 기록에 쓰인 도서도 고칠 수 있고, 기록 목록의 책 정보와
    (직접 지정이 없는 기록의) 통계 카테고리에 바로 반영된다(#72 결정).
    """

    title: Title | None = None
    authors: Authors = None
    category: CategoryCode | None = None

    @field_validator("title", "category", mode="after")
    @classmethod
    def _not_clearable(cls, value: object) -> object:
        # 필드가 아예 없으면 검증이 돌지 않는다. 여기까지 왔는데 None이면 null을 보낸 것이다.
        if value is None:
            raise ValueError("이 값은 비울 수 없습니다.")
        return value

    @model_validator(mode="after")
    def _has_changes(self) -> "UpdateManualBookRequest":
        if not self.model_fields_set:
            raise ValueError("수정할 내용이 없습니다.")
        return self

    def changes(self) -> dict[str, Any]:
        """보낸 필드만 DB 컬럼 이름으로. `authors`가 None이면 지우라는 뜻이다."""
        values = {name: getattr(self, name) for name in self.model_fields_set}
        if "category" in values:
            values["category_code"] = values.pop("category")
        return values


class UpdateRecordRequest(CamelModel):
    """PATCH 본문. 보낸 필드만 바꾼다.

    `review`는 null 또는 공백뿐인 문자열로, `categoryOverride`는 null로 지울 수 있다.
    `readDate`·`rating`은 지울 수 없다. 바꿀 내용이 하나도 없으면 400이다.
    """

    read_date: ReadDate | None = None
    rating: Rating | None = None
    review: Review = None
    category_override: CategoryCode | None = None

    @field_validator("read_date", "rating", mode="after")
    @classmethod
    def _not_clearable(cls, value: object) -> object:
        # 필드가 아예 없으면 검증이 돌지 않는다. 여기까지 왔는데 None이면 null을 보낸 것이다.
        if value is None:
            raise ValueError("이 값은 비울 수 없습니다.")
        return value

    @model_validator(mode="after")
    def _has_changes(self) -> "UpdateRecordRequest":
        if not self.model_fields_set:
            raise ValueError("수정할 내용이 없습니다.")
        return self

    def changes(self) -> dict[str, Any]:
        """보낸 필드만 snake_case로. 값이 None이면 그 필드를 지우라는 뜻이다."""
        return {name: getattr(self, name) for name in self.model_fields_set}


class ListRecordsQuery(BaseModel):
    """GET 목록 쿼리. year·month로 기간, category·isbn13으로 필터(AND). 커서는 불투명 문자열."""

    year: Annotated[int, Field(ge=1900, le=2100)] | None = None
    month: Annotated[int, Field(ge=1, le=12)] | None = None
    category: CategoryCode | None = None
    isbn13: Isbn13 | None = None
    limit: Annotated[int, Field(ge=1, le=LIST_MAX_LIMIT)] = LIST_DEFAULT_LIMIT
    cursor: Annotated[str, Field(max_length=100)] | None = None

    @model_validator(mode="after")
    def _month_needs_year(self) -> "ListRecordsQuery":
        if self.month is not None and self.year is None:
            raise ValueError("월을 지정하려면 연도도 함께 지정해주세요.")
        return self


class CalendarQuery(BaseModel):
    """GET 캘린더 쿼리. 한 달 단위라 연도와 월이 모두 필요하다."""

    year: Annotated[int, Field(ge=1900, le=2100)]
    month: Annotated[int, Field(ge=1, le=12)]


# ---- 응답 ----


class RecordBook(CamelModel):
    """기록에 딸린 책. ISBN 도서는 예스24에서 채우고, 직접 입력 도서는 저장된 값이다."""

    id: UUID = Field(description="북콕 도서 id(직접 입력 도서의 `bookId`와 같다)")
    isbn13: str | None = Field(description="ISBN 도서의 ISBN-13. 직접 입력 도서는 null")
    title: str | None = Field(
        description="제목. 예스24 조회에 실패한 ISBN 도서는 null(ISBN으로 나중에 다시 조회)"
    )
    authors: list[str] = Field(description="저자. 모르거나 조회에 실패하면 빈 목록")
    publisher: str | None = Field(description="출판사(예스24). 직접 입력 도서는 null")
    cover_url: str | None = Field(description="표지(예스24). 직접 입력 도서는 null")
    page_count: int | None = Field(description="쪽수(예스24). 모르거나 직접 입력 도서는 null")
    buy_url: str | None = Field(
        description="예스24 구매 링크(애드온 제휴, 없으면 일반 링크). 직접 입력 도서는 null"
    )


class RecordItem(CamelModel):
    id: UUID
    read_date: date = Field(description="읽은 날짜(KST) YYYY-MM-DD", examples=["2026-12-01"])
    rating: float = Field(description="평점 0.5~5.0, 0.5 단위")
    review: str | None
    category: CategoryCode = Field(
        description="이 기록의 카테고리. `categoryOverride`가 있으면 그 값, 없으면 책의 카테고리"
    )
    category_override: CategoryCode | None = Field(description="직접 지정한 카테고리")
    created_at: datetime
    book: RecordBook


class RecordListResponse(CamelModel):
    items: list[RecordItem]
    next_cursor: str | None = Field(description="다음 페이지 커서. 마지막 페이지면 null")


class ReadingCalendarItem(CamelModel):
    record_id: UUID
    book_id: UUID
    isbn13: str | None = Field(description="직접 입력 도서는 null")
    title: str | None = Field(description="예스24에서 가져오지 못한 ISBN 도서는 null")
    cover_url: str | None = Field(
        description="표지(예스24). 직접 입력 도서이거나 가져오지 못하면 null"
    )
    rating: float = Field(description="평점 0.5~5.0, 0.5 단위")


class ReadingCalendarDay(CamelModel):
    date: date
    items: list[ReadingCalendarItem] = Field(description="그날 읽은 책(등록한 순서)")


class ReadingCalendarResponse(CamelModel):
    year: int
    month: int
    days: list[ReadingCalendarDay] = Field(description="기록이 있는 날만, 날짜 오름차순")


class ManualBookResponse(CamelModel):
    """직접 입력 도서(등록·목록·수정 응답). `id`를 기록 등록의 `bookId`로 쓴다."""

    id: UUID
    title: str
    authors: list[str]
    category: CategoryCode


class ManualBookListResponse(CamelModel):
    items: list[ManualBookResponse] = Field(
        description=f"내 직접 입력 도서. 최신순, 최대 {MANUAL_BOOK_LIST_MAX}권(페이지 없음). "
        "같은 제목·저자도 막지 않으므로 각각 별도 항목이다(`id`로 구분)"
    )
