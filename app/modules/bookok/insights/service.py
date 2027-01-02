"""AI 인사이트: 최근 기록의 분야 비중·평점으로 독서 습관을 요약하고 다음 분야를 권한다.

결과는 저장하지 않는다. LLM을 부르는 동안 DB 연결을 붙잡지 않으려고 트랜잭션을 닫은 뒤에 부른다.
장애이거나 답의 모양이 틀리면 대체 답을 만들지 않고 UpstreamUnavailable(503)로 알린다(AI 사서와
같다). 고민, 결과, 회원 id는 로그에 남기지 않는다.
"""

import logging
from uuid import UUID

from pydantic import ValidationError

from app.core import db
from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client

from . import prompt, repository
from .schemas import ReadingInsight

log = logging.getLogger(__name__)

TEMPERATURE = 0.5
MAX_TOKENS = 1500
TIMEOUT_SECONDS = 30.0


class NoRecords(Exception):
    """분석할 독서 기록이 없다. 409 no_records."""


async def create_insight(user_id: UUID, concern: str | None) -> ReadingInsight:
    async with db.transaction("api_core", user_id) as session:
        records = await repository.recent_records(session, user_id)
    if not records:
        raise NoRecords
    raw = await llm_client.chat_json(
        prompt.SYSTEM_PROMPT,
        prompt.user_prompt(records, concern),
        json_schema=prompt.INSIGHT_SCHEMA,
        schema_name="reading_insight",
        temperature=TEMPERATURE,
        max_tokens=MAX_TOKENS,
        timeout_seconds=TIMEOUT_SECONDS,
    )
    try:
        return ReadingInsight.model_validate(raw)
    except ValidationError:
        # 검증 오류에는 AI가 쓴 글이 들어 있어 이어 던지지 않는다
        log.warning("reading_insight_failed error=invalid_shape")
        raise UpstreamUnavailable("llm", "invalid_shape") from None
