"""AI 인사이트(#127): AI에 보내는 내용, 기록 없음 409, 장애 503, 한도, 로그.

메모리 SQLite와 테스트 키를 쓴다. LLM은 `chat_json` 대역이라 실제 호출이 없다.
"""

import logging
from itertools import count
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client
from app.main import app
from app.modules.bookok.insights import repository
from tests.auth_tokens import firebase_token

pytestmark = pytest.mark.usefixtures("auth_settings", "memory_db")

client = TestClient(app)
_uids = count(1)
URL = "/api/v1/reading-records/insight"
ANSWER = {
    "headline": "소설을 꾸준히 읽고 있어요",
    "summary": "최근 기록은 소설이 많아요.",
    "suggestedCategory": "HISTORY",
    "detailedReport": "소설의 비중이 높고 평점도 좋아요.",
    "recommendedPrompt": "소설처럼 읽히는 역사책이 궁금해요",
}


def member() -> dict[str, str]:
    return {"Authorization": f"Bearer {firebase_token(f'insightUid{next(_uids):04d}')}"}


@pytest.fixture
def llm(monkeypatch):
    """chat_json 대역. 받은 프롬프트를 기록하고 `answer`를 돌려준다. `down`이면 장애를 낸다."""
    state = SimpleNamespace(calls=[], answer=dict(ANSWER), down=False)

    async def chat_json(system: str, user: str, **options: Any) -> dict[str, Any]:
        state.calls.append(SimpleNamespace(system=system, user=user, options=options))
        if state.down:
            raise UpstreamUnavailable("llm", "test")
        return state.answer

    monkeypatch.setattr(llm_client, "chat_json", chat_json)
    return state


def read(headers, category: str, rating: float, *days: str, **extra: Any) -> None:
    book = client.post(
        "/api/v1/manual-books",
        json={"title": "비밀 제목", "category": category},
        headers=headers,
    )
    for day in days:
        body = {"bookId": book.json()["id"], "readDate": day, "rating": rating, **extra}
        resp = client.post("/api/v1/reading-records", json=body, headers=headers)
        assert resp.status_code == 201, resp.text


def ask(headers, **body: Any):
    return client.post(URL, json=body, headers=headers)


@pytest.fixture
def reader():
    h = member()
    read(h, "NOVEL", 4, "2026-01-01", "2026-01-02", review="비밀 후기")
    read(h, "NOVEL", 3.5, "2026-01-03", categoryOverride="SCIENCE")
    return h


def test_insight_comes_from_the_ai(llm, reader) -> None:
    resp = ask(reader)
    assert (resp.status_code, resp.json()) == (200, ANSWER)
    assert client.post(URL, headers=reader).status_code == 200  # 본문 없이도 부를 수 있다


def test_ai_gets_shares_ratings_and_concern_but_no_titles_or_reviews(llm, reader) -> None:
    assert ask(reader, concern="  집중이 안 돼요  ").status_code == 200
    (call,) = llm.calls
    assert call.user == (
        "## 최근 독서 기록 3건\n"
        "평균 평점: 3.8점(5점 만점)\n"
        "분야 비중:\n"
        "- 소설: 2건(67%)\n"
        "- 과학: 1건(33%)\n\n"
        "## 회원이 적은 고민\n집중이 안 돼요"
    )
    assert "집중이 안 돼요" not in call.system  # 회원의 글이 규칙에 섞이지 않는다
    assert "비밀" not in call.system + call.user


@pytest.mark.parametrize("concern", [None, "", "   "])
def test_concern_is_optional(llm, reader, concern) -> None:
    assert ask(reader, concern=concern).status_code == 200
    assert "고민" not in llm.calls[-1].user


def test_only_the_latest_records_are_used(llm, monkeypatch) -> None:
    assert repository.MAX_RECORDS == 30
    monkeypatch.setattr(repository, "MAX_RECORDS", 2)  # 기록 등록 한도(분당 30회) 안에서 본다
    h = member()
    read(h, "ART", 1, "2025-01-01")
    read(h, "NOVEL", 5, "2026-01-01", "2026-01-02")
    assert ask(h).status_code == 200
    assert "최근 독서 기록 2건" in llm.calls[-1].user
    assert "예술" not in llm.calls[-1].user


def test_no_records_is_409_and_never_calls_the_ai(llm, reader) -> None:
    resp = ask(member())  # 다른 회원(reader)의 기록은 보이지 않는다
    assert (resp.status_code, resp.json()) == (409, {"error": "no_records"})
    assert llm.calls == []


@pytest.mark.parametrize(
    "broken",
    [
        {"suggestedCategory": "없는 분야"},
        {"headline": "  "},
        {"summary": None},
    ],
)
def test_malformed_answer_is_503_and_not_logged(llm, reader, caplog, broken) -> None:
    llm.answer = {**ANSWER, "detailedReport": "은밀한 리포트", **broken}
    with caplog.at_level(logging.DEBUG):
        resp = ask(reader)
    assert (resp.status_code, resp.json()) == (503, {"error": "upstream_unavailable"})
    assert "은밀한" not in caplog.text


def test_ai_outage_is_503_and_the_concern_is_not_logged(llm, reader, caplog) -> None:
    llm.down = True
    with caplog.at_level(logging.DEBUG):
        resp = ask(reader, concern="아주 은밀한 고민")
    assert (resp.status_code, resp.json()) == (503, {"error": "upstream_unavailable"})
    assert "은밀한" not in caplog.text


@pytest.mark.parametrize("concern", ["가" * 501, 123])
def test_bad_concern_is_rejected_before_the_ai(llm, reader, concern) -> None:
    resp = ask(reader, concern=concern)
    assert (resp.status_code, resp.json()) == (400, {"error": "invalid_input", "field": "concern"})
    assert llm.calls == []


def test_the_21st_request_in_ten_minutes_is_refused(llm, reader) -> None:
    for _ in range(20):
        assert ask(reader).status_code == 200
    resp = ask(reader)
    assert (resp.status_code, resp.json()) == (429, {"error": "rate_limited", "reason": "minute"})
    assert len(llm.calls) == 20


def test_login_is_required(llm) -> None:
    resp = client.post(URL, json={})
    assert (resp.status_code, resp.json()) == (401, {"error": "unauthorized"})
