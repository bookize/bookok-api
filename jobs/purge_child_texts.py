"""초등("8")으로 답한 추천의 고민 원문·LLM 이유·이메일을 지우는 일회성 작업 (#130).

웹은 만 14세 이상만 받는다(#36). 그 확인을 넣기 전에 받은 데이터를 90일을 기다리지 않고 지운다.
프로필의 연령대가 `"8"`인 추천에서 아래만 null로 만들고 행은 지우지 않는다.
- `recommendation_request.concern`
- `recommendation_item.reason` (`reason_type = 'llm'`인 행만)
- `recommendation_profile.email`

기본은 건수만 확인하고, `--apply`를 줘야 지운다. 지운 값은 되돌릴 수 없다.
여러 번 실행해도 결과가 같다. `WEB_DATABASE_URL`이 필요하다.

고민만 받기 전(0004)의 요청에는 연령이 `recommendation_request.age_group`에 있다. 이 값만
`"8"`인 추천은 지우지 않고 남은 건수(`old_request_*`)만 알린다.
    uv run python -m jobs.purge_child_texts [--apply]
"""

import argparse
import asyncio
import logging
from dataclasses import dataclass
from typing import cast

from sqlalchemy import CursorResult, Select, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.web import db as web_db
from app.modules.web.engagement.models import RecommendationProfile
from app.modules.web.recommendations.models import RecommendationItem, RecommendationRequest

CHILD = "8"  # 정보나루 연령 코드: 초등(8~13세)

log = logging.getLogger(__name__)

_child_profiles = select(RecommendationProfile.request_id).where(
    RecommendationProfile.age_group == CHILD
)
_old_child_requests = select(RecommendationRequest.request_id).where(
    RecommendationRequest.age_group == CHILD,
    RecommendationRequest.request_id.not_in(_child_profiles),
)


@dataclass(frozen=True)
class ChildTexts:
    concerns: int  # 고민 원문 수
    reasons: int  # LLM 추천 이유 수
    emails: int  # 이메일 수


def _concerns(ids: Select[tuple]) -> tuple:
    return RecommendationRequest.request_id.in_(ids), RecommendationRequest.concern.is_not(None)


def _reasons(ids: Select[tuple]) -> tuple:
    return (
        RecommendationItem.request_id.in_(ids),
        RecommendationItem.reason_type == "llm",
        RecommendationItem.reason.is_not(None),
    )


_EMAILS = (RecommendationProfile.age_group == CHILD, RecommendationProfile.email.is_not(None))


async def _count(session: AsyncSession, model: type, where: tuple) -> int:
    stmt = select(func.count()).select_from(model).where(*where)
    return (await session.execute(stmt)).scalar_one()


async def count(session: AsyncSession) -> ChildTexts:
    return ChildTexts(
        concerns=await _count(session, RecommendationRequest, _concerns(_child_profiles)),
        reasons=await _count(session, RecommendationItem, _reasons(_child_profiles)),
        emails=await _count(session, RecommendationProfile, _EMAILS),
    )


async def purge(session: AsyncSession) -> ChildTexts:
    """null로 만들고 지운 수를 돌려준다. 커밋은 호출하는 쪽이 한다."""
    concerns = await session.execute(
        update(RecommendationRequest).where(*_concerns(_child_profiles)).values(concern=None)
    )
    reasons = await session.execute(
        update(RecommendationItem).where(*_reasons(_child_profiles)).values(reason=None)
    )
    emails = await session.execute(update(RecommendationProfile).where(*_EMAILS).values(email=None))
    return ChildTexts(
        concerns=cast(CursorResult, concerns).rowcount,
        reasons=cast(CursorResult, reasons).rowcount,
        emails=cast(CursorResult, emails).rowcount,
    )


async def run(*, apply: bool) -> ChildTexts:
    """한 트랜잭션으로 세거나 지운다. 로그에는 건수만 남긴다."""
    engine = web_db.get_engine()  # WEB_DATABASE_URL이 없으면 여기서 바로 실패한다
    try:
        async with web_db.transaction() as session:
            result = await (purge(session) if apply else count(session))
            old_concerns = await _count(
                session, RecommendationRequest, _concerns(_old_child_requests)
            )
            old_reasons = await _count(session, RecommendationItem, _reasons(_old_child_requests))
    finally:
        await engine.dispose()
    log.info(
        "purge child texts %s concerns=%d reasons=%d emails=%d"
        " old_request_concerns=%d old_request_reasons=%d",
        "deleted" if apply else "dry-run",
        result.concerns,
        result.reasons,
        result.emails,
        old_concerns,
        old_reasons,
    )
    return result


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="초등 추천의 고민 원문·LLM 이유·이메일 삭제")
    parser.add_argument("--apply", action="store_true", help="실제로 지운다(기본은 건수만)")
    asyncio.run(run(apply=parser.parse_args(argv).apply))


if __name__ == "__main__":
    main()
