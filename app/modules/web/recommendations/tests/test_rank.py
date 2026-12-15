"""4단계 rank() 단위 테스트 (LLM 정밀 재순위, 가짜 chat_json 사용)."""

import asyncio
import json

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client
from app.modules.web.recommendations import rank as rank_module
from app.modules.web.recommendations.schemas import Book


def _make_book(
    idx: int,
    *,
    title: str | None = None,
    intro: str | None = "기본 책 소개입니다.",
    toc: str | None = "1장 시작",
    loan_count: int = 100,
) -> Book:
    return Book(
        isbn13=f"9791100000{idx:03d}",
        title=title if title is not None else f"도서 {idx}",
        author=f"저자 {idx}",
        publisher="테스트출판사",
        cover_url=f"https://example.com/{idx}.jpg",
        buy_url=f"https://example.com/{idx}",
        intro=intro,
        toc=toc,
        pages=250,
        loan_count=loan_count,
    )


def test_rank_sorts_by_fit_then_llm_order_and_uses_rerank_timeout(monkeypatch):
    books = [_make_book(0), _make_book(1), _make_book(2), _make_book(3)]
    captured: list[dict] = []

    async def fake_chat_json(system_prompt: str, user_prompt: str, **kwargs):
        captured.append({"system": system_prompt, "user": json.loads(user_prompt), **kwargs})
        return {
            "top_picks": [
                {"idx": 3, "fit": 2},
                {"idx": 1, "fit": 3},
                {"idx": 0, "fit": 2},
                {"idx": 2, "fit": 1},
            ]
        }

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    picks = asyncio.run(rank_module.rank("이직 고민", books, n=3))

    assert len(captured) == 1
    assert captured[0]["timeout_seconds"] == rank_module.RERANK_TIMEOUT_SECONDS
    assert captured[0]["max_retries"] == rank_module.RERANK_MAX_RETRIES
    assert captured[0]["temperature"] == 0.0
    assert [p.book.isbn13 for p in picks] == [
        books[1].isbn13,  # fit=3 (1.0)
        books[3].isbn13,  # fit=2 (0.7), LLM 먼저 출력
        books[0].isbn13,  # fit=2 (0.7), LLM 나중 출력
    ]
    assert [p.score for p in picks] == [1.0, 0.7, 0.7]


def test_rank_fills_remaining_slots_by_loan_count_with_zero_score(monkeypatch):
    books = [
        _make_book(0, loan_count=50),
        _make_book(1, loan_count=200),
        _make_book(2, loan_count=200),
        _make_book(3, loan_count=10),
    ]

    async def fake_chat_json(*args, **kwargs):
        return {"top_picks": [{"idx": 3, "fit": 3}]}

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    picks = asyncio.run(rank_module.rank("고민", books, n=3))
    assert [p.book.isbn13 for p in picks] == [
        books[3].isbn13,
        books[1].isbn13,
        books[2].isbn13,
    ]
    assert [p.score for p in picks] == [1.0, 0.0, 0.0]


def test_rank_handles_fewer_books_than_n_and_empty_books(monkeypatch):
    called = 0

    async def fake_chat_json(*args, **kwargs):
        nonlocal called
        called += 1
        return {"top_picks": [{"idx": 1, "fit": 3}, {"idx": 0, "fit": 1}]}

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    assert asyncio.run(rank_module.rank("고민", [], n=3)) == []
    assert asyncio.run(rank_module.rank("고민", [_make_book(0)], n=0)) == []
    assert asyncio.run(rank_module.rank("고민", [_make_book(0)], n=-1)) == []
    assert called == 0

    books = [_make_book(0), _make_book(1)]
    picks = asyncio.run(rank_module.rank("고민", books, n=3))
    assert [p.book.isbn13 for p in picks] == [books[1].isbn13, books[0].isbn13]
    assert [p.score for p in picks] == [1.0, 0.3]
    assert called == 1


def test_rank_cleans_html_and_truncates_inputs(monkeypatch):
    long_intro = "<p>" + ("가" * 500) + "</p>"
    long_toc = "<ul><li>" + ("나" * 300) + "</li></ul>"
    long_concern = "  <b>" + ("다" * 650) + "</b>  "
    books = [
        _make_book(0, title="소개 없는 책", intro=None, toc=None),
        _make_book(1, title="아몬드", intro=long_intro, toc=long_toc),
    ]
    captured_payload: list[dict] = []

    async def fake_chat_json(system_prompt: str, user_prompt: str, **kwargs):
        captured_payload.append(json.loads(user_prompt))
        return {"top_picks": [{"idx": 1, "fit": 3}, {"idx": 0, "fit": 2}]}

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    picks = asyncio.run(rank_module.rank(long_concern, books, n=2))
    assert len(picks) == 2
    payload = captured_payload[0]
    assert len(payload["concern"]) == 500
    assert payload["concern"].startswith("<b>")
    assert payload["books"][0]["intro"] == ""
    assert payload["books"][0]["toc"] == ""
    assert len(payload["books"][1]["intro"]) == rank_module.RERANK_INTRO_MAX_CHARS
    assert len(payload["books"][1]["toc"]) == rank_module.RERANK_TOC_MAX_CHARS
    assert "<" not in payload["books"][1]["intro"]


