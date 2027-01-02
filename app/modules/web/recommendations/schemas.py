"""추천 기능의 계약. 내부 타입은 snake_case, API 스키마만 CamelModel.

필드나 시그니처를 바꾸려면 BE 3명이 합의한다(CLAUDE.md '계약').
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.core.schema import CamelModel

CONCERN_MAX_CHARS = 500

Selection = Literal["llm_rerank", "search_order"]


# ---- 내부 타입 (단계 함수 사이의 계약) ----


class Book(BaseModel):
    """예스24 검색(itemList, detail=Y) 결과 1건. 후보 순서는 검색 순서를 따른다."""

    isbn13: str
    title: str
    author: str
    publisher: str
    cover_url: str  # cover (정보나루 bookImageURL은 쓰지 않음)
    buy_url: str  # link
    intro: str | None = None  # contentDetail.bookIntroduction
    toc: str | None = None  # contentDetail.tableOfContents
    pages: int | None = None  # detail=Y에서만 옴


class Pick(BaseModel):
    book: Book
    score: float | None = None  # 검색순 대체면 None


class Reason(BaseModel):
    isbn13: str
    text: str
    type: Literal["llm", "template"]


class RunMeta(BaseModel):
    """recommendation_request 행에 남기는 실행 정보."""

    selection: Selection | None
    llm_model: str | None = None
    latency_ms: int
    degraded: list[str] = Field(default_factory=list)


# ---- API 스키마 ----


class RecommendRequest(CamelModel):
    """추천 조건은 고민 하나다. 고민에서 뽑은 검색어로 예스24 후보를 찾고 고민으로 3권을 고른다.

    예전 요청의 `ageGroup`·`kdc`·`pageRange`는 받아도 무시한다(전환기 호환).
    """

    concern: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=CONCERN_MAX_CHARS),
        Field(
            description=(
                "사용자의 고민(자유 입력). 앞뒤 공백을 지운 뒤 빈 문자열이거나 500자를 넘으면 400. "
                "검색어 추출, 책 재순위, 추천 이유(LLM)에 쓴다"
            ),
            examples=["이직을 고민 중인데 용기가 나지 않아요"],
        ),
    ]

    @field_validator("concern")
    @classmethod
    def concern_not_blank(cls, v: str) -> str:
        # strip_whitespace(Unicode White_Space)가 못 지우는 U+001C~U+001F 등도
        # rank의 정규화(re `\s`, str.isspace 기준)와 같은 기준으로 빈 값 판정한다.
        if not v.strip():
            raise ValueError("concern must not be blank")
        return v


class RecommendItem(CamelModel):
    """추천 책 1권."""

    isbn: str = Field(
        description=(
            "ISBN-13. 피드백·클릭과 소장 도서관 조회(`/api/v1/books/{isbn}/libraries`)에 쓴다"
        ),
        examples=["9791162544327"],
    )
    title: str = Field(description="제목(예스24)")
    author: str = Field(description="저자(예스24)")
    cover_url: str = Field(description="표지 이미지 URL(예스24)")
    pages: int | None = Field(description="쪽수. 예스24에 정보가 없으면 `null`", examples=[248])
    reason: str = Field(description="이 책을 추천하는 이유(1~2문장)")
    reason_type: Literal["llm", "template"] = Field(
        description=(
            "`llm`: 고민을 반영해 LLM이 생성 / "
            "`template`: 재순위 장애·적합도 미달·LLM 장애·생성 결과 검사 실패 시 정해진 문장"
        ),
        examples=["llm"],
    )
    buy_url: str = Field(
        description="예스24 구매 링크(애드온 제휴, 없으면 일반 링크). 출처(예스24) 표기와 함께 표시"
    )


class RecommendResponse(CamelModel):
    """추천 결과."""

    request_id: UUID = Field(
        description=(
            "추천 요청 ID. "
            "피드백(`/api/v1/recommendations/{request_id}/feedback`)·"
            "클릭(`/api/v1/recommendations/{request_id}/clicks`)에 그대로 보낸다"
        )
    )
    concern_applied: bool = Field(
        description=(
            "`true`: LLM이 고민과의 적합도로 고름 / "
            "`false`: 재순위 장애로 검색 결과 순 3권(화면에 '고민이 반영되지 않았음'을 알림)"
        )
    )
    items: list[RecommendItem] = Field(
        description="추천 책 0~3권, 순위 순. 검색 결과가 부족하면 3권 미만"
    )
