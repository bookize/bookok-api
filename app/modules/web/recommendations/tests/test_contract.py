"""단계 함수를 가짜로 바꿔 service.py의 연결·대체 규칙과 API 계약을 확인한다.

각 단계를 실제로 구현하면 그 단계의 테스트는 같은 폴더에 따로 둔다.
"""

import asyncio

import pytest
from fastapi.testclient import TestClient

from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client
from app.main import app
from app.modules.web.recommendations import candidates, explain, rank, repository
from app.modules.web.recommendations.schemas import (
    Book,
    Pick,
    Reason,
    RecommendRequest,
)
from app.modules.web.recommendations.service import recommend

BOOKS = [
    Book(
        isbn13=f"97911000000{i:02d}",
        title=f"책{i}",
        author="저자",
        publisher="출판사",
        cover_url="c",
        buy_url="b",
        pages=200,
    )
    for i in range(5)
]
REQ = RecommendRequest(concern="이직 고민")


@pytest.fixture
def fakes(monkeypatch):
    saved = {}

    async def search_queries(concern):
        saved["queries_from"] = concern
        return ["이직", "용기"]

    async def fetch_candidates(queries, k=30):
        saved["queries"] = queries
        return list(BOOKS), False

    async def rank_(concern, books_, n=3):
        return [Pick(book=b, score=0.9 - i / 10) for i, b in enumerate(reversed(books_))][:n]

    async def explain_(concern, picks):
        return [
            Reason(isbn13=p.book.isbn13, text=f"{p.book.title} 이유", type="llm") for p in picks
        ]

    async def save(request_id, req, picks, reasons, meta):
        saved.update(request_id=request_id, meta=meta, picks=picks, reasons=reasons)

    monkeypatch.setattr(candidates, "search_queries", search_queries)
    monkeypatch.setattr(candidates, "fetch_candidates", fetch_candidates)
    monkeypatch.setattr(rank, "rank", rank_)
    monkeypatch.setattr(explain, "explain", explain_)
    monkeypatch.setattr(repository, "save_recommendation", save)
    return saved


def test_normal_flow_uses_llm_rerank(fakes):
    res = asyncio.run(recommend(REQ))
    assert [i.isbn for i in res.items] == [BOOKS[4].isbn13, BOOKS[3].isbn13, BOOKS[2].isbn13]
    assert res.concern_applied is True
    assert fakes["meta"].selection == "llm_rerank"
    assert fakes["meta"].llm_model is not None
    assert fakes["request_id"] == res.request_id
    assert fakes["queries_from"] == "이직 고민"
    assert fakes["queries"] == ["이직", "용기"]


def test_search_query_failure_falls_back_to_concern_words(fakes, monkeypatch):
    async def broken(concern):
        raise UpstreamUnavailable("llm")

    monkeypatch.setattr(candidates, "search_queries", broken)
    res = asyncio.run(recommend(RecommendRequest(concern="이직을 고민하는 중")))
    assert len(res.items) == 3
    assert res.concern_applied is True
    assert fakes["queries"] == ["이직"]
    assert fakes["meta"].degraded == ["search_queries"]


def test_rank_failure_falls_back_to_search_order(fakes, monkeypatch):
    async def broken(concern, books_, n=3):
        raise UpstreamUnavailable("llm")

    monkeypatch.setattr(rank, "rank", broken)
    res = asyncio.run(recommend(REQ))
    assert [i.isbn for i in res.items] == [b.isbn13 for b in BOOKS[:3]]
    assert res.concern_applied is False
    assert fakes["meta"].selection == "search_order"
    assert fakes["meta"].degraded == ["llm_rerank"]
    assert all(p.score is None for p in fakes["picks"])


def test_partial_search_failure_marks_yes24_degraded(fakes, monkeypatch):
    async def partial(queries, k=30):
        return list(BOOKS), True

    monkeypatch.setattr(candidates, "fetch_candidates", partial)
    res = asyncio.run(recommend(REQ))
    assert len(res.items) == 3
    assert res.concern_applied is True
    assert fakes["meta"].degraded == ["yes24"]


def test_save_failure_still_returns_result(fakes, monkeypatch):
    async def broken(*args):
        raise RuntimeError("db down")

    monkeypatch.setattr(repository, "save_recommendation", broken)
    res = asyncio.run(recommend(REQ))
    assert len(res.items) == 3


def test_api_is_camel_case(fakes):
    body = (
        TestClient(app)
        .post(
            "/api/v1/recommendations",
            json={"concern": "고민"},
        )
        .json()
    )
    assert set(body) == {"requestId", "concernApplied", "items"}
    assert set(body["items"][0]) == {
        "isbn",
        "title",
        "author",
        "coverUrl",
        "pages",
        "reason",
        "reasonType",
        "buyUrl",
    }


