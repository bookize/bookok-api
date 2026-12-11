"""독서 기록 요청 계약과 입력 검증 (성인 앱 Hono의 `packages/shared`의 records·record-api 이전).

내부 타입은 snake_case, API 스키마는 CamelModel. 이 파일은 요청(입력) 쪽만 다룬다.
응답(`RecordItem`)의 책 정보는 예스24 데이터를 DB에 저장하지 않는 설계(#47)가 정해진 뒤에 만든다.
"""

from datetime import date
from typing import Annotated, Any

from pydantic import (
    AfterValidator,
    BaseModel,
    BeforeValidator,
    Field,
    JsonValue,
    field_validator,
    model_validator,
)

from app.core.categories import CATEGORY_CODES
from app.core.dates import today_kst
from app.core.schema import CamelModel

REVIEW_MAX_LENGTH = 2000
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
        description="표준 카테고리 코드(`GET /api/categories`)",
        json_schema_extra={"enum": _CATEGORY_ENUM},
    ),
]
Isbn13 = Annotated[str, Field(pattern=_ISBN13, description="ISBN-13(숫자 13자리)")]


class CreateRecordRequest(CamelModel):
    """POST 본문. 책은 ISBN-13으로 지정한다."""

    isbn13: Isbn13
    read_date: ReadDate
    rating: Rating
    review: Review = None
    category_override: CategoryCode | None = Field(
        default=None, description="이 기록의 카테고리를 책 기본값 대신 직접 지정"
    )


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
    """GET 목록 쿼리. year·month로 기간, category로 필터. 커서는 불투명 문자열."""

    year: Annotated[int, Field(ge=1900, le=2100)] | None = None
    month: Annotated[int, Field(ge=1, le=12)] | None = None
    category: CategoryCode | None = None
    limit: Annotated[int, Field(ge=1, le=100)] = 30
    cursor: Annotated[str, Field(max_length=100)] | None = None

    @model_validator(mode="after")
    def _month_needs_year(self) -> "ListRecordsQuery":
        if self.month is not None and self.year is None:
            raise ValueError("월을 지정하려면 연도도 함께 지정해주세요.")
        return self
