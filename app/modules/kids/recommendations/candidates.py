"""관심사 후보 도서 선정(정보나루). 키즈 Edge `recommendations`의 InterestPicks 1단계 이전.

① 연령별 인기대출(loanItemSrch, 관심사 KDC, 나이 ±1, 180일) 중 관심사 키워드가 제목·분류에 있는 책
② 관심사 키워드 검색(srchBooks) 중 관련 도서. 연령 필터가 없어 ① 뒤에 둔다
  (연령은 예스24 분류로 보정)
③ 후보가 적으면 나머지 검색 결과로 채운다. 권수만 다른 시리즈는 대출이 많은 한 권만 남긴다

- 정보나루에서는 ISBN·서명·분류·대출 수만 쓴다(`bookImageURL`은 쓰지 않는다, 영리·AI 이용 금지)
- loanItemSrch는 1~25초로 들쭉날쭉해 요청을 막지 않는다. 2.5초만 기다리고, 넘으면 조회는 뒤에서
  끝까지 진행해 캐시(6시간)를 채운다. 실패는 빈 후보로 본다(그 관심사만 비고 나머지는 응답)
- 정보나루는 동시 호출에 약해 조회 종류별로 한 번에 하나씩 보낸다
- 대출 데이터는 공개 통계라 메모리에만 캐시한다. 자녀 정보는 나이(±1 범위)만 보낸다
"""

import asyncio
import re
import weakref
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import timedelta
from typing import Any

from app.core.cache import TTLCache
from app.core.dates import today_kst
from app.core.errors import UpstreamUnavailable
from app.integrations.data4library import client as d4l

from .topics import TOPICS, Topic

POPULAR_SIZE = 40  # 연령별 인기대출 후보 수(클수록 API가 느려진다)
LOOKBACK_DAYS = 180
SEARCH_PAGE_SIZE = 100
SEARCH_TIMEOUT_SECONDS = 4.0
AGE_WAIT_SECONDS = 2.5
MIN_CANDIDATES = 8
MAX_CANDIDATES = 30
POOL_TTL_SECONDS = 6 * 60 * 60

SET_PATTERN = re.compile(
    r"전집|세트|\bset\b|전\s*\d+\s*권|\d+\s*권\s*(?:세트|전집)|\d+\s*[~\-]\s*\d+\s*권", re.I
)
_SERIES_SUFFIX = re.compile(r"[\s:]*(제?\s*\d+\s*권?|\d+)\s*$")


@dataclass(frozen=True)
class LibraryBook:
    isbn13: str
    title: str
    class_name: str
    loan_count: int


_age_pools: TTLCache[tuple[str, int], list[LibraryBook]] = TTLCache(POOL_TTL_SECONDS, 500)
_keyword_pools: TTLCache[str, list[LibraryBook]] = TTLCache(POOL_TTL_SECONDS, 50)
_age_inflight: dict[tuple[str, int], asyncio.Task[list[LibraryBook] | None]] = {}
_lanes: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, dict[str, asyncio.Lock]] = (
    weakref.WeakKeyDictionary()
)


def clear_caches() -> None:
    _age_pools.clear()
    _keyword_pools.clear()
    _age_inflight.clear()


async def _in_lane[T](lane: str, task: Callable[[], Awaitable[T]]) -> T:
    """조회 종류(lane)별로 한 번에 하나씩. 잠금은 이벤트 루프마다 따로 둔다."""
    locks = _lanes.setdefault(asyncio.get_running_loop(), {})
    async with locks.setdefault(lane, asyncio.Lock()):
        return await task()


def _parse(body: dict) -> list[LibraryBook]:
    docs = body.get("response", {}).get("docs")
    books = []
    for entry in docs if isinstance(docs, list) else []:
        doc = entry.get("doc", entry) if isinstance(entry, dict) else None
        if not isinstance(doc, dict):
            continue
        isbn13 = str(doc.get("isbn13") or "").strip()
        title = str(doc.get("bookname") or "").strip()
        if not re.fullmatch(r"\d{13}", isbn13) or not title or SET_PATTERN.search(title):
            continue
        try:
            loans = int(doc.get("loan_count") or 0)
        except (TypeError, ValueError):
            loans = 0
        books.append(LibraryBook(isbn13, title, str(doc.get("class_nm") or ""), loans))
    return books


