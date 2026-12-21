"""키즈 도서 검색·상세·홈 목록 API 스키마(/api/v1/kids/books).

성인 도서 API(`GET /api/v1/books`)와 같은 모양이다. 모듈 간 import를 막아 두어 키즈 쪽에 따로 둔다.
예스24 데이터는 DB에 저장하지 않고 응답으로만 내린다.
"""

from typing import Literal

from pydantic import Field

from app.core.schema import CamelModel
from app.modules.kids.book_summary import KidsBookSummary

ListKind = Literal["bestseller", "new"]
AgeGroup = Literal["child", "toddler", "age_0_3", "age_4_6", "grade_1_2", "grade_5_6"]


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
