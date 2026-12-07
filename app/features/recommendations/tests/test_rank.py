"""4단계 rank() 단위 테스트 (가짜 임베딩 사용)."""

import asyncio

import pytest

from app.core.errors import UpstreamUnavailable
from app.features.recommendations import rank as rank_module
from app.features.recommendations.schemas import Book
from app.integrations.llm import client as llm_client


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


def test_rank_sorts_by_cosine_similarity_in_single_batch(monkeypatch):
    books = [_make_book(0), _make_book(1), _make_book(2), _make_book(3)]
    calls: list[list[str]] = []

    async def fake_embed(texts: list[str], **kwargs):
        calls.append(texts)
        return [
            [1.0, 0.0],  # concern
            [0.2, 0.98],  # book 0 (~0.20)
            [0.9, 0.1],  # book 1 (~0.994)
            [0.0, 1.0],  # book 2 (0.0)
            [0.7, 0.7],  # book 3 (~0.707)
        ]

    monkeypatch.setattr(llm_client, "embed", fake_embed)

    picks = asyncio.run(rank_module.rank("이직 고민", books, n=3))

    assert len(calls) == 1
    assert len(calls[0]) == 1 + len(books)
    assert [p.book.isbn13 for p in picks] == [
        books[1].isbn13,
        books[3].isbn13,
        books[0].isbn13,
    ]
    assert picks[0].score is not None
    assert picks[0].score == pytest.approx(0.9 / (0.82**0.5))
    assert picks[1].score == pytest.approx(0.7 / (0.98**0.5))


def test_rank_tiebreaks_by_loan_count_then_input_order(monkeypatch):
    books = [
        _make_book(0, loan_count=50),
        _make_book(1, loan_count=200),
        _make_book(2, loan_count=200),
        _make_book(3, loan_count=10),
    ]

    async def fake_embed(texts: list[str], **kwargs):
        return [
            [1.0, 0.0],
            [0.8, 0.6],
            [0.8, 0.6],
            [0.8, 0.6],
            [0.1, 0.9],
        ]

    monkeypatch.setattr(llm_client, "embed", fake_embed)

    picks = asyncio.run(rank_module.rank("고민", books, n=3))
    assert [p.book.isbn13 for p in picks] == [
        books[1].isbn13,
        books[2].isbn13,
        books[0].isbn13,
    ]


def test_rank_handles_fewer_books_than_n_and_empty_books(monkeypatch):
    called = 0

    async def fake_embed(texts: list[str], **kwargs):
        nonlocal called
        called += 1
        return [[1.0, 0.0], [0.6, 0.8], [1.0, 0.0]]

    monkeypatch.setattr(llm_client, "embed", fake_embed)

    assert asyncio.run(rank_module.rank("고민", [], n=3)) == []
    assert called == 0

    books = [_make_book(0), _make_book(1)]
    picks = asyncio.run(rank_module.rank("고민", books, n=3))
    assert [p.book.isbn13 for p in picks] == [books[1].isbn13, books[0].isbn13]
    assert called == 1


def test_rank_keeps_books_without_intro_and_truncates_html_inputs(monkeypatch):
    long_intro = "<p>" + ("가" * 900) + "</p>"
    long_toc = "<ul><li>" + ("나" * 500) + "</li></ul>"
    long_concern = "  <b>" + ("다" * 650) + "</b>  "
    books = [
        _make_book(0, title="소개 없는 책", intro=None, toc=None),
        _make_book(1, title="긴 책", intro=long_intro, toc=long_toc),
    ]
    captured_texts: list[str] = []

    async def fake_embed(texts: list[str], **kwargs):
        captured_texts.extend(texts)
        return [[1.0, 0.0], [0.5, 0.5], [0.9, 0.1]]

    monkeypatch.setattr(llm_client, "embed", fake_embed)

    picks = asyncio.run(rank_module.rank(long_concern, books, n=2))
    assert len(picks) == 2
    assert len(captured_texts[0]) == 500
    assert captured_texts[0].startswith("<b>")
    assert captured_texts[1] == "제목: 소개 없는 책"
    assert len(captured_texts[2]) <= 1000
    assert "<" not in captured_texts[2]
    assert "가" * 700 in captured_texts[2]
    assert "가" * 701 not in captured_texts[2]
    assert "나" * 300 not in captured_texts[2]  # 제목·소개 포함 총 1000자 제한 적용


def test_rank_preserves_korean_angle_bracket_book_titles(monkeypatch):
    books = [
        _make_book(
            0,
            title="아몬드",
            intro="소설 &lt;아몬드&gt;와&nbsp;<밝은밤>을 잇는<br/><b>따뜻한</b> 성장 서사입니다.",
            toc="1장&nbsp;&lt;아몬드&gt; 이야기",
        )
    ]
    captured_texts: list[str] = []

    async def fake_embed(texts: list[str], **kwargs):
        captured_texts.extend(texts)
        return [[1.0, 0.0], [0.9, 0.1]]

    monkeypatch.setattr(llm_client, "embed", fake_embed)

    picks = asyncio.run(rank_module.rank("성장 소설", books, n=1))
    assert len(picks) == 1
    assert "<아몬드>" in captured_texts[1]
    assert "<밝은밤>" in captured_texts[1]
    assert "<br" not in captured_texts[1]
    assert "<b>" not in captured_texts[1]
    assert "&nbsp;" not in captured_texts[1]


