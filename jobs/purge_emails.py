"""앱 출시 안내를 보낸 뒤 이메일을 한꺼번에 지우는 작업 (docs/02-design.md > 개인정보).

결과 확인 전 프로필(`recommendation_profile`)의 이메일은 앱 출시 안내에만 쓴다. 90일 자동 삭제
(jobs/purge.py) 대상이 아니고, 안내 발송이 끝나면 운영자가 이 작업을 한 번 실행해
모두 null로 만든다.
성별·연령대는 익명 집계용이라 남긴다. 여러 번 실행해도 결과가 같다.

`--before`를 주면 그 시각(ISO 8601, 시간대 포함) 전에 받은 이메일만 지운다. 안내 발송 뒤에
들어온 이메일을 남겨 다음 안내에 쓰려는 경우에 쓴다.
    uv run python -m jobs.purge_emails [--before 2027-03-01T00:00:00+09:00]
"""

import argparse
import asyncio
import logging
from datetime import datetime
from typing import cast

from sqlalchemy import CursorResult, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.web import db as web_db
from app.modules.web.engagement.models import RecommendationProfile

log = logging.getLogger(__name__)


async def purge_emails(session: AsyncSession, before: datetime | None = None) -> int:
    """이메일을 null로 만들고 지운 수를 돌려준다. 커밋은 호출하는 쪽이 한다."""
    stmt = update(RecommendationProfile).where(RecommendationProfile.email.is_not(None))
    if before is not None:
        stmt = stmt.where(RecommendationProfile.created_at < before)
    result = await session.execute(stmt.values(email=None))
    return cast(CursorResult, result).rowcount


def _parse_before(value: str) -> datetime:
    parsed = datetime.fromisoformat(value)
    if parsed.tzinfo is None:
        raise argparse.ArgumentTypeError("--before needs a timezone, e.g. +09:00")
    return parsed


async def run(before: datetime | None = None) -> int:
    """한 트랜잭션으로 지운다. 로그에는 지운 수만 남기고 이메일은 남기지 않는다."""
    engine = web_db.get_engine()  # WEB_DATABASE_URL/DATABASE_URL이 없으면 여기서 바로 실패한다
    try:
        async with web_db.transaction() as session:
            count = await purge_emails(session, before)
    finally:
        await engine.dispose()
    log.info("purge emails done count=%d", count)
    return count


def main(argv: list[str] | None = None) -> None:
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(description="앱 출시 안내 후 이메일 일괄 삭제")
    parser.add_argument("--before", type=_parse_before, default=None)
    asyncio.run(run(parser.parse_args(argv).before))


if __name__ == "__main__":
    main()
