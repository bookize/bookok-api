"""90일 보관 후 삭제 작업 (docs/02-design.md > 개인정보).

고민 원문과 LLM이 만든 추천 이유는 추천 요청 후 90일이 지나면 지운다.
- `recommendation_request.concern` → null
- `recommendation_item.reason` → null (`reason_type = 'llm'`인 행만.
  템플릿 문장은 고정 문구라 남긴다)

행은 지우지 않는다. 순위·피드백·클릭·프로필(성별·연령대)은 익명 집계용이라 계속 둔다.
프로필의 이메일은 90일이 아니라 앱 출시 안내 뒤 jobs/purge_emails.py로 지운다.
여러 번 실행해도 결과가 같다(이미 null인 행은 건드리지 않는다).

매일 한 번 실행한다(스케줄러는 배포 환경이 정한다). `WEB_DATABASE_URL`(또는 `DATABASE_URL`)이
필요하다. `WEB_DATABASE_URL`과 `DATABASE_URL`이 서로 다른 DB를 가리키면 웹 Neon DB를 정리한 뒤,
전환기 동안 코어 Cloud SQL에 남아 있는 `recommendation_*` 테이블의 90일 경과 원문·이유도
함께 정리한다(코어 DB에서 웹 테이블이 제거되면 자동으로 건너뛴다).
    uv run python -m jobs.purge
"""

import asyncio
import logging
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import cast

from sqlalchemy import CursorResult, inspect, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import db as core_db
from app.core.config import settings
from app.modules.web import db as web_db
from app.modules.web.recommendations.models import RecommendationItem, RecommendationRequest

RETENTION_DAYS = 90

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PurgeResult:
    concerns: int  # 지운 고민 원문 수
    reasons: int  # 지운 LLM 추천 이유 수


async def purge_expired(session: AsyncSession, now: datetime | None = None) -> PurgeResult:
    """`now` 기준 90일을 넘긴 요청의 고민 원문과 LLM 이유를 null로 만든다.

    정확히 90일째인 요청은 아직 남긴다(`created_at < now - 90일`인 요청만 지운다).
    커밋은 호출하는 쪽이 한다.
    """
    cutoff = (now or datetime.now(UTC)) - timedelta(days=RETENTION_DAYS)
    expired = select(RecommendationRequest.request_id).where(
        RecommendationRequest.created_at < cutoff
    )

    reasons = await session.execute(
        update(RecommendationItem)
        .where(
            RecommendationItem.request_id.in_(expired),
            RecommendationItem.reason_type == "llm",
            RecommendationItem.reason.is_not(None),
        )
        .values(reason=None)
    )
    concerns = await session.execute(
        update(RecommendationRequest)
        .where(
            RecommendationRequest.created_at < cutoff,
            RecommendationRequest.concern.is_not(None),
        )
        .values(concern=None)
    )
    return PurgeResult(
        concerns=cast(CursorResult, concerns).rowcount,
        reasons=cast(CursorResult, reasons).rowcount,
    )


def _has_distinct_core_db() -> bool:
    if not settings.web_database_url or not settings.database_url:
        return False
    return core_db.normalize_database_url(
        settings.web_database_url
    ) != core_db.normalize_database_url(settings.database_url)


async def _has_recommendation_tables(session: AsyncSession) -> bool:
    conn = await session.connection()
    return await conn.run_sync(
        lambda c: (
            inspect(c).has_table("recommendation_request")
            and inspect(c).has_table("recommendation_item")
        )
    )


async def run() -> PurgeResult:
    """한 트랜잭션으로 지운다. 실패하면 아무것도 지우지 않고 예외를 올린다.

    `WEB_DATABASE_URL`과 `DATABASE_URL`이 서로 다르면 웹 Neon DB를 먼저 정리한 뒤,
    코어 DB에 잔여 웹 테이블(`recommendation_request`, `recommendation_item`)이 남아 있는
    동안 코어 DB도 함께 정리한다. 로그에는 지운 행 수만 남기고 고민 원문·이유는 남기지 않는다.
    """
    engine = web_db.get_engine()  # WEB_DATABASE_URL/DATABASE_URL이 없으면 여기서 바로 실패한다
    try:
        async with web_db.transaction() as session:
            result = await purge_expired(session)
    finally:
        await engine.dispose()

    if _has_distinct_core_db():
        core_engine = core_db.get_engine()
        try:
            async with core_db.transaction("api_core") as session:
                if await _has_recommendation_tables(session):
                    legacy = await purge_expired(session)
                    result = PurgeResult(
                        concerns=result.concerns + legacy.concerns,
                        reasons=result.reasons + legacy.reasons,
                    )
        finally:
            await core_engine.dispose()

    log.info(
        "purge done retention_days=%d concerns=%d reasons=%d",
        RETENTION_DAYS,
        result.concerns,
        result.reasons,
    )
    return result


def main() -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    asyncio.run(run())


if __name__ == "__main__":
    main()
