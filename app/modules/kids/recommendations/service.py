"""자녀 맞춤 추천 도서(키즈 Edge `recommendations`의 InterestPicks·홈 맞춤 추천 이전).

- 관심사가 있으면: 관심사마다 정보나루로 후보를 고르고(candidates.py) 예스24로 보강한다.
  키즈 분류·표지 있음·세트 아님만 남기고 나이에 맞는 분류를 앞에 두어 8권. 묶음끼리 번갈아 가며
  겹치는 책을 뺀다
- 관심사가 없으면: 연령 구간 검색어로 예스24를 검색해 키즈 분류·세트 아님만 남기고
  판매순·신간순 8권.
  Edge는 검색어에 성별을 넣었지만 넣지 않는다(아이 정보를 외부 검색어에 덜 쓴다, 12-21 결정)
- 앱이 관심사·나이를 보내지 않는다. 서버가 자녀 정보를 읽는다(내 자녀만)
- 정보나루 장애는 그 관심사만 비운다. 예스24를 한 권도 조회하지 못하면 503
- 예스24 데이터는 저장하지 않는다(메모리 캐시만). 자녀 정보는 로그에 남기지 않는다
"""

import asyncio
import re
from dataclasses import dataclass
from uuid import UUID

from app.core.cache import TTLCache
from app.core.dates import today_kst
from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.categories import is_kids_category
from app.modules.kids import store
from app.modules.kids.book_summary import KidsBookSummary, to_summary
from app.modules.kids.profile import child_age

from . import candidates, repository
from .schemas import KidsRecommendationGroup, KidsRecommendationResponse, RecommendationSort
from .topics import TOPICS, parse_interests

RESULTS_PER_GROUP = 8
LOOKUP_BATCH = 10
DEFAULT_AGE = 6
MAX_AGE = 13
AGE_SEARCH_PAGE_SIZE = 50
AGE_SEARCH_TTL_SECONDS = 60 * 60
_TODDLER_GROUPS = {"영아", "유아"}
_TODDLER_FIT = re.compile(r"유아")
_CHILD_FIT = re.compile(r"어린이|초등|청소년")

_age_search_cache: TTLCache[tuple[str, RecommendationSort], list[KidsBookSummary]] = TTLCache(
    AGE_SEARCH_TTL_SECONDS, 20
)


class ChildNotFound(Exception):
    """자녀가 없거나 내 자녀가 아니다. 404 not_found."""


def clear_caches() -> None:
    _age_search_cache.clear()
    candidates.clear_caches()


def _not_set(book: Yes24Book) -> bool:
    return not candidates.SET_PATTERN.search(f"{book.title} {book.source_category}")


def _usable(book: Yes24Book) -> bool:
    return bool(book.cover) and is_kids_category(book.source_category) and _not_set(book)


@dataclass
class _Bucket:
    books: list[Yes24Book]
    looked_up: bool  # 예스24 조회가 한 번이라도 됐는가
    failed: bool  # 예스24 장애가 있었는가


async def _lookup(isbn13: str) -> tuple[Yes24Book | None, bool]:
    try:
        return await catalog.lookup_cached(isbn13), False
    except UpstreamUnavailable:
        return None, True


async def _interest_bucket(interest: str, age: int) -> _Bucket:
    picked = await candidates.find(interest, age)
    fit = _TODDLER_FIT if age < 7 else _CHILD_FIT
    found: list[Yes24Book] = []
    looked_up = failed = False
    for start in range(0, len(picked), LOOKUP_BATCH):
        batch = picked[start : start + LOOKUP_BATCH]
        results = await asyncio.gather(*(_lookup(c.isbn13) for c in batch))
        batch_ok = any(not err for _, err in results)
        looked_up |= batch_ok
        failed |= any(err for _, err in results)
        found += [b for b, _ in results if b is not None and _usable(b)]
        if not batch_ok:
            break  # 예스24 장애 중이면 더 부르지 않는다
        if sum(1 for b in found if fit.search(b.source_category)) >= RESULTS_PER_GROUP:
            break
    # 안정 정렬: 나이에 맞는 분류를 앞으로, 나머지는 관련도·대출 순서를 지킨다
    ordered = [b for b in found if fit.search(b.source_category)] + [
        b for b in found if not fit.search(b.source_category)
    ]
    return _Bucket(ordered[:RESULTS_PER_GROUP], looked_up, failed)


async def by_interests(interests: list[str], age: int) -> KidsRecommendationResponse:
    buckets = await asyncio.gather(*(_interest_bucket(i, age) for i in interests))
    if any(b.failed for b in buckets) and not any(b.looked_up for b in buckets):
        raise UpstreamUnavailable("yes24", "lookup failed")
    # 한 관심사로 쏠리지 않게 관심사별 상위 도서를 번갈아 보며 겹치는 책은 앞 관심사에만 둔다
    seen: set[str] = set()
    groups: list[list[KidsBookSummary]] = [[] for _ in buckets]
    for i in range(RESULTS_PER_GROUP):
        for group, bucket in zip(groups, buckets, strict=True):
            if i < len(bucket.books) and bucket.books[i].isbn13 not in seen:
                seen.add(bucket.books[i].isbn13)
                group.append(to_summary(bucket.books[i]))
    return KidsRecommendationResponse(
        basis="interests",
        groups=[
            KidsRecommendationGroup(interest_id=i, label=TOPICS[i].label, books=books)
            for i, books in zip(interests, groups, strict=True)
        ],
    )


def age_label(age: int | None, age_group: str | None) -> str:
    """Edge `getAgeGroupLabel`과 같은 순서(나이를 모르면 유아)."""
    if age is None or age < 7 or age_group in _TODDLER_GROUPS:
        return "유아"
    if age <= 9 or age_group == "초등저학년":
        return "초등 저학년"
    return "초등 고학년"


def age_query(label: str) -> str:
    return "유아 그림책 베스트셀러" if label == "유아" else f"{label} 인기 도서"


async def by_age(label: str, sort: RecommendationSort) -> KidsRecommendationResponse:
    query = age_query(label)
    books = _age_search_cache.get((query, sort))
    if books is None:
        page = await catalog.search(query, 1, AGE_SEARCH_PAGE_SIZE)
        kept = [b for b in page.items if is_kids_category(b.source_category) and _not_set(b)]
        if sort == "popular":
            kept.sort(key=lambda b: b.sales_point or 0, reverse=True)
        else:
            kept.sort(key=lambda b: b.publish_date, reverse=True)
        books = [to_summary(b) for b in kept[:RESULTS_PER_GROUP]]
        _age_search_cache.set((query, sort), books)
    return KidsRecommendationResponse(
        basis="age", groups=[KidsRecommendationGroup(interest_id=None, label=label, books=books)]
    )


async def recommend(
    user_id: UUID, child_id: int, sort: RecommendationSort
) -> KidsRecommendationResponse:
    async with store.transaction(user_id) as session:
        child = await repository.get_child(session, user_id, child_id)
    if child is None:
        raise ChildNotFound
    age = child_age(child.birthdate, child.age_group, today_kst())
    interests = parse_interests(child.preferred_topics)
    if interests:
        known = DEFAULT_AGE if age is None else age
        return await by_interests(interests, min(max(known, 0), MAX_AGE))
    return await by_age(age_label(age, child.age_group), sort)
