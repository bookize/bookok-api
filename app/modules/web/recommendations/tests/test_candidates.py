"""후보 찾기: 고민 → 검색어(LLM), 예스24 검색 결과 번갈아 담기·중복·학습서 제외·부분 실패."""

import asyncio

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client
from app.integrations.yes24 import catalog as yes24
from app.integrations.yes24.catalog import SearchPage, Yes24Book
from app.modules.web.recommendations import candidates


def item(isbn_tail: int, **kw) -> Yes24Book:
    base = {
        "isbn13": f"979110000{isbn_tail:04d}",
        "title": f"책{isbn_tail}",
        "author": f"저자{isbn_tail}",
        "publisher": "출판사",
        "cover": "https://image.yes24.com/x.jpg",
        "link": "https://www.yes24.com/product/goods/1",
        "source_category": "국내도서 > 인문",
        "pages": 200,
        "intro": "소개",
        "toc": "목차",
    }
    base.update(kw)
    return Yes24Book.model_validate(base)


@pytest.fixture
def search(monkeypatch):
    """검색어 → 결과(또는 예외)를 정하고, 호출한 검색어를 기록한다."""
    calls: list[tuple[str, int]] = []

    def install(by_query: dict[str, list[Yes24Book] | BaseException]):
        async def fake_search(q, page, page_size=10):
            calls.append((q, page_size))
            res = by_query[q]
            if isinstance(res, BaseException):
                raise res
            return SearchPage(total_count=len(res), page=page, page_size=page_size, items=res)

        monkeypatch.setattr(yes24, "search", fake_search)
        return calls

    return install


@pytest.fixture
def llm(monkeypatch):
    def install(result: dict | BaseException):
        seen: dict = {}

        async def fake_chat_json(system_prompt, user_prompt, **kw):
            seen.update(system=system_prompt, user=user_prompt, **kw)
            if isinstance(result, BaseException):
                raise result
            return result

        monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)
        return seen

    return install


# ---- 검색어 ----


def test_search_queries_cleans_and_limits(llm):
    seen = llm({"queries": ["  이직  준비 ", "이직 준비", "", 3, "용기", "커리어 전환", "넷째"]})

    queries = asyncio.run(candidates.search_queries("이직을 고민 중인데 용기가 나지 않아요"))

    assert queries == ["이직 준비", "용기", "커리어 전환"]
    # 고민은 데이터로만 넘기고, 스키마 강제·재시도 없음
    assert '"concern": "이직을 고민 중인데 용기가 나지 않아요"' in seen["user"]
    assert seen["json_schema"]["required"] == ["queries"]
    assert seen["max_retries"] == 0


def test_search_queries_truncates_long_query(llm):
    llm({"queries": ["가" * 100]})
    assert asyncio.run(candidates.search_queries("고민")) == ["가" * candidates.QUERY_MAX_CHARS]


@pytest.mark.parametrize("result", [{"queries": []}, {"queries": "문자열"}, {}])
def test_search_queries_empty_is_upstream_error(llm, result):
    llm(result)
    with pytest.raises(UpstreamUnavailable) as exc:
        asyncio.run(candidates.search_queries("고민"))
    assert exc.value.source == "llm"


def test_search_queries_propagates_llm_failure(llm):
    llm(UpstreamUnavailable("llm", "timeout"))
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(candidates.search_queries("고민"))


@pytest.mark.parametrize(
    ("concern", "expected"),
    [
        # 조사를 떼고, 서술어 꼴("중인데"·"나지"·"않아요")과 불용어("고민")는 뺀다
        ("이직을 고민 중인데 용기가 나지 않아요", ["이직", "용기"]),
        ("요즘 집중력이 떨어져서 집중력이 필요해요 a", ["집중력"]),
        ("아이가 학교에서 친구 관계로 힘들어해요", ["아이", "학교", "친구"]),
        # 끝 글자가 조사와 같은 명사는 빼거나 자르지 않는다
        ("대학 진로 선택이 어려워요", ["대학", "진로", "선택"]),
        ("완벽주의 때문에 힘들어요", ["완벽주의"]),
        ("회의 결과가 걱정돼요", ["회의", "결과", "걱정"]),
        ("고양이가 아파서 걱정돼요", ["고양이", "걱정"]),
        ("짝사랑이 힘들어요", ["짝사랑"]),
        ("가을이 되면 우울해요", ["가을", "우울"]),
        ("전문가가 되고 싶어요", ["전문가"]),
        # 'X하다'는 어미를 떼 명사로, 한 글자 명사+조사("잠을")는 뺀다
        ("불안해서 잠을 못 자요", ["불안"]),
        (
            "첫 직장에서 상사와 동료 눈치를 너무 많이 봐서 거절하는 게 어렵고",
            ["직장", "상사", "동료"],
        ),
    ],
)
def test_fallback_queries_content_words(concern, expected):
    assert candidates.fallback_queries(concern) == expected


