"""AI 사서 채팅. 회원의 독서 기록 요약을 맥락으로 LLM에 묻고 답을 돌려준다.

대화는 저장하지 않는다(#70 결정). 요약은 DB에서 읽고, LLM을 부르는 동안에는 DB 연결을 붙잡지
않으려고 트랜잭션을 닫은 뒤에 부른다. LLM 장애는 대체 답을 만들지 않고 UpstreamUnavailable(503)로
알린다(지어낸 답을 사서의 말로 보내지 않는다). 대화 내용과 회원 id는 로그에 남기지 않는다.
"""

from uuid import UUID

from app.core import db
from app.core.dates import today_kst
from app.integrations.llm import client as llm_client

from . import prompt, repository
from .schemas import SendMessageRequest

REPLY_MAX_TOKENS = 500
REPLY_TEMPERATURE = 0.5
REPLY_TIMEOUT_SECONDS = 20.0


async def reply(user_id: UUID, req: SendMessageRequest) -> str:
    async with db.transaction("api_core", user_id) as session:
        summary = await repository.reading_summary(session, user_id, today_kst().year)
    return await llm_client.chat_text(
        prompt.build_messages(summary, req.history, req.message),
        temperature=REPLY_TEMPERATURE,
        max_tokens=REPLY_MAX_TOKENS,
        timeout_seconds=REPLY_TIMEOUT_SECONDS,
    )