async def _fetch_age_pool(interest: str, age: int) -> list[LibraryBook] | None:
    end = today_kst()
    params: dict[str, Any] = {
        "startDt": (end - timedelta(days=LOOKBACK_DAYS)).isoformat(),
        "endDt": end.isoformat(),
        "from_age": max(age - 1, 0),
        "to_age": age + 1,
        "kdc": TOPICS[interest].kdc,
        "pageNo": 1,
        "pageSize": POPULAR_SIZE,
    }
    try:
        pool = _parse(await _in_lane("loan", lambda: d4l.call("loanItemSrch", params)))
    except UpstreamUnavailable:
        return None
    if pool:
        _age_pools.set((interest, age), pool)
    return pool


async def age_pool(interest: str, age: int) -> list[LibraryBook] | None:
    """캐시가 있으면 바로, 없으면 조회를 시작하고 2.5초까지만 기다린다(None이면 아직 없음)."""
    key = (interest, age)
    if (hit := _age_pools.get(key)) is not None:
        return hit
    loop = asyncio.get_running_loop()
    task = _age_inflight.get(key)
    if task is None or task.done() or task.get_loop() is not loop:
        task = loop.create_task(_fetch_age_pool(interest, age))
        _age_inflight[key] = task
        task.add_done_callback(
            lambda t: _age_inflight.pop(key, None) if _age_inflight.get(key) is t else None
        )
    done, _ = await asyncio.wait({task}, timeout=AGE_WAIT_SECONDS)
    return task.result() if done else None


async def keyword_pool(interest: str) -> list[LibraryBook]:
    if (hit := _keyword_pools.get(interest)) is not None:
        return hit
    pool: list[LibraryBook] = []
    for keyword in TOPICS[interest].search:
        params = {"keyword": keyword, "pageNo": 1, "pageSize": SEARCH_PAGE_SIZE}
        try:
            body = await _in_lane(
                "search",
                lambda p=params: asyncio.wait_for(d4l.call("srchBooks", p), SEARCH_TIMEOUT_SECONDS),
            )
        except (UpstreamUnavailable, TimeoutError):
            continue
        pool.extend(_parse(body))
    if pool:  # 빈 결과(일시 장애일 수 있다)는 캐시하지 않는다
        _keyword_pools.set(interest, pool)
    return pool


def relevance(topic: Topic, book: LibraryBook) -> int:
    return sum(
        (2 if kw in book.title else 0) + (1 if kw in book.class_name else 0)
        for kw in topic.keywords
    )


def pick(topic: Topic, ages: list[LibraryBook], searched: list[LibraryBook]) -> list[LibraryBook]:
    seen: set[str] = set()

    def unique(books: list[LibraryBook]) -> list[LibraryBook]:
        out = []
        for book in books:
            if book.isbn13 not in seen:
                seen.add(book.isbn13)
                out.append(book)
        return out

    by_loans = sorted((b for b in ages if relevance(topic, b) > 0), key=lambda b: -b.loan_count)
    result = unique(by_loans) + unique([b for b in searched if relevance(topic, b) > 0])
    if len(result) < MIN_CANDIDATES:
        result += unique(searched)

    series: set[str] = set()
    picked = []
    for book in result:
        name = _SERIES_SUFFIX.sub("", book.title).strip()
        if name not in series:
            series.add(name)
            picked.append(book)
    return picked[:MAX_CANDIDATES]


async def find(interest: str, age: int) -> list[LibraryBook]:
    ages, searched = await asyncio.gather(age_pool(interest, age), keyword_pool(interest))
    return pick(TOPICS[interest], ages or [], searched)
