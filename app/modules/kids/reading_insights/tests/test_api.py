"""키즈 독서 성향 분석·4주 플랜 API. 메모리 SQLite, 예스24·AI는 가짜 응답, 데이터는 가짜 값만."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

import pytest

from app.core.books import Book
from app.core.config import settings
from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm
from app.modules.kids.conftest import ISBN_A, ISBN_B, ISBN_MISSING, add_child, auth
from app.modules.kids.models import Child, ReadBook
from app.modules.kids.reading_insights import prompt, service
from app.modules.kids.reading_insights.repository import Record

pytestmark = pytest.mark.usefixtures("kids_cloudsql")

ANALYSIS = {
    "summary": "{아이}는 **그림책**을 즐겨 읽어요.",
    "scores": [
        {"subject": s, "score": v}
        for s, v in zip(
            ("어휘력", "이해력", "상상력", "탐구심", "독서습관"), (70, 65, 120, 50, -3), strict=True
        )
    ],
    "keywords": ["우주", "공룡", "친구", "가족", "바다", "숲"],
    "recommendedCategory": "과학/자연",
    "coachingMessage": "{아이}와 과학 그림책을 함께 읽어 보세요.",
}
PLAN = {
    "summary": "{아이}의 4주 계획이에요.",
    "monthlyGoal": 99,
    "weeklyPlans": [
        {
            "week": w,
            "theme": f"{w}주 주제",
            "goals": ["두 권 읽기"],
            "recommendedBooks": [{"genre": "과학", "suggestion": "곤충 그림책", "reason": "흥미"}],
            "activities": ["{아이}와 그림 그리기"],
        }
        for w in range(1, 5)
    ],
    "tips": ["매일 10분"],
    "strengthAreas": ["그림책"],
    "improvementAreas": ["과학"],
}


def analysis_url(child_id: int) -> str:
    return f"/api/v1/kids/children/{child_id}/reading-analysis"


def plan_url(child_id: int) -> str:
    return f"/api/v1/kids/children/{child_id}/reading-plan"


class Upstream:
    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.answer: dict[str, Any] = ANALYSIS
        self.down = False


@pytest.fixture
def upstream(monkeypatch) -> Upstream:
    up = Upstream()

    async def chat_json(system, user, **kwargs):
        up.calls.append({"system": system, "user": user, **kwargs})
        if up.down:
            raise UpstreamUnavailable("llm", "down")
        return up.answer

    monkeypatch.setattr(llm, "chat_json", chat_json)
    return up


def seed(memory_db, parent: UUID, child_id: int) -> None:
    async def run():
        async with memory_db() as s:
            child = await s.get(Child, child_id)
            assert child is not None
            child.birthdate = date(2018, 1, 1)
            a = Book(isbn13=ISBN_A, category_code="CHILD_YA")
            b = Book(isbn13=ISBN_B, category_code="CHILD_YA")
            missing = Book(isbn13=ISBN_MISSING, category_code="CHILD_YA")
            manual = Book(title="직접 넣은 책", category_code="CHILD_YA", created_by=parent)
            s.add_all([a, b, missing, manual])
            await s.flush()
            now = datetime.now(UTC)
            s.add_all(
                [
                    ReadBook(
                        user_id=parent,
                        child_id=child_id,
                        book_id=a.id,
                        rating=5,
                        difficulty_rating="쉬움",
                        observation_data={"interest": "끝까지 집중함", "fluency": " "},
                        read_date=now - timedelta(days=1),
                    ),
                    ReadBook(
                        user_id=parent,
                        child_id=child_id,
                        book_id=missing.id,
                        read_date=now - timedelta(days=2),
                    ),
                    ReadBook(
                        user_id=parent,
                        child_id=child_id,
                        book_id=manual.id,
                        rating=3,
                        difficulty_rating="어려움",
                        read_date=now - timedelta(days=3),
                    ),
                    ReadBook(
                        user_id=parent,
                        child_id=child_id,
                        book_id=b.id,
                        read_date=now - timedelta(days=60),
                    ),
                    ReadBook(
                        user_id=parent,
                        child_id=child_id,
                        observation_data={"is_challenge": True, "book_title": "챌린지 책"},
                    ),
                ]
            )
            await s.commit()

    asyncio.run(run())


def test_analysis_from_records_without_name(client, parent, upstream, memory_db):
    child_id = add_child(client, parent, "다온")
    seed(memory_db, parent, child_id)
    resp = client.post(analysis_url(child_id), headers=auth(parent))
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["summary"] == "다온는 **그림책**을 즐겨 읽어요."
    assert body["coachingMessage"] == "다온와 과학 그림책을 함께 읽어 보세요."
    assert [s["score"] for s in body["scores"]] == [70, 65, 100, 50, 0]  # 범위 밖은 맞춘다
    assert body["keywords"] == ["우주", "공룡", "친구", "가족", "바다"]
    assert body["recommendedCategory"] == "과학/자연"
    assert body["basedOnBooks"] == 3  # 예스24에 없는 책·챌린지는 뺀다

    call = upstream.calls[0]
    assert "다온" not in str(call)  # 이름은 AI에 보내지 않는다
    assert call["schema_name"] == "reading_analysis"
    user = call["user"]
    assert "1. 가짜 그림책 (그림책)" in user
    assert "부모 관찰(흥미): 끝까지 집중함" in user
    assert "읽기 유창성" not in user  # 빈 관찰은 뺀다
    assert "직접 넣은 책" in user
    assert "두 번째 책 (소설)" in user
    assert "챌린지 책" not in user


def test_analysis_without_records_is_409(client, parent, upstream):
    child_id = add_child(client, parent)
    resp = client.post(analysis_url(child_id), headers=auth(parent))
    assert (resp.status_code, resp.json()) == (409, {"error": "no_read_books"})
    assert upstream.calls == []


def test_analysis_bad_shape_falls_back(client, parent, upstream, memory_db):
    child_id = add_child(client, parent)
    seed(memory_db, parent, child_id)
    upstream.answer = {**ANALYSIS, "recommendedCategory": "만화"}
    body = client.post(analysis_url(child_id), headers=auth(parent)).json()
    assert body["scores"] == []
    assert body["basedOnBooks"] == 3
    assert body["recommendedCategory"] == "창작 · 문학"


def test_plan_uses_stats_and_request(client, parent, upstream, memory_db):
    child_id = add_child(client, parent, "다온")
    seed(memory_db, parent, child_id)
    upstream.answer = PLAN
    resp = client.post(
        plan_url(child_id),
        json={"keywords": [" 우주 "], "missingGenres": ["과학/자연"]},
        headers=auth(parent),
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["summary"] == "다온의 4주 계획이에요."
    assert body["monthlyGoal"] == 60
    assert body["weeklyPlans"][0]["activities"] == ["다온와 그림 그리기"]
    assert body["weeklyPlans"][0]["recommendedBooks"][0]["suggestion"] == "곤충 그림책"

    call = upstream.calls[0]
    assert "다온" not in str(call)
    user = call["user"]
    assert "최근 읽은 책 수: 4권" in user
    assert "최근 한 달 독서량: 3권" in user
    assert "평균 난이도: 2.0" in user  # 쉬움 1, 어려움 3, 미평가 2·2
    assert "평균 별점: 3.5/5" in user  # 5, 3, 미평가 3·3
    assert "## AI 분석 키워드\n우주" in user
    assert "## 부족한 장르\n과학/자연" in user


def test_plan_without_records_and_fallback(client, parent, upstream):
    child_id = add_child(client, parent)
    upstream.answer = {"summary": "x"}
    resp = client.post(
        plan_url(child_id), json={"missingGenres": ["과학", "역사", "예술"]}, headers=auth(parent)
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["monthlyGoal"] == 4
    assert body["weeklyPlans"] == []
    assert body["improvementAreas"] == ["과학", "역사"]
    assert "기록 없음" in upstream.calls[0]["user"]


@pytest.mark.parametrize(
    "payload",
    [{"keywords": ["가" * 31]}, {"keywords": [" "]}, {"missingGenres": ["a"] * 11}],
)
def test_plan_invalid_input(client, parent, upstream, payload):
    child_id = add_child(client, parent)
    assert client.post(plan_url(child_id), json=payload, headers=auth(parent)).status_code == 400
    assert upstream.calls == []


def test_llm_down_is_503(client, parent, upstream, memory_db):
    child_id = add_child(client, parent)
    seed(memory_db, parent, child_id)
    upstream.down = True
    for resp in (
        client.post(analysis_url(child_id), headers=auth(parent)),
        client.post(plan_url(child_id), json={}, headers=auth(parent)),
    ):
        assert (resp.status_code, resp.json()) == (503, {"error": "upstream_unavailable"})


def test_yes24_down_is_503_not_409(client, parent, upstream, memory_db, yes24):
    child_id = add_child(client, parent)
    seed(memory_db, parent, child_id)
    yes24.down = True
    for resp in (
        client.post(analysis_url(child_id), headers=auth(parent)),
        client.post(plan_url(child_id), json={}, headers=auth(parent)),
    ):
        assert (resp.status_code, resp.json()) == (503, {"error": "upstream_unavailable"})
    assert upstream.calls == []


def test_other_parent_is_404(client, parent, upstream):
    child_id = add_child(client, parent)
    other = auth(uuid4())
    for resp in (
        client.post(analysis_url(child_id), headers=other),
        client.post(plan_url(child_id), json={}, headers=other),
    ):
        assert (resp.status_code, resp.json()) == (404, {"error": "not_found"})
    assert upstream.calls == []


def test_rate_limits_are_separate(client, upstream):
    user = uuid4()
    child_id = add_child(client, user)
    upstream.answer = PLAN
    for _ in range(20):
        assert client.post(plan_url(child_id), json={}, headers=auth(user)).status_code == 200
    assert client.post(plan_url(child_id), json={}, headers=auth(user)).status_code == 429
    assert client.post(analysis_url(child_id), headers=auth(user)).status_code == 409


def test_disabled_is_503(client, parent, upstream, monkeypatch):
    monkeypatch.setattr(settings, "kids_cloudsql_enabled", False)
    assert client.post(analysis_url(1), headers=auth(parent)).status_code == 503
    assert client.post(plan_url(1), json={}, headers=auth(parent)).status_code == 503
    assert upstream.calls == []


def test_clean_intro_and_stats():
    assert prompt.clean_intro("<p>우주\n<b>탐험</b></p>" + "가" * 400) == "우주 탐험 " + "가" * 294
    now = datetime(2026, 12, 21, tzinfo=UTC)
    record = Record(now - timedelta(days=31), None, "책", None, None, None)
    stats = service.plan_stats([record], now)
    assert (stats.total, stats.monthly, stats.avg_difficulty, stats.avg_rating) == (1, 0, 2, 3)