def test_fallback_queries_strips_doeda_ending_like_hada():
    # "걱정되면"은 "불안하면"처럼 어미만 떼고 명사를 남긴다. 단독 "되면"은 서술어 꼴로 빠진다.
    # ("잠이"는 "아이"·"나이"와 구별할 수 없어 남는다)
    assert candidates.fallback_queries("진로가 걱정되면 잠이 안 와요")[:2] == ["진로", "걱정"]
    assert candidates.fallback_queries("불안하면 잠이 안 와요")[0] == "불안"


def test_fallback_queries_keeps_raw_words_when_nothing_left():
    assert candidates.fallback_queries("고민 너무 많아요") == ["많아요", "고민", "너무"]


def test_fallback_queries_without_words_uses_text():
    assert candidates.fallback_queries("?!") == ["?!"]
    assert candidates.fallback_queries("   ") == []


def test_broader_queries_splits_words_then_concern_words():
    tried = ["커리어 전환", "불안 심리", "퇴사"]
    concern = "이직을 고민 중인데 용기가 나지 않아요"
    assert candidates.broader_queries(tried, concern) == ["커리어", "전환", "불안"]
    # 이미 검색한 낱말은 다시 쓰지 않는다
    assert candidates.broader_queries(["퇴사", "이직"], concern) == ["용기"]
    assert candidates.broader_queries(["이직", "용기"], concern) == []


# ---- 예스24 후보 ----


def test_fetch_candidates_interleaves_queries(search):
    calls = search({"a": [item(1), item(2), item(3)], "b": [item(11), item(12)]})

    books, partial = asyncio.run(candidates.fetch_candidates(["a", "b"]))

    assert [b.isbn13[-2:] for b in books] == ["01", "11", "02", "12", "03"]
    assert partial is False
    assert calls == [("a", candidates.PER_QUERY), ("b", candidates.PER_QUERY)]
    first = books[0]
    assert (first.title, first.cover_url, first.buy_url, first.pages, first.intro) == (
        "책1",
        "https://image.yes24.com/x.jpg",
        "https://www.yes24.com/product/goods/1",
        200,
        "소개",
    )


def test_fetch_candidates_caps_at_k(search):
    search({"a": [item(i) for i in range(1, 16)], "b": [item(i) for i in range(21, 36)]})
    books, _ = asyncio.run(candidates.fetch_candidates(["a", "b"], k=4))
    assert [b.isbn13[-2:] for b in books] == ["01", "21", "02", "22"]


def test_fetch_candidates_dedupes_isbn_and_title_author(search):
    search(
        {
            "a": [item(1), item(2, title="같은 책!", author="홍길동")],
            "b": [item(1), item(3, title="같은  책", author="홍길동"), item(4)],
        }
    )
    books, _ = asyncio.run(candidates.fetch_candidates(["a", "b"]))
    assert [b.isbn13[-2:] for b in books] == ["01", "02", "04"]


def test_fetch_candidates_excludes_study_and_magazines(search):
    search(
        {
            "a": [
                item(1, source_category="국내도서-중고등학습서-고등학교"),
                item(2, source_category="국내도서 > 초등참고서"),
                item(3, source_category="국내도서 > 잡지"),
                item(4, source_category="국내도서 > 어린이"),
                item(5),
            ]
        }
    )
    books, _ = asyncio.run(candidates.fetch_candidates(["a"]))
    # 어린이 책은 분야 필터가 아니므로 남긴다(육아·가족 고민)
    assert [b.isbn13[-2:] for b in books] == ["04", "05"]


def test_fetch_candidates_partial_failure(search):
    search({"a": UpstreamUnavailable("yes24", "HTTP 500"), "b": [item(1)]})
    books, partial = asyncio.run(candidates.fetch_candidates(["a", "b"]))
    assert [b.isbn13[-2:] for b in books] == ["01"]
    assert partial is True


def test_fetch_candidates_all_failed(search):
    search({"a": UpstreamUnavailable("yes24", "x"), "b": UpstreamUnavailable("yes24", "y")})
    with pytest.raises(UpstreamUnavailable) as exc:
        asyncio.run(candidates.fetch_candidates(["a", "b"]))
    assert exc.value.source == "yes24"


def test_fetch_candidates_reraises_bugs(search):
    search({"a": ValueError("boom"), "b": [item(1)]})
    with pytest.raises(ValueError, match="boom"):
        asyncio.run(candidates.fetch_candidates(["a", "b"]))


def test_fetch_candidates_no_queries_or_no_results(search):
    search({"a": []})
    assert asyncio.run(candidates.fetch_candidates([])) == ([], False)
    assert asyncio.run(candidates.fetch_candidates(["a"])) == ([], False)


def test_fetch_candidates_untitled_books_dedupe_by_isbn_only(search):
    search({"a": [item(1, title="", author=""), item(2, title="!!", author=""), item(1)]})
    books, _ = asyncio.run(candidates.fetch_candidates(["a"]))
    assert [b.isbn13 for b in books] == [item(1).isbn13, item(2).isbn13]
