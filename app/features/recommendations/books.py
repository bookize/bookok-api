"""2~3단계 책 정보·쪽수 필터 (BE-2)."""

import asyncio
import logging

import httpx

from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import client as yes24

from .schemas import Book, Candidate

log = logging.getLogger(__name__)

# 분량 구간(경계 포함). "any"는 쪽수와 상관없이 모두 통과한다.
_PAGE_BOUNDS: dict[str, tuple[int, int | None]] = {
    "0-200": (0, 200),
    "201-350": (201, 350),
    "351+": (351, None),
}


async def fetch_books(cands: list[Candidate]) -> list[Book]:
    """예스24 itemDetail(searchType=ISBN13, detail=Y)을 병렬로 부른다(초당 10회 이하).

    조회할 수 없는 책(없음·형식 오류·재시도 후에도 실패)과, 예스24가 요청한 ISBN과 다른 ISBN의
    상품을 돌려준 책(세트·개정판 등)은 빼고 후보 순서대로 반환한다.
    같은 ISBN 후보는 한 번만 조회한다.
    일 한도 소진·키 오류처럼 호출 전체를 멈춰야 하면 남은 조회를 취소하고 예외를 그대로 올린다.
    한 권도 못 얻으면 UpstreamUnavailable("yes24"). 소개·목차는 원문 그대로 넘긴다.
    초당 제한·재시도·오류별 처리는 integrations/yes24/client.py가 맡는다.
    """
    cands = _unique_by_isbn(cands)
    if not cands:
        return []

    async with yes24.new_client() as http:
        tasks = [asyncio.ensure_future(_fetch_one(http, c)) for c in cands]
        try:
            fetched = await asyncio.gather(*tasks)
        except BaseException:
            for task in tasks:
                task.cancel()
            await asyncio.gather(*tasks, return_exceptions=True)
            raise

    books = [b for b in fetched if b is not None]
    if not books:
        raise UpstreamUnavailable("yes24", "no book could be fetched")
    return books


def _unique_by_isbn(cands: list[Candidate]) -> list[Candidate]:
    seen: set[str] = set()
    unique: list[Candidate] = []
    for cand in cands:
        if cand.isbn13 not in seen:
            seen.add(cand.isbn13)
            unique.append(cand)
    return unique


async def _fetch_one(http: httpx.AsyncClient, cand: Candidate) -> Book | None:
    item = await yes24.get_item(cand.isbn13, client=http)
    if item is None:
        return None
    if item.isbn13 != cand.isbn13:
        # 다른 상품이 오면 서로 다른 후보 두 개가 같은 ISBN의 Book이 되어, 저장 단계의
        # (request_id, isbn) 유니크 위반과 추천 이유 뒤바뀜으로 이어질 수 있다.
        log.warning("yes24 isbn mismatch query=%s got=%s", cand.isbn13, item.isbn13)
        return None
    return Book(
        isbn13=item.isbn13,
        title=item.title,
        author=item.author,
        publisher=item.publisher,
        cover_url=item.cover,
        buy_url=item.link,
        intro=item.intro,
        toc=item.toc,
        pages=item.pages,
        loan_count=cand.loan_count,  # 대출순 대체용으로 후보에서 이어받는다
    )


def filter_pages(books: list[Book], page_range: str) -> list[Book]:
    """구간 밖의 책을 뺀다. 쪽수가 없으면 page_range가 "any"일 때만 남긴다."""
    if page_range == "any":
        return list(books)
    if page_range not in _PAGE_BOUNDS:
        raise ValueError(f"unknown page_range: {page_range}")
    low, high = _PAGE_BOUNDS[page_range]
    return [
        b
        for b in books
        if b.pages is not None and b.pages >= low and (high is None or b.pages <= high)
    ]
