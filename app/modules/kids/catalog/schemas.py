"""키즈 도서 검색·상세·홈 목록 API 스키마(/api/v1/kids/books).

성인 도서 API(`GET /api/v1/books`)와 같은 모양이다. 모듈 간 import를 막아 두어 키즈 쪽에 따로 둔다.
예스24 데이터는 DB에 저장하지 않고 응답으로만 내린다.
"""

from typing import Literal

from pydantic import Field

from app.core.schema import CamelModel

ListKind = Literal["bestseller", "new"]
AgeGroup = Literal["child", "toddler"]


class KidsBookSummary(CamelModel):
    isbn13: str = Field(description="ISBN-13(숫자 13자리)", examples=["9791141691370"])
    title: str = Field(description="제목(부제 제외)")
    author: str = Field(description="첫 저자. 역할 표기 제거, 없으면 '저자 미상'")
    publisher: str = Field(description="출판사. 없으면 빈 문자열")
    cover_url: str = Field(description="표지 이미지 URL(예스24). 없으면 빈 문자열")
    pub_date: str = Field(description="출간일 YYYY-MM-DD. 모르면 빈 문자열")
    category_code: str = Field(description="표준 카테고리 코드(`GET /api/v1/categories`)")
    source_category: str = Field(
        description="예스24 원본 분류. 어린이·유아·초등·청소년이 들어 있는 책만 내린다"
    )
    rating: float | None = Field(default=None, description="5점 만점, 0.5 단위. 없으면 null")
    page_count: int | None = Field(default=None, description="쪽수. 없으면 null")
    buy_url: str = Field(
        description="예스24 상품 상세 링크(제휴 링크 아님). 앱은 보호자 확인 뒤 연다"
    )


class KidsBookDetail(KidsBookSummary):
    description: str = Field(description="책 소개. 예스24 원문(HTML 태그가 섞일 수 있다)")
    toc: str = Field(description="목차. 예스24 원문(HTML 태그가 섞일 수 있다)")


class KidsBookSearchResponse(CamelModel):
    page: int = Field(description="요청한 쪽 번호")
    has_next: bool = Field(description="다음 쪽이 있는가. 다음 쪽에도 키즈 도서가 없을 수 있다")
    items: list[KidsBookSummary] = Field(
        description="예스24 검색 한 쪽(50권) 중 키즈 분류 도서. 0~50권"
    )


class KidsBookListResponse(CamelModel):
    items: list[KidsBookSummary]
