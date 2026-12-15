"""추천 흐름 연결 (BE-1). 장애 시 대체는 여기서만 한다."""

import logging
import time
from typing import Literal
from uuid import uuid4

from app.core.config import settings
from app.core.errors import UpstreamUnavailable

from . import books, candidates, explain, rank, repository
from .schemas import (
    Book,
    Pick,
    Reason,
    RecommendItem,
    RecommendRequest,
    RecommendResponse,
    RunMeta,
)

N = 3
FALLBACK_REASON = "선택한 조건에 맞는 인기 대출 도서입니다."
log = logging.getLogger(__name__)


def loan_order(books_: list[Book], n: int) -> list[Pick]:
    """임베딩 장애 시 대체: 대출 많은 순 n권."""
    top = sorted(books_, key=lambda b: b.loan_count, reverse=True)[:n]
    return [Pick(book=b) for b in top]


async def recommend(req: RecommendRequest) -> RecommendResponse:
    started = time.monotonic()
    request_id = uuid4()  # 저장이 실패해도 응답에 넣기 위해 먼저 만든다
    degraded: list[str] = []

    cand_result = await candidates.fetch_candidates(req.age_group, [str(k) for k in req.kdc])
    if cand_result.failed_kdc:
        degraded.append("data4library")  # 일부 분야만 실패, 남은 분야로 추천
    fetched = await books.fetch_books(cand_result.candidates)
    found = books.filter_pages(fetched, req.page_range)

    if not found:
        picks: list[Pick] = []
        reasons: list[Reason] = []
        selection: Literal["embedding", "llm_rerank", "loan_order"] | None = None
    else:
        try:
            picks = await rank.rank(req.concern, found, n=N)
            selection = "llm_rerank"
        except UpstreamUnavailable:
            picks = loan_order(found, N)
            selection = "loan_order"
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
        if any(r.type == "template" and r.isbn13 in llm_eligible for r in reasons):
            degraded.append("llm")

    meta = RunMeta(
        selection=selection,
        embedding_model=settings.embedding_model if (found and selection == "embedding") else None,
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
    # relax_suggestions(결과 N권 미만일 때 조건 완화 제안)는 아직 없음: API 명세 참고
    return RecommendResponse(
        request_id=request_id,
        concern_applied=selection != "loan_order",
        items=items,
    )