def test_legacy_recommendations_route_sets_deprecation_header(fakes):
    res = TestClient(app).post(
        "/api/recommendations",
        json={"concern": "고민"},
    )
    assert res.status_code == 200
    assert res.headers["Deprecation"] == "true"
    assert set(res.json()) == {"requestId", "concernApplied", "items"}


@pytest.mark.parametrize(
    "payload",
    [
        {"concern": "고민"},
        # 예전 웹이 보내는 조건은 값이 무엇이든 무시한다(전환기 호환)
        {"ageGroup": "30", "kdc": ["1", "8"], "pageRange": "any", "concern": "고민"},
        {"ageGroup": "6", "kdc": ["1", "1"], "pageRange": "?", "concern": "고민"},
    ],
)
def test_old_condition_fields_are_ignored(fakes, payload):
    res = TestClient(app).post("/api/v1/recommendations", json=payload)
    assert res.status_code == 200
    assert fakes["queries_from"] == "고민"


@pytest.mark.parametrize(
    ("payload", "field"),
    [
        ({}, "concern"),
        ({"concern": ""}, "concern"),
        ({"concern": "   "}, "concern"),
        ({"concern": "\u00a0"}, "concern"),
        # pydantic trim(Unicode White_Space)은 못 지우지만 rank의 \s는 지우는 구분자 문자
        ({"concern": "\u001c"}, "concern"),
        ({"concern": "가" * 501}, "concern"),
    ],
)
def test_invalid_input_is_400(payload, field):
    res = TestClient(app).post("/api/v1/recommendations", json=payload)
    assert res.status_code == 400
    assert res.json() == {"error": "invalid_input", "field": field}


def test_upstream_failure_is_503(fakes, monkeypatch):
    async def broken(queries, k=30):
        raise UpstreamUnavailable("yes24")

    monkeypatch.setattr(candidates, "fetch_candidates", broken)
    res = TestClient(app).post("/api/v1/recommendations", json={"concern": "고민"})
    assert res.status_code == 503
    assert res.json() == {"error": "upstream_unavailable"}


def test_no_search_results_skips_rank_and_explain(fakes, monkeypatch):
    async def should_not_run(*args, **kwargs):
        raise AssertionError("rank/explain must not be called when there are no candidates")

    async def empty(queries, k=30):
        return [], False

    monkeypatch.setattr(candidates, "fetch_candidates", empty)
    monkeypatch.setattr(rank, "rank", should_not_run)
    monkeypatch.setattr(explain, "explain", should_not_run)

    res = asyncio.run(recommend(REQ))
    assert res.items == []
    assert res.concern_applied is True
    assert fakes["meta"].selection is None
    assert fakes["meta"].degraded == []
    assert fakes["meta"].llm_model is None


def test_zero_results_retries_once_with_broader_queries(fakes, monkeypatch):
    calls: list[list[str]] = []

    async def first_empty(queries, k=30):
        calls.append(list(queries))
        return ([] if len(calls) == 1 else list(BOOKS)), False

    async def two_word_queries(concern):
        return ["커리어 전환", "불안 심리"]

    monkeypatch.setattr(candidates, "search_queries", two_word_queries)
    monkeypatch.setattr(candidates, "fetch_candidates", first_empty)
    res = asyncio.run(recommend(REQ))
    assert calls == [["커리어 전환", "불안 심리"], ["커리어", "전환", "불안"]]
    assert len(res.items) == 3
    assert fakes["meta"].degraded == []


def test_broader_retry_outage_returns_empty_instead_of_503(fakes, monkeypatch):
    calls = 0

    async def empty_then_down(queries, k=30):
        nonlocal calls
        calls += 1
        if calls == 1:
            return [], False
        raise UpstreamUnavailable("yes24")

    async def two_word_queries(concern):
        return ["커리어 전환"]

    monkeypatch.setattr(candidates, "search_queries", two_word_queries)
    monkeypatch.setattr(candidates, "fetch_candidates", empty_then_down)
    res = asyncio.run(recommend(REQ))
    assert res.items == []
    assert fakes["meta"].degraded == ["yes24"]


def test_template_reason_marks_llm_degraded(fakes, monkeypatch):
    async def template_explain(concern, picks):
        return [Reason(isbn13=p.book.isbn13, text="템플릿 이유", type="template") for p in picks]

    monkeypatch.setattr(explain, "explain", template_explain)

    res = asyncio.run(recommend(REQ))
    assert len(res.items) == 3
    assert fakes["meta"].degraded == ["llm"]
    assert fakes["meta"].llm_model is not None  # rank 단계에서 LLM 리랭킹 모델이 사용됨