def test_rank_defends_against_zero_vectors_and_propagates_errors(monkeypatch):
    books = [_make_book(0), _make_book(1)]

    async def zero_book_embed(texts: list[str], **kwargs):
        return [[1.0, 0.0], [0.0, 0.0], [0.5, 0.5]]

    monkeypatch.setattr(llm_client, "embed", zero_book_embed)
    picks = asyncio.run(rank_module.rank("고민", books, n=2))
    assert picks[0].book.isbn13 == books[1].isbn13
    assert picks[1].score == -1.0

    async def zero_query_embed(texts: list[str], **kwargs):
        return [[0.0, 0.0], [1.0, 0.0], [0.5, 0.5]]

    monkeypatch.setattr(llm_client, "embed", zero_query_embed)
    with pytest.raises(UpstreamUnavailable) as exc_info:
        asyncio.run(rank_module.rank("고민", books, n=2))
    assert exc_info.value.source == "embedding"

    async def failing_embed(texts: list[str], **kwargs):
        raise UpstreamUnavailable("embedding", "timeout")

    monkeypatch.setattr(llm_client, "embed", failing_embed)
    with pytest.raises(UpstreamUnavailable) as exc_info2:
        asyncio.run(rank_module.rank("고민", books, n=2))
    assert exc_info2.value.source == "embedding"


def test_rank_does_not_log_concern(monkeypatch, caplog):
    secret_concern = "절대 로그에 남으면 안 되는 비밀 고민"
    books = [_make_book(0)]

    async def failing_embed(texts: list[str], **kwargs):
        raise UpstreamUnavailable("embedding", "APITimeoutError")

    monkeypatch.setattr(llm_client, "embed", failing_embed)
    with caplog.at_level("DEBUG"):
        with pytest.raises(UpstreamUnavailable):
            asyncio.run(rank_module.rank(secret_concern, books, n=1))

    assert secret_concern not in caplog.text


def test_clean_text_strips_escaped_html_tags_while_keeping_korean_titles():
    from app.features.recommendations._text import clean_text

    assert clean_text("&lt;b&gt;제목&lt;/b&gt;&lt;br/&gt;&lt;아몬드&gt;") == "제목 <아몬드>"


def test_rank_handles_non_positive_n_and_invalid_book_vectors(monkeypatch):
    books = [_make_book(0), _make_book(1), _make_book(2)]
    called = 0

    async def should_not_call(texts: list[str], **kwargs):
        nonlocal called
        called += 1
        return []

    monkeypatch.setattr(llm_client, "embed", should_not_call)
    assert asyncio.run(rank_module.rank("고민", books, n=0)) == []
    assert asyncio.run(rank_module.rank("고민", books, n=-1)) == []
    assert called == 0

    async def mixed_invalid_embed(texts: list[str], **kwargs):
        return [
            [1.0, 0.0],
            [float("nan"), 0.0],  # book 0: NaN
            [1.0, 0.0, 0.0],  # book 1: 차원 불일치
            [0.6, 0.8],  # book 2: 정상
        ]

    monkeypatch.setattr(llm_client, "embed", mixed_invalid_embed)
    picks = asyncio.run(rank_module.rank("고민", books, n=3))
    assert picks[0].book.isbn13 == books[2].isbn13
    assert picks[0].score == pytest.approx(0.6)
    assert picks[1].score == -1.0
    assert picks[2].score == -1.0

    async def all_invalid_embed(texts: list[str], **kwargs):
        return [
            [1.0, 0.0],
            [0.0, 0.0],
            [float("inf"), 1.0],
            [1.0],
        ]

    monkeypatch.setattr(llm_client, "embed", all_invalid_embed)
    with pytest.raises(UpstreamUnavailable) as exc_info:
        asyncio.run(rank_module.rank("고민", books, n=3))
    assert exc_info.value.source == "embedding"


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
    captured_texts: list[str] = []

    async def fake_embed(texts: list[str], **kwargs):
        captured_texts.extend(texts)
        return [[1.0, 0.0], [0.9, 0.1]]

    monkeypatch.setattr(llm_client, "embed", fake_embed)

    picks = asyncio.run(rank_module.rank(raw_concern, books, n=1))
    assert len(picks) == 1
    assert captured_texts[0] == expected


@pytest.mark.parametrize("empty_concern", ["", "   \n\t "])
def test_rank_raises_value_error_on_empty_concern(monkeypatch, empty_concern):
    books = [_make_book(0)]
    called = 0

    async def should_not_call(texts: list[str], **kwargs):
        nonlocal called
        called += 1
        return []

    monkeypatch.setattr(llm_client, "embed", should_not_call)

    with pytest.raises(ValueError, match="concern must not be empty"):
        asyncio.run(rank_module.rank(empty_concern, books, n=1))
    assert called == 0
