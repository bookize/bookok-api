"""추천 결과 저장 (BE-2). 테이블은 docs/02-design.md > 데이터 모델."""

from uuid import UUID

from app.modules.web import db

from .models import RecommendationItem, RecommendationRequest
from .schemas import Pick, Reason, RecommendRequest, RunMeta


async def save_recommendation(
    request_id: UUID,
    req: RecommendRequest,
    picks: list[Pick],
    reasons: list[Reason],
    meta: RunMeta,
) -> None:
    """요청 1행과 책 행을 한 트랜잭션으로 쓴다. 실패하면 예외(service가 로그만 남김).

    SQLAlchemy 비동기 엔진은 hide_parameters=True로 만들어(core/db.py) DB 예외 메시지/로그에
    바인딩 파라미터(concern 원문)가 노출되지 않게 한다.
    저장하는 것은 요청 조건과 ISBN·순위·점수·이유뿐이다. 예스24 데이터와 임베딩은 저장하지 않는다.
    """
    reason_by_isbn = {r.isbn13: r for r in reasons}
    async with db.transaction() as session:
        session.add(
            RecommendationRequest(
                request_id=request_id,
                age_group=req.age_group,
                kdc=list(req.kdc),
                page_range=req.page_range,
                concern=req.concern,
                selection=meta.selection,
                embedding_model=meta.embedding_model,
                llm_model=meta.llm_model,
                result_count=len(picks),
                latency_ms=meta.latency_ms,
                degraded=list(meta.degraded),
            )
        )
        await session.flush()  # 책 행이 요청 행을 참조하므로 요청을 먼저 쓴다
        for rank, pick in enumerate(picks, start=1):
            reason = reason_by_isbn.get(pick.book.isbn13)
            if reason is None:
                raise ValueError(f"missing reason for rank {rank}")
            session.add(
                RecommendationItem(
                    request_id=request_id,
                    rank=rank,
                    isbn=pick.book.isbn13,
                    score=pick.score,
                    reason=reason.text,
                    reason_type=reason.type,
                )
            )
