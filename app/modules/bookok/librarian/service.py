"""AI 사서 채팅. 회원의 독서 기록 요약이나 예스24에서 찾은 후보 도서를 맥락으로 LLM에 묻고 답한다.

책을 찾아 달라는 말이면 독서 기록을 읽지 않고 대화만 보고 책을 고른다(#129). 검색어를 뽑지 못해 그런
말인지 알 수 없을 때도 읽지 않는다. 요약을 함께 주고 쓰지 말라고 부탁하면 지켜지는지 보장할 수
없어서 LLM에 아예 보내지 않는다. 그 밖의 말에는 요약을 준다.

대화는 저장하지 않는다(#70 결정). 요약은 DB에서 읽고, 예스24·LLM을 부르는 동안에는 DB 연결을 붙잡지
않으려고 트랜잭션을 닫은 뒤에 부른다. 답에 쓸 LLM이 장애면 대체 답을 만들지 않고
UpstreamUnavailable(503)로 알린다(지어낸 답을 사서의 말로 보내지 않는다). 책을 찾는 단계(검색어
생성·예스24)가 장애면 책 없이 답한다(#129). 대화 내용과 회원 id는 로그에 남기지 않는다.
"""

from uuid import UUID

from app.core import db
from app.core.dates import today_kst
from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client

from . import grounding, prompt, repository
from .schemas import LibrarianReply, SendMessageRequest

# 책 이름·ISBN 태그까지 쓸 만큼(400자 답 + 태그 한 줄)이다. 태그가 잘려도 grounding이 지운다
REPLY_MAX_TOKENS = 700
REPLY_TEMPERATURE = 0.5
REPLY_TIMEOUT_SECONDS = 20.0


async def _plan_queries(req: SendMessageRequest) -> list[str] | None:
    """예스24 검색어. 책을 찾아 달라는 말이 아니면 빈 목록, 검색어를 뽑지 못하면 None이다."""
    try:
        return await grounding.plan_queries(req.history, req.message)
    except UpstreamUnavailable:
        return None


async def _reading_summary(user_id: UUID) -> repository.ReadingSummary:
    async with db.transaction("api_core", user_id) as session:
        return await repository.reading_summary(session, user_id, today_kst().year)


async def reply(user_id: UUID, req: SendMessageRequest) -> LibrarianReply:
    queries = await _plan_queries(req)
    candidates = await grounding.find_candidates(queries or [], req.history)
    # 책을 찾아 달라는 말이 아닐 때(빈 목록)만 기록을 읽는다. 검색어를 못 뽑았으면(None) 책을 찾아
    # 달라는 말일 수 있어 읽지 않는다
    summary = await _reading_summary(user_id) if queries == [] else None
    text = await llm_client.chat_text(
        prompt.build_messages(
            summary,
            grounding.render_candidates(candidates, searched=bool(queries)),
            req.history,
            req.message,
        ),
        temperature=REPLY_TEMPERATURE,
        max_tokens=REPLY_MAX_TOKENS,
        timeout_seconds=REPLY_TIMEOUT_SECONDS,
    )
    content, books = grounding.split_reply(text, candidates)
    if not content:
        # 태그만 보냈거나 빈 답이다. 빈 말풍선 아래 카드만 보내지 않고 AI 장애처럼 알린다
        raise UpstreamUnavailable("llm", "empty_reply")
    return LibrarianReply(content=content, books=books)
