"""도서 검색·상세·홈 목록 계약 (성인 앱 Hono의 `packages/shared/src/books.ts` 이전).

예스24 데이터는 DB에 저장하지 않고 응답으로만 내린다. 내부 변환 결과(BookSummary)는
API 스키마와 같은 모양이라 CamelModel 하나로 쓴다.
"""

from typing import Literal

from pydantic import Field

from app.core.schema import CamelModel


class BookSummaryItem(CamelModel):
    isbn13: str = Field(description="ISBN-13(숫자 13자리)", examples=["9791141691370"])
    title: str = Field(description="제목(부제 제외)", examples=["가호"])
    author: str = Field(
        description="첫 저자. 역할 표기 제거, 없으면 '저자 미상'", examples=["무라카미 하루키"]
    )
    publisher: str = Field(description="출판사. 없으면 빈 문자열")
    cover_url: str = Field(description="표지 이미지 URL(예스24). 없으면 빈 문자열")
    pub_date: str = Field(
        description="출간일 YYYY-MM-DD. 모르면 빈 문자열", examples=["2026-10-21"]
    )
    category_code: str = Field(
        description="표준 카테고리 코드(`GET /api/v1/categories`)", examples=["NOVEL"]
    )
    source_category: str = Field(
        description="예스24 원본 분류. 매핑 규칙이 바뀌어도 다시 분류하는 데 쓴다"
    )
    rating: float | None = Field(
        default=None, description="5점 만점, 0.5 단위로 환산한 평점. 없으면 null", examples=[4.5]
    )
    page_count: int | None = Field(default=None, description="쪽수. 없으면 null", examples=[376])
    buy_url: str = Field(
        description="예스24 상품 상세 링크(예스24 애드온 제휴 고지 대상). 가공하지 않고 그대로 연다"
    )


class BookDetailItem(BookSummaryItem):
    description: str = Field(description="책 소개. 예스24 원문(HTML 태그가 섞일 수 있다)")
    toc: str = Field(description="목차. 예스24 원문(HTML 태그가 섞일 수 있다)")


class BookSearchResponse(CamelModel):
    total_results: int = Field(description="검색 결과 전체 건수")
    page: int
    page_size: int
    items: list[BookSummaryItem]


class BookListResponse(CamelModel):
    items: list[BookSummaryItem]


ListKind = Literal["bestseller", "new"]
