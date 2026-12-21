"""키즈 도서 검색·상세·홈 목록: 예스24 결과에서 키즈 분류(어린이·유아·초등·청소년)만 내린다.

- 예스24 키워드 검색은 분류를 지정할 수 없어 받은 뒤 거른다. 한 쪽은 예스24 검색 한 번(50권)이라
  거른 뒤의 권수는 0~50권이고, 전체 건수는 거르기 전 값이라 내리지 않는다(`hasNext`만)
- 홈 목록은 예스24의 어린이·유아 카테고리 베스트셀러·신간이다(옛 Edge `ItemList`)
- 예스24 데이터는 DB에 저장하지 않는다(약관). 메모리에만 잠깐 캐시한다. 상세는 독서 기록과 같은
  `catalog.lookup_cached`(6시간)를 쓴다
- 외부 장애는 UpstreamUnavailable로 올려 503이다(대체할 데이터가 없다)
"""

from app.core.cache import TTLCache
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.categories import is_kids_category, map_category
from app.integrations.yes24.display import (
    clean_author,
    display_title,
    isbn10_to_13,
    pub_date,
    to_rating,
)

from .schemas import (
    AgeGroup,
    KidsBookDetail,
    KidsBookListResponse,
    KidsBookSearchResponse,
    KidsBookSummary,
    ListKind,
)

SEARCH_PAGE_SIZE = 50  # 예스24 한 번에 받을 수 있는 최대
MAX_SEARCH_PAGE = 20  # 라우터의 쪽 상한. 마지막 쪽에서는 hasNext가 false다
RANKING_PAGE_SIZE = 20
SEARCH_TTL_SECONDS = 10 * 60
RANKING_TTL_SECONDS = 60 * 60

# 예스24 카테고리 id(키즈 앱 Edge `recommendations`와 같다)
RANKING_CATEGORIES: dict[AgeGroup, str] = {"child": "001001016", "toddler": "001001027"}

_search_cache: TTLCache[tuple[str, int], KidsBookSearchResponse] = TTLCache(
    SEARCH_TTL_SECONDS, 1000
)
_ranking_cache: TTLCache[tuple[ListKind, AgeGroup], KidsBookListResponse] = TTLCache(
    RANKING_TTL_SECONDS, 8
)


def clear_caches() -> None:
    _search_cache.clear()
    _ranking_cache.clear()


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
        buy_url=book.link,  # 애드온(제휴) 링크는 쓰지 않는다(성인 도서 API와 같다)
    )


def _kids_only(books: list[Yes24Book]) -> list[KidsBookSummary]:
    return [to_summary(b) for b in books if is_kids_category(b.source_category)]


async def search(q: str, page: int) -> KidsBookSearchResponse:
    key = (q, page)
    if (hit := _search_cache.get(key)) is not None:
        return hit
    result = await catalog.search(q, page, SEARCH_PAGE_SIZE)
    response = KidsBookSearchResponse(
        page=page,
        has_next=page < MAX_SEARCH_PAGE and page * SEARCH_PAGE_SIZE < result.total_count,
        items=_kids_only(result.items),
    )
    _search_cache.set(key, response)
    return response


async def get_detail(isbn: str) -> KidsBookDetail | None:
    """없는 책이거나 키즈 분류가 아니면 None(둘을 구분하지 않는다). 10자리는 13자리로 바꾼다."""
    isbn13 = isbn10_to_13(isbn) if len(isbn) == 10 else isbn
    book = await catalog.lookup_cached(isbn13)
    if book is None or not is_kids_category(book.source_category):
        return None
    return KidsBookDetail(
        **to_summary(book).model_dump(), description=book.intro or "", toc=book.toc or ""
    )


async def get_rankings(kind: ListKind, age: AgeGroup) -> KidsBookListResponse:
    key = (kind, age)
    if (hit := _ranking_cache.get(key)) is not None:
        return hit
    books = await catalog.list_ranking(kind, RANKING_CATEGORIES[age], RANKING_PAGE_SIZE)
    response = KidsBookListResponse(items=_kids_only(books))
    _ranking_cache.set(key, response)
    return response