def test_rank_preserves_korean_angle_bracket_book_titles(monkeypatch):
    books = [
        _make_book(
            0,
            title="아몬드",
            intro="소설 &lt;아몬드&gt;와&nbsp;<밝은밤>을 잇는<br/><b>따뜻한</b> 성장 서사입니다.",
            toc="1장&nbsp;&lt;아몬드&gt; 이야기",
        )
    ]
    captured_payload: list[dict] = []

    async def fake_chat_json(system_prompt: str, user_prompt: str, **kwargs):
        captured_payload.append(json.loads(user_prompt))
        return {"top_picks": [{"idx": 0, "fit": 3}]}

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    picks = asyncio.run(rank_module.rank("성장 소설", books, n=1))
    assert len(picks) == 1
    book_payload = captured_payload[0]["books"][0]
    assert "<아몬드>" in book_payload["intro"]
    assert "<밝은밤>" in book_payload["intro"]
    assert "<br" not in book_payload["intro"]
    assert "<b>" not in book_payload["intro"]
    assert "&nbsp;" not in book_payload["intro"]


@pytest.mark.parametrize(
    "bad_response",
    [
        {"top_picks": []},
        {"top_picks": "not-a-list"},
        {"top_picks": [{"idx": 99, "fit": 3}, {"idx": -1, "fit": 2}]},
        {"top_picks": [{"idx": True, "fit": 3}, {"idx": 0, "fit": True}]},
        {"top_picks": [{"idx": 0, "fit": 9}]},
    ],
)
def test_rank_raises_upstream_unavailable_on_empty_or_invalid_response(monkeypatch, bad_response):
    books = [_make_book(0), _make_book(1)]

    async def fake_chat_json(*args, **kwargs):
        return bad_response

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)
    with pytest.raises(UpstreamUnavailable) as exc_info:
        asyncio.run(rank_module.rank("고민", books, n=2))
    assert exc_info.value.source == "llm"


def test_rank_ignores_duplicate_and_out_of_range_indices(monkeypatch):
    books = [_make_book(0), _make_book(1), _make_book(2)]

    async def fake_chat_json(*args, **kwargs):
        return {
            "top_picks": [
                {"idx": 99, "fit": 3},
                {"idx": 1, "fit": 3},
                {"idx": 1, "fit": 0},  # 중복 무시
                "invalid",
                {"idx": 2, "fit": 2},
            ]
        }

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)
    picks = asyncio.run(rank_module.rank("고민", books, n=3))
    assert [p.book.isbn13 for p in picks] == [
        books[1].isbn13,
        books[2].isbn13,
        books[0].isbn13,
    ]
    assert [p.score for p in picks] == [1.0, 0.7, 0.0]


def test_rank_propagates_upstream_error_without_logging_concern(monkeypatch, caplog):
    secret_concern = "절대 로그에 남으면 안 되는 비밀 고민"
    books = [_make_book(0)]

    async def failing_chat(*args, **kwargs):
        raise UpstreamUnavailable("llm", "APITimeoutError")

    monkeypatch.setattr(llm_client, "chat_json", failing_chat)
    with caplog.at_level("DEBUG"):
        with pytest.raises(UpstreamUnavailable) as exc_info:
            asyncio.run(rank_module.rank(secret_concern, books, n=1))

    assert exc_info.value.source == "llm"
    assert secret_concern not in caplog.text


def test_clean_text_strips_escaped_html_tags_while_keeping_korean_titles():
    from app.modules.web.recommendations._text import clean_text

    assert clean_text("&lt;b&gt;제목&lt;/b&gt;&lt;br/&gt;&lt;아몬드&gt;") == "제목 <아몬드>"


@pytest.mark.parametrize(
    ("raw_concern", "expected"),
    [
        ("<b>", "<b>"),
        ("  A<B   그리고\nC>D  ", "A<B 그리고 C>D"),
        ("&nbsp;", "&nbsp;"),
    ],
)
def test_rank_preserves_html_like_and_angle_bracket_concern(monkeypatch, raw_concern, expected):
    books = [_make_book(0)]
    captured_payload: list[dict] = []

    async def fake_chat_json(system_prompt: str, user_prompt: str, **kwargs):
        captured_payload.append(json.loads(user_prompt))
        return {"top_picks": [{"idx": 0, "fit": 3}]}

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    picks = asyncio.run(rank_module.rank(raw_concern, books, n=1))
    assert len(picks) == 1
    assert captured_payload[0]["concern"] == expected


@pytest.mark.parametrize("empty_concern", ["", "   \n\t "])
def test_rank_raises_value_error_on_empty_concern(monkeypatch, empty_concern):
    books = [_make_book(0)]
    called = 0

    async def should_not_call(*args, **kwargs):
        nonlocal called
        called += 1
        return {}

    monkeypatch.setattr(llm_client, "chat_json", should_not_call)

    with pytest.raises(ValueError, match="concern must not be empty"):
        asyncio.run(rank_module.rank(empty_concern, books, n=1))
    assert called == 0
