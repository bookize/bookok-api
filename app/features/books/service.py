"""도서 검색·상세·홈 목록: 예스24 응답을 화면용 모양으로 바꾸고 메모리에 잠깐 캐시한다.

예스24 데이터는 DB에 저장하지 않는다(약관). 캐시는 화면 제공에 필요한 범위의 일시 캐싱이다.
외부 장애는 UpstreamUnavailable로 그대로 올려 503으로 응답한다(대체할 데이터가 없다).
"""

import math
import re

from app.core.cache import TTLCache
from app.core.config import settings
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.categories import map_category

from .schemas import (
    BookDetailItem,
    BookListResponse,
    BookSearchResponse,
    BookSummaryItem,
    ListKind,
)

SEARCH_TTL_SECONDS = 10 * 60
DETAIL_TTL_SECONDS = 6 * 60 * 60
HOME_TTL_SECONDS = 60 * 60
HOME_PAGE_SIZE = 10

_search_cache: TTLCache[tuple[str, int], BookSearchResponse] = TTLCache(SEARCH_TTL_SECONDS, 1000)
_detail_cache: TTLCache[str, BookDetailItem] = TTLCache(DETAIL_TTL_SECONDS, 1000)
_home_cache: TTLCache[ListKind, BookListResponse] = TTLCache(HOME_TTL_SECONDS, 4)

_ROLE_SUFFIX = re.compile(r"\s+(원저|글그림|글|그림|저|지음|지은이|옮김|역)$")
_PARENTHESES = re.compile(r"\(.*?\)")
_UNKNOWN_AUTHOR = "저자 미상"


def clear_caches() -> None:
    _search_cache.clear()
    _detail_cache.clear()
    _home_cache.clear()


def isbn10_to_13(isbn10: str) -> str:
    core = "978" + isbn10[:9]
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core))
    return core + str((10 - total % 10) % 10)


def clean_author(author: str) -> str:
    """'홍길동 지음 / 김철수 옮김' → '홍길동'. 키즈 서비스와 같은 규칙."""
    if not author:
        return _UNKNOWN_AUTHOR
    first = _PARENTHESES.sub("", author.split("/")[0].split(",")[0]).strip()
    previous = None
    while previous != first:
        previous = first
        first = _ROLE_SUFFIX.sub("", first).strip()
    return first or author


def to_rating(star_score: float | None) -> float | None:
    """예스24 starScore(0~10, 0이면 평점 없음) → 0.5 단위 5점 만점."""
    if star_score is None or not star_score > 0:
        return None
    return min(5.0, max(0.5, math.floor(star_score + 0.5) / 2))


def _pub_date(value: str) -> str:
    return f"{value[:4]}-{value[4:6]}-{value[6:]}" if re.fullmatch(r"\d{8}", value) else value


def to_summary(book: Yes24Book) -> BookSummaryItem:
    return BookSummaryItem(
        isbn13=book.isbn13,
        title=book.title.split(" - ")[0].strip() or book.title or "제목 없음",
        author=clean_author(book.author),
        publisher=book.publisher,
        cover_url=book.cover,
        pub_date=_pub_date(book.publish_date),
        category_code=map_category(book.source_category),
        source_category=book.source_category,
        rating=to_rating(book.star_score),
        page_count=book.pages,
        # 애드온(제휴) 링크가 있으면 그대로 쓴다. 가공하면 수익 연결이 끊긴다.
        buy_url=book.add_on_link or book.link,
    )


def to_detail(book: Yes24Book) -> BookDetailItem:
    return BookDetailItem(
        **to_summary(book).model_dump(), description=book.intro or "", toc=book.toc or ""
    )


async def search(q: str, page: int) -> BookSearchResponse:
    key = (q, page)
    if (hit := _search_cache.get(key)) is not None:
        return hit
    result = await catalog.search(q, page)
    response = BookSearchResponse(
        total_results=result.total_count,
        page=result.page,
        page_size=result.page_size,
        items=[to_summary(b) for b in result.items],
    )
    _search_cache.set(key, response)
    return response


async def get_detail(isbn: str) -> BookDetailItem | None:
    """없는 책이면 None. isbn은 13자리거나 10자리(10자리는 13자리로 바꿔 조회)."""
    isbn13 = isbn10_to_13(isbn) if len(isbn) == 10 else isbn
    if (hit := _detail_cache.get(isbn13)) is not None:
        return hit
    book = await catalog.lookup(isbn13)
    if book is None:
        return None
    detail = to_detail(book)
    _detail_cache.set(isbn13, detail)
    return detail


async def get_home(kind: ListKind) -> BookListResponse:
    if (hit := _home_cache.get(kind)) is not None:
        return hit
    books = await catalog.list_ranking(kind, settings.yes24_home_category, HOME_PAGE_SIZE)
    response = BookListResponse(items=[to_summary(b) for b in books])
    _home_cache.set(kind, response)
    return response
