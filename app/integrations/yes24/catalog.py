"""예스24 도서 검색·상세·베스트셀러·신간 (성인 앱 Hono의 `lib/yes24.ts` 이전).

`client.get_item`은 추천 파이프라인용이라 오류를 '그 책 건너뜀(None)'으로 삼킨다. 여기서는
사용자가 직접 부르는 화면이 쓰므로 '없음'과 '장애'를 구분한다.
- 없는 책·결과 없음(404·400): 빈 결과(None, 빈 목록)
- 그 밖의 실패(재시도 후에도 5xx·타임아웃·429, 검색 서버 장애 SEARCH_002,
  인증·일 한도 오류, 키 미설정): UpstreamUnavailable("yes24")

호출은 client의 초당 10회 제한기와 클라이언트 설정을 그대로 쓴다. 결과는 DB에 저장하지 않는다.
"""

import logging
from collections.abc import Mapping
from typing import Literal, NoReturn

import httpx
from pydantic import BaseModel

from app.core.cache import TTLCache
from app.core.errors import UpstreamUnavailable

from . import client as _client
from .client import SOURCE

log = logging.getLogger(__name__)

SEARCH_PATH = "/goods/itemList"
DETAIL_PATH = "/goods/itemDetail"
BESTSELLER_PATH = "/category/bestseller"
NEWPRODUCT_PATH = "/category/newproduct"
SEARCH_PAGE_SIZE = 10
MAX_ATTEMPTS = 2
DETAIL_TTL_SECONDS = 6 * 60 * 60
DETAIL_CACHE_ENTRIES = 2000

ListKind = Literal["bestseller", "new"]


class Yes24Book(BaseModel):
    """itemList·bestseller·newproduct·itemDetail(detail=Y)에서 화면에 쓰는 필드."""

    isbn13: str
    title: str
    author: str = ""
    publisher: str = ""
    cover: str = ""
    link: str = ""  # 구매 링크. `client.purchase_link` 참고
    publish_date: str = ""  # YYYYMMDD
    source_category: str = ""  # goodsSortNm
    star_score: float | None = None  # 0~10, 0이면 평점 없음
    pages: int | None = None
    sales_point: int | None = None  # salePoint(판매지수). 추천 판매순 정렬에 쓴다
    intro: str | None = None  # contentDetail.bookIntroduction (HTML 포함 원문)
    toc: str | None = None  # contentDetail.tableOfContents (HTML 포함 원문)


class SearchPage(BaseModel):
    total_count: int
    page: int
    page_size: int
    items: list[Yes24Book]


async def search(q: str, page: int, page_size: int = SEARCH_PAGE_SIZE) -> SearchPage:
    params = {"query": q, "page": page, "pageSize": page_size, "category": "BOOK", "detail": "Y"}
    body = await _get_body(SEARCH_PATH, params)
    items = _items(body)
    return SearchPage(
        total_count=_int(_data(body).get("totalCount")) or len(items),
        page=page,
        page_size=page_size,
        items=items,
    )


async def lookup(isbn13: str) -> Yes24Book | None:
    params = {"searchType": "ISBN13", "query": isbn13, "detail": "Y"}
    items = _items(await _get_body(DETAIL_PATH, params))
    return items[0] if items else None


# 프로세스 메모리에만 둔다(DB 저장 금지, 약관). 도서 상세와 독서 기록 목록이 함께 쓴다.
_detail_cache: TTLCache[str, Yes24Book] = TTLCache(DETAIL_TTL_SECONDS, DETAIL_CACHE_ENTRIES)


async def lookup_cached(isbn13: str) -> Yes24Book | None:
    """`lookup`에 6시간 메모리 캐시를 씌운다. 없는 책과 장애는 캐시하지 않는다.

    돌려준 객체는 캐시와 공유하므로 고치지 않는다.
    """
    if (hit := _detail_cache.get(isbn13)) is not None:
        return hit
    book = await lookup(isbn13)
    if book is not None:
        _detail_cache.set(isbn13, book)
    return book


def clear_cache() -> None:
    _detail_cache.clear()


async def list_ranking(kind: ListKind, category_id: str, page_size: int = 10) -> list[Yes24Book]:
    path = NEWPRODUCT_PATH if kind == "new" else BESTSELLER_PATH
    params = {"categoryId": category_id, "page": 1, "pageSize": page_size, "detail": "Y"}
    return _items(await _get_body(path, params))


async def _get_body(path: str, params: Mapping[str, str | int]) -> dict:
    """성공 본문을 돌려준다. '결과 없음'이면 빈 dict, 장애면 UpstreamUnavailable."""
    async with _client.new_client() as http:
        reason = ""
        for attempt in range(MAX_ATTEMPTS):
            await _client._limiter.acquire()
            try:
                res = await http.get(path, params=params)
            except httpx.HTTPError as exc:
                reason = type(exc).__name__  # 메시지에 URL이 들어갈 수 있어 타입만 남긴다
            else:
                body = _client._json_object(res)
                code = body.get("errorCode") if body else None
                code = code if isinstance(code, str) else ""
                if res.status_code == 200 and body and body.get("success") is True:
                    return body
                if code == "SEARCH_002":
                    _fail(code)
                if res.status_code in (400, 404) and not code.startswith(("AUTH_", "RATE_")):
                    return {}
                if code == "RATE_002" or code.startswith("AUTH_") or res.status_code in (401, 403):
                    _fail(code or f"HTTP {res.status_code}")
                reason = code or f"HTTP {res.status_code}"
                if code == "RATE_001" or res.status_code == 429:
                    delay = _client._retry_after(res)
                    if delay > _client.MAX_RETRY_AFTER_SECONDS:
                        break
                    _client._limiter.block_for(delay)
                    if attempt + 1 < MAX_ATTEMPTS:
                        await _client._sleep(delay)
        _fail(reason)


def _fail(reason: str) -> NoReturn:
    log.warning("yes24 catalog failed: %s", reason)
    raise UpstreamUnavailable(SOURCE, reason)


def _data(body: dict) -> dict:
    data = body.get("data")
    return data if isinstance(data, dict) else {}


def _items(body: dict) -> list[Yes24Book]:
    raw_items = _data(body).get("items")
    if not isinstance(raw_items, list):
        return []
    books = (_parse(raw) for raw in raw_items if isinstance(raw, dict))
    return [b for b in books if b is not None]


def _parse(raw: dict) -> Yes24Book | None:
    isbn13 = _str(raw.get("isbn13"))
    if len(isbn13) != 13 or not isbn13.isdigit():
        return None  # ISBN13이 없는 상품(예약판매 등)은 기록 대상이 될 수 없다
    detail = raw.get("contentDetail")
    detail = detail if isinstance(detail, dict) else {}
    star = raw.get("starScore")
    return Yes24Book(
        isbn13=isbn13,
        title=_str(raw.get("title")),
        author=_str(raw.get("author")),
        publisher=_str(raw.get("publisher")),
        cover=_str(raw.get("cover")),
        link=_str(_client.purchase_link(raw)),
        publish_date=_str(raw.get("publishDate")),
        source_category=_str(raw.get("goodsSortNm")),
        star_score=float(star)
        if isinstance(star, int | float) and not isinstance(star, bool)
        else None,
        pages=_client._pages(raw.get("pages")),
        sales_point=_int(raw.get("salePoint")),
        intro=_client._text(detail.get("bookIntroduction")),
        toc=_client._text(detail.get("tableOfContents")),
    )


def _str(value: object) -> str:
    return value.strip() if isinstance(value, str) else ""


def _int(value: object) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None
