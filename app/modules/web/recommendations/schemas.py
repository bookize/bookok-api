"""추천 기능의 계약. 내부 타입은 snake_case, API 스키마만 CamelModel.

필드나 시그니처를 바꾸려면 BE 3명이 합의한다(docs/05-roles.md).
"""

from typing import Annotated, Literal
from uuid import UUID

from pydantic import BaseModel, Field, StringConstraints, field_validator

from app.core.schema import CamelModel

CONCERN_MAX_CHARS = 500

AgeGroup = Literal["8", "14", "20", "30", "40", "50", "60"]  # 정보나루 연령 코드
Kdc = Literal["0", "1", "2", "3", "4", "5", "6", "7", "8", "9"]  # KDC 대주제
PageRange = Literal["0-200", "201-350", "351+", "any"]


# ---- 내부 타입 (단계 함수 사이의 계약) ----


class Candidate(BaseModel):
    """정보나루 loanItemSrch doc 1건."""

    isbn13: str
    title: str  # bookname
    authors: str
    vol: str | None = None  # 권차, 시리즈가 아니면 None
    class_no: str | None = None  # KDC, 빈 값 있음
    addition_symbol: str | None = None  # ISBN 부가기호(첫 자리 5·6·7 = 학습참고서·아동)
    loan_count: int
    ranking: int  # 동순위 있음


class CandidateResult(BaseModel):
    """fetch_candidates 결과. 일부 분야만 실패하면 남은 분야로 채우고 실패한 분야를 적는다."""

    candidates: list[Candidate]
    failed_kdc: list[str] = Field(default_factory=list)


class Book(BaseModel):
    """예스24 itemDetail(detail=Y) 1건 + 대출 정보."""

    isbn13: str
    title: str
    author: str
    publisher: str
    cover_url: str  # cover (정보나루 bookImageURL은 쓰지 않음)
    buy_url: str  # link
    intro: str | None = None  # contentDetail.bookIntroduction
    toc: str | None = None  # contentDetail.tableOfContents
    pages: int | None = None  # detail=Y에서만 옴
    loan_count: int  # Candidate에서 이어받음(대출순 대체용)


class Pick(BaseModel):
    book: Book
    score: float | None = None  # 대출순 대체면 None


class Reason(BaseModel):
    isbn13: str
    text: str
    type: Literal["llm", "template"]


class RunMeta(BaseModel):
    """recommendation_request 행에 남기는 실행 정보."""

    selection: Literal["embedding", "llm_rerank", "loan_order"] | None
    embedding_model: str | None = None
    llm_model: str | None = None
    latency_ms: int
    degraded: list[str] = Field(default_factory=list)


# ---- API 스키마 (docs/03-api-spec.md) ----


class RecommendRequest(CamelModel):
    """추천 조건. 연령·분야·분량으로 후보를 고르고, 고민으로 순위와 추천 이유를 만든다."""

    age_group: AgeGroup = Field(
        description=(
            "정보나루 연령 코드: `8`(초등) / `14`(청소년) / "
            "`20` / `30` / `40` / `50` / `60`(60세 이상)"
        ),
        examples=["30"],
    )
    kdc: list[Kdc] = Field(
        min_length=1,
        max_length=3,
        description=(
            "KDC 대주제 코드 1~3개, 중복 없이. "
            "`0` 총류, `1` 철학, `2` 종교, `3` 사회과학, `4` 자연과학, `5` 기술과학, "
            "`6` 예술, `7` 언어, `8` 문학, `9` 역사"
        ),
        examples=[["1", "8"]],
    )
    page_range: PageRange = Field(
        description=(
            "분량: `0-200`(200쪽 이하) / `201-350` / `351+`(351쪽 이상) / `any`(상관없음). "
            "쪽수 정보가 없는 책은 `any`일 때만 포함"
        ),
        examples=["201-350"],
    )
    concern: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=CONCERN_MAX_CHARS),
        Field(
            description=(
                "사용자의 고민(자유 입력). 앞뒤 공백을 지운 뒤 빈 문자열이거나 500자를 넘으면 400. "
                "책 순위(임베딩 유사도)와 추천 이유(LLM)에 쓴다"
            ),
            examples=["이직을 고민 중인데 용기가 나지 않아요"],
        ),
    ]

    @field_validator("kdc")
    @classmethod
    def unique_kdc(cls, v: list[str]) -> list[str]:
        if len(set(v)) != len(v):
            raise ValueError("kdc must be unique")
        return v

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
            "`template`: 임베딩 장애·유사도 미달·LLM 장애·생성 결과 검사 실패 시 정해진 문장"
        ),
        examples=["llm"],
    )
    buy_url: str = Field(description="예스24 상품 상세 링크. 출처(예스24) 표기와 함께 표시")


class RelaxSuggestion(CamelModel):
    """결과가 3권 미만일 때 조건을 넓히자는 제안."""

    field: str = Field(description="넓힐 요청 필드 이름", examples=["pageRange"])
    value: str = Field(description="바꿀 값", examples=["any"])
    extra_count: int = Field(description="그렇게 바꾸면 늘어나는 권수", examples=[4])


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
            "`true`: 고민과의 유사도로 고름 / "
            "`false`: 임베딩 장애로 대출 많은 순 3권(화면에 '고민이 반영되지 않았음'을 알림)"
        )
    )
    items: list[RecommendItem] = Field(
        description="추천 책 0~3권, 순위 순. 조건에 맞는 책이 부족하면 3권 미만"
    )
    relax_suggestions: list[RelaxSuggestion] = Field(
        default_factory=list,
        description=(
            "결과가 3권 미만일 때 넓힐 조건 제안, 아니면 빈 배열. "
            "**아직 구현 전이라 현재는 항상 빈 배열**"
        ),
    )
