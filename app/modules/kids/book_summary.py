"""키즈 화면의 예스24 책 요약(도서 검색·홈 목록·추천이 함께 쓴다).

성인 도서 API(`GET /api/v1/books`)와 같은 모양이다. 예스24 데이터는 DB에 저장하지 않고 응답으로만
내린다.
"""

from pydantic import Field

from app.core.schema import CamelModel
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.categories import map_category
from app.integrations.yes24.display import clean_author, display_title, pub_date, to_rating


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
        description="예스24 상품 상세 링크(예스24 애드온 제휴 고지 대상). 앱은 보호자 확인 뒤 연다"
    )


def to_summary(book: Yes24Book) -> KidsBookSummary:
    return KidsBookSummary(
        isbn13=book.isbn13,
        title=display_title(book.title),
        author=clean_author(book.author),
        publisher=book.publisher,
        cover_url=book.cover,
        pub_date=pub_date(book.publish_date),
        category_code=map_category(book.source_category),
        source_category=book.source_category,
        rating=to_rating(book.star_score),
        page_count=book.pages,
        buy_url=book.link,  # 예스24 응답 링크를 그대로 반환한다(성인 도서 API와 같다).
    )
