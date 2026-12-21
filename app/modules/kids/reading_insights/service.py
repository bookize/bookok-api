"""자녀 독서 성향 분석(AI 코치 한마디 포함)과 4주 독서 플랜.

키즈 Edge `chat` expert 모드의 분석·코치 프롬프트(앱이 만들어 보내던 것)와 `reading-plan`을
대신한다. 프롬프트는 서버가 DB의 독서 기록으로 만든다.
- 결과는 저장하지 않는다. 예스24·AI를 부르는 동안 DB 연결을 붙잡지 않는다
- AI 장애(응답 없음·JSON 아님)는 503. JSON이지만 모양이 맞지 않으면 기본 결과를 준다(키즈 Edge와
  같다). 아이 이름은 AI에 보내지 않고 결과 글에서만 바꾼다
- 이름·관찰 기록·결과는 로그에 남기지 않는다
"""

from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from pydantic import ValidationError

from app.core.dates import today_kst
from app.integrations.llm import client as llm
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.display import display_title
from app.modules.kids import books, store
from app.modules.kids.kst import as_utc
from app.modules.kids.profile import PLACEHOLDER, child_age, display_name

from . import prompt, repository
from .schemas import KidsPlanRequest, KidsReadingAnalysis, KidsReadingPlan

ANALYSIS_BOOKS = 5
PLAN_LIST_BOOKS = 10
TEMPERATURE = 0.7
TIMEOUT_SECONDS = 30.0
_DIFFICULTY = {"쉬움": 1, "적당": 2, "어려움": 3}


class ChildNotFound(Exception):
    """자녀가 없거나 내 자녀가 아니다. 404 not_found."""


class NoReadBooks(Exception):
    """분석할 독서 기록이 없다. 409 no_read_books."""


async def _load(
    user_id: UUID, child_id: int
) -> tuple[repository.ChildInfo, list[repository.Record]]:
    async with store.transaction(user_id) as session:
        child = await repository.get_child(session, user_id, child_id)
        if child is None:
            raise ChildNotFound
        records = await repository.recent_records(session, user_id, child_id)
    return child, records


def _category(book: Yes24Book | None) -> str:
    """예스24 분류의 마지막 단계(예: '국내도서>어린이>과학' → '과학')."""
    if book is None or not book.source_category:
        return ""
    return book.source_category.replace("-", ">").split(">")[-1].strip()


async def _book_lines(records: list[repository.Record]) -> list[prompt.BookLine]:
    # 예스24 장애를 '책 없음'으로 읽으면 409나 모순된 프롬프트가 되니 503으로 올린다
    found = await books.lookup_books([r.isbn13 for r in records if r.isbn13], strict=True)
    lines = []
    for r in records:
        yes24 = found.get(r.isbn13) if r.isbn13 else None
        title = display_title(yes24.title) if yes24 else r.title
        if not title:
            continue  # 예스24 조회에 실패한 책은 제목을 모르니 뺀다
        lines.append(
            prompt.BookLine(
                title=title,
                category=_category(yes24),
                rating=r.rating,
                difficulty=r.difficulty,
                observations=prompt.observations(r.observation),
                intro=prompt.clean_intro(yes24.intro if yes24 else None),
            )
        )
    return lines


def _named(value: Any, name: str) -> Any:
    """결과 안의 모든 글에서 `{아이}`를 표시 이름으로 바꾼다."""
    if isinstance(value, str):
        return value.replace(PLACEHOLDER, name)
    if isinstance(value, list):
        return [_named(v, name) for v in value]
    if isinstance(value, dict):
        return {k: _named(v, name) for k, v in value.items()}
    return value


def _clamp(value: Any, low: int, high: int) -> Any:
    return min(max(value, low), high) if isinstance(value, int) else value


def _tidy_analysis(raw: dict[str, Any]) -> dict[str, Any]:
    """범위를 벗어난 점수만으로 결과 전체를 버리지 않게 0~100으로 맞춘다."""
    scores = raw.get("scores")
    if isinstance(scores, list):
        raw = {
            **raw,
            "scores": [
                {**s, "score": _clamp(s.get("score"), 0, 100)} if isinstance(s, dict) else s
                for s in scores
            ],
        }
    return raw


async def analyze(user_id: UUID, child_id: int) -> KidsReadingAnalysis:
    child, records = await _load(user_id, child_id)
    lines = (await _book_lines(records[: ANALYSIS_BOOKS * 2]))[:ANALYSIS_BOOKS]
    if not lines:
        raise NoReadBooks
    age = child_age(child.birthdate, child.age_group, today_kst())
    raw = await llm.chat_json(
        prompt.ANALYSIS_SYSTEM,
        prompt.analysis_prompt(age, lines),
        json_schema=prompt.ANALYSIS_SCHEMA,
        schema_name="reading_analysis",
        temperature=TEMPERATURE,
        max_tokens=1500,
        timeout_seconds=TIMEOUT_SECONDS,
    )
    name = display_name(child.name, child.nickname)
    try:
        result = KidsReadingAnalysis.model_validate(
            {**_tidy_analysis(_named(raw, name)), "basedOnBooks": len(lines)}
        )
    except ValidationError:
        return KidsReadingAnalysis(
            summary="이번에는 분석 결과를 만들지 못했어요. 잠시 후 다시 시도해 주세요.",
            scores=[],
            keywords=[],
            recommended_category="창작 · 문학",
            coaching_message="아이가 좋아하는 책을 함께 읽고 이야기를 나눠 보세요.",
            based_on_books=len(lines),
        )
    return result.model_copy(update={"keywords": result.keywords[:5]})


def plan_stats(records: list[repository.Record], now: datetime) -> prompt.PlanStats:
    month_ago = now - timedelta(days=30)
    count = len(records) or 1
    return prompt.PlanStats(
        total=len(records),
        monthly=sum(1 for r in records if as_utc(r.read_date) >= month_ago),
        avg_difficulty=sum(_DIFFICULTY.get(r.difficulty or "", 2) for r in records) / count,
        avg_rating=sum(r.rating or 3 for r in records) / count,
    )


async def plan(user_id: UUID, child_id: int, req: KidsPlanRequest) -> KidsReadingPlan:
    child, records = await _load(user_id, child_id)
    stats = plan_stats(records, datetime.now(UTC))
    recent = (await _book_lines(records[:PLAN_LIST_BOOKS]))[:PLAN_LIST_BOOKS]
    age = child_age(child.birthdate, child.age_group, today_kst())
    raw = await llm.chat_json(
        prompt.PLAN_SYSTEM,
        prompt.plan_prompt(age, stats, recent, req.keywords, req.missing_genres),
        json_schema=prompt.PLAN_SCHEMA,
        schema_name="reading_plan",
        temperature=TEMPERATURE,
        max_tokens=2000,
        timeout_seconds=TIMEOUT_SECONDS,
    )
    try:
        named = _named(raw, display_name(child.name, child.nickname))
        named["monthlyGoal"] = _clamp(named.get("monthlyGoal"), 1, 60)
        return KidsReadingPlan.model_validate(named)
    except ValidationError:
        return KidsReadingPlan(
            summary="개인화된 독서 계획을 만들지 못했어요. 잠시 후 다시 시도해 주세요.",
            monthly_goal=max(4, stats.monthly + 2),
            weekly_plans=[],
            tips=["꾸준한 독서 습관이 중요해요.", "아이와 함께 책을 읽어 보세요."],
            strength_areas=[],
            improvement_areas=list(req.missing_genres[:2]),
        )