def test_malformed_json_returns_400_with_null_field():
    res = TestClient(app).post(
        "/api/v1/recommendations",
        content=b"{invalid json",
        headers={"Content-Type": "application/json"},
    )
    assert res.status_code == 400
    assert res.json() == {"error": "invalid_input", "field": None}


def test_missing_reason_falls_back_to_template_for_both_db_and_response(fakes, monkeypatch):
    async def partial_explain(concern, picks):
        return [Reason(isbn13=picks[0].book.isbn13, text="첫 책 이유", type="llm")]

    monkeypatch.setattr(explain, "explain", partial_explain)

    res = asyncio.run(recommend(REQ))
    assert len(res.items) == 3
    assert res.items[0].reason_type == "llm"
    assert res.items[1].reason_type == "template"
    assert res.items[2].reason_type == "template"
    assert [r.type for r in fakes["reasons"]] == ["llm", "template", "template"]
    assert fakes["meta"].degraded == ["llm"]


def test_save_failure_does_not_log_concern(fakes, monkeypatch, caplog):
    async def broken(*args):
        raise RuntimeError("[parameters: ('이직 고민 비밀 원문')]")

    monkeypatch.setattr(repository, "save_recommendation", broken)
    with caplog.at_level("ERROR"):
        res = asyncio.run(recommend(REQ))

    assert len(res.items) == 3
    assert "이직 고민" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_html_like_concern_does_not_degrade_rank(monkeypatch):
    saved = {}

    async def search_queries(concern):
        return ["검색어"]

    async def fetch_candidates(queries, k=30):
        return list(BOOKS), False

    async def fake_chat_json(system_prompt: str, user_prompt: str, **kwargs):
        return {"top_picks": [{"idx": 0, "fit": 3}, {"idx": 1, "fit": 2}, {"idx": 2, "fit": 2}]}

    async def explain_(concern, picks):
        return [
            Reason(isbn13=p.book.isbn13, text=f"{p.book.title} 이유", type="llm") for p in picks
        ]

    async def save(request_id, req, picks, reasons, meta):
        saved.update(meta=meta)

    monkeypatch.setattr(candidates, "search_queries", search_queries)
    monkeypatch.setattr(candidates, "fetch_candidates", fetch_candidates)
    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)
    monkeypatch.setattr(explain, "explain", explain_)
    monkeypatch.setattr(repository, "save_recommendation", save)

    req = RecommendRequest(concern="<b>")
    res = asyncio.run(recommend(req))

    assert res.concern_applied is True
    assert len(res.items) == 3
    assert saved["meta"].selection == "llm_rerank"
    assert saved["meta"].degraded == []


def test_low_relevance_template_reason_does_not_mark_llm_degraded(fakes, monkeypatch):
    async def mixed_rank(concern, books_, n=3):
        scores = [1.0, 0.7, explain.MIN_RELEVANCE_SCORE - 0.01]
        return [Pick(book=b, score=s) for b, s in zip(books_[:n], scores, strict=True)]

    async def mixed_explain(concern, picks):
        return [
            Reason(
                isbn13=p.book.isbn13,
                text="이유" if (p.score or 0) >= explain.MIN_RELEVANCE_SCORE else "템플릿 이유",
                type="llm" if (p.score or 0) >= explain.MIN_RELEVANCE_SCORE else "template",
            )
            for p in picks
        ]

    monkeypatch.setattr(rank, "rank", mixed_rank)
    monkeypatch.setattr(explain, "explain", mixed_explain)

    res = asyncio.run(recommend(REQ))
    assert len(res.items) == 3
    assert res.items[2].reason_type == "template"
    assert fakes["meta"].degraded == []
    assert fakes["meta"].llm_model is not None


def test_rank_failure_with_template_reason_only_marks_llm_rerank_degraded(fakes, monkeypatch):
    async def broken_rank(concern, books_, n=3):
        raise UpstreamUnavailable("llm")

    async def template_explain(concern, picks):
        return [Reason(isbn13=p.book.isbn13, text="템플릿 이유", type="template") for p in picks]

    monkeypatch.setattr(rank, "rank", broken_rank)
    monkeypatch.setattr(explain, "explain", template_explain)

    res = asyncio.run(recommend(REQ))
    assert res.concern_applied is False
    assert fakes["meta"].selection == "search_order"
    assert fakes["meta"].degraded == ["llm_rerank"]
    assert fakes["meta"].llm_model is None
