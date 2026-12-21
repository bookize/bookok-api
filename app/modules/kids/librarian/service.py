"""키즈 AI 사서 채팅과 고민 상담(키즈 Edge `chat`의 사서 모드·상담 모드 대체).

- 대화는 저장하지 않는다. 예스24·LLM을 부르는 동안 DB 연결을 붙잡지 않는다
- LLM 장애는 대체 답을 만들지 않고 UpstreamUnavailable(503)로 알린다(성인 AI 사서와 같다)
- 아이 이름은 LLM에 보내지 않는다. 질문·대화·답·이름·회원 id는 로그에 남기지 않는다
"""

import re
from datetime import date
from uuid import UUID

from app.core.dates import today_kst
from app.integrations.llm import client as llm
from app.integrations.yes24.display import display_title
from app.modules.kids import books, store

from . import grounding, prompt, repository
from .schemas import KidsConsultRequest, KidsLibrarianReply, KidsLibrarianRequest

REPLY_TEMPERATURE = 0.7
REPLY_MAX_TOKENS = 1000
REPLY_TIMEOUT_SECONDS = 20.0
DEFAULT_CHILD_NAME = "우리 아이"

# 생년월일이 없을 때 연령 구분으로 정하는 나이(구간의 가운데쯤)
_AGE_BY_GROUP = {"영아": 3, "유아": 6, "초등저학년": 8, "초등고학년": 11}
_NAME_STRIP = re.compile(r"[\x00-\x1f\x7f<>&\"'`\[\]()*_#|\\]")


class ChildNotFound(Exception):
    """자녀가 없거나 내 자녀가 아니다. 404 not_found."""


async def _ask(turns: list[llm.ChatTurn]) -> str:
    return await llm.chat_text(
        turns,
        temperature=REPLY_TEMPERATURE,
        max_tokens=REPLY_MAX_TOKENS,
        timeout_seconds=REPLY_TIMEOUT_SECONDS,
    )


async def reply(req: KidsLibrarianRequest) -> KidsLibrarianReply:
    candidates = await grounding.find_candidates([grounding.search_query(req.message)])
    turns = prompt.librarian_messages(
        grounding.render_candidates(candidates), req.history, req.message
    )
    text, picked = grounding.split_reply(await _ask(turns), candidates)
    return KidsLibrarianReply(reply=text, books=picked)


def child_age(birthdate: date | None, age_group: str | None, today: date) -> int | None:
    if birthdate is not None:
        before_birthday = (today.month, today.day) < (birthdate.month, birthdate.day)
        return max(0, today.year - birthdate.year - before_birthday)
    return _AGE_BY_GROUP.get(age_group or "")


def age_query(age: int | None) -> str:
    """나이에 맞는 기본 검색어. 고민 글만으로는 책이 잘 나오지 않아 함께 찾는다."""
    if age is not None and age <= 6:
        return "유아 인기 그림책"
    if age is None or age <= 9:
        return "초등 저학년 추천 동화"
    return "초등 고학년 추천 도서"


def _child_name(profile: repository.ChildProfile) -> str:
    raw = profile.nickname or profile.name or ""
    return _NAME_STRIP.sub("", raw).strip()[:20] or DEFAULT_CHILD_NAME


async def consult(user_id: UUID, child_id: int, req: KidsConsultRequest) -> KidsLibrarianReply:
    async with store.transaction(user_id) as session:
        profile = await repository.child_profile(session, user_id, child_id)
    if profile is None:
        raise ChildNotFound
    found = await books.lookup_books([b.isbn13 for b in profile.recent if b.isbn13])
    titles = [
        display_title(found[b.isbn13].title) if b.isbn13 and b.isbn13 in found else b.title
        for b in profile.recent
    ]
    age = child_age(profile.birthdate, profile.age_group, today_kst())
    candidates = await grounding.find_candidates(
        [grounding.search_query(req.question), age_query(age)]
    )
    turns = prompt.consult_messages(
        prompt.render_profile(age, profile.total_books, [t for t in titles if t]),
        grounding.render_candidates(candidates),
        req.question,
    )
    text, picked = grounding.split_reply(await _ask(turns), candidates)
    return KidsLibrarianReply(
        reply=text.replace(prompt.PLACEHOLDER, _child_name(profile)), books=picked
    )
