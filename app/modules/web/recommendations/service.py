"""추천 흐름 연결 (BE-1). 장애 시 대체는 여기서만 한다."""

import logging
import time
from uuid import uuid4

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

from . import candidates, explain, rank, repository
from .schemas import (
    Book,
    Pick,
    Reason,
    RecommendItem,
    RecommendRequest,
    RecommendResponse,
    RunMeta,
    Selection,
)

N = 3
FALLBACK_REASON = explain.TEMPLATE_REASON
log = logging.getLogger(__name__)


def search_order(books_: list[Book], n: int) -> list[Pick]:
    """재순위 장애 시 대체: 검색 결과 순 n권(검색어별로 번갈아 담은 순서)."""
    return [Pick(book=b) for b in books_[:n]]


async def recommend(req: RecommendRequest) -> RecommendResponse:
    started = time.monotonic()
    request_id = uuid4()  # 저장이 실패해도 응답에 넣기 위해 먼저 만든다
    degraded: list[str] = []

    try:
        queries = await candidates.search_queries(req.concern)
    except UpstreamUnavailable:
        queries = candidates.fallback_queries(req.concern)
        degraded.append("search_queries")
    found, partial = await candidates.fetch_candidates(queries)
    if not found and (broader := candidates.broader_queries(queries, req.concern)):
        # 검색은 낱말이 모두 들어간 책만 찾아 두 낱말 검색어는 0권이 되기 쉽다.
        # 한 번만 넓혀 다시 찾는다.
        try:
            found, retry_partial = await candidates.fetch_candidates(broader)
        except UpstreamUnavailable:  # 첫 검색은 됐으니 503 대신 0권으로 돌려준다
            found, retry_partial = [], True
        partial = partial or retry_partial
    if partial:
        degraded.append("yes24")  # 일부 검색어만 실패, 남은 검색 결과로 추천

    selection: Selection | None = None
    picks: list[Pick] = []
    reasons: list[Reason] = []
    if found:
        try:
            picks = await rank.rank(req.concern, found, n=N)
            selection = "llm_rerank"
        except UpstreamUnavailable:
            picks = search_order(found, N)
            selection = "search_order"
            degraded.append("llm_rerank")

        raw_reasons = await explain.explain(req.concern, picks)
        by_isbn = {r.isbn13: r for r in raw_reasons}
        reasons = [
            by_isbn.get(p.book.isbn13)
            or Reason(isbn13=p.book.isbn13, text=FALLBACK_REASON, type="template")
            for p in picks
        ]
        llm_eligible = {
            p.book.isbn13
            for p in picks
            if p.score is not None and p.score >= explain.MIN_RELEVANCE_SCORE
        }
        # 관련도 미달이나 검색순 대체로 생긴 템플릿은 장애가 아니라서 넣지 않는다
        if any(r.type == "template" and r.isbn13 in llm_eligible for r in reasons):
            degraded.append("llm")

    meta = RunMeta(
        selection=selection,
        llm_model=(
            settings.llm_model
            if (selection == "llm_rerank" or any(r.type == "llm" for r in reasons))
            else None
        ),
        latency_ms=int((time.monotonic() - started) * 1000),
        degraded=degraded,
    )
    try:
        await repository.save_recommendation(request_id, req, picks, reasons, meta)
    except Exception as exc:
        # 추천은 돌려주고, 이 요청의 피드백·클릭만 404가 된다.
        # DB 예외에 파라미터(concern 원문)가 포함될 수 있어 예외 타입만 남긴다.
        log.error(
            "save_recommendation failed request_id=%s error=%s", request_id, type(exc).__name__
        )

    items = [
        RecommendItem(
            isbn=p.book.isbn13,
            title=p.book.title,
            author=p.book.author,
            cover_url=p.book.cover_url,
            pages=p.book.pages,
            reason=r.text,
            reason_type=r.type,
            buy_url=p.book.buy_url,
        )
        for p, r in zip(picks, reasons, strict=True)
    ]
    return RecommendResponse(
        request_id=request_id,
        concern_applied=selection != "search_order",
        items=items,
    )
