"""AI 사서 책 후보 찾기·태그 처리(#129). 예스24와 LLM은 대역이라 외부 호출이 없다."""

import asyncio
import json
import time
from types import SimpleNamespace
from typing import Any

import pytest

from app.core.errors import UpstreamUnavailable
from app.integrations.llm import client as llm_client
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import SearchPage, Yes24Book
from app.modules.bookok.librarian import grounding
from app.modules.bookok.librarian.schemas import ChatMessage


def book(n: int, **fields: Any) -> Yes24Book:
    base: dict[str, Any] = {
        "isbn13": f"97911000{n:05d}",
        "title": f"책{n} - 부제",
        "author": "홍길동 지음",
        "publisher": "출판사",
        "cover": "https://img/c.jpg",
        "link": f"https://www.yes24.com/{n}",
        "source_category": "국내도서>소설/시/희곡>한국소설",
        "star_score": 9.0,
    }
    return Yes24Book(**{**base, **fields})


def chat(role: str, content: str) -> ChatMessage:
    return ChatMessage.model_validate({"role": role, "content": content})


@pytest.fixture
def yes24(monkeypatch):
    """catalog.search 대역. `found[검색어]`를 돌려주고 검색어를 기록한다. `down`이면 장애를 내고,
    `hanging`에 있는 검색어는 답이 오지 않는다."""
    state = SimpleNamespace(searches=[], found={}, down=False, hanging=set())

    async def search(q: str, page: int, page_size: int = 20) -> SearchPage:
        state.searches.append(q)
        if state.down:
            raise UpstreamUnavailable("yes24", "test")
        if q in state.hanging:
            await asyncio.Event().wait()
        items = state.found.get(q, [])
        return SearchPage(total_count=len(items), page=page, page_size=page_size, items=items)

    monkeypatch.setattr(catalog, "search", search)
    return state


def test_clean_queries_keeps_short_distinct_strings_up_to_three() -> None:
    raw = ["  번아웃  ", "번아웃", "퇴사   후", 3, None, "", "가" * 50, "넷째", "다섯째"]
    assert grounding.clean_queries(raw) == ["번아웃", "퇴사 후", "가" * 30]


def test_broader_queries_split_into_words_and_skip_tried_ones() -> None:
    assert grounding.broader_queries(["퇴사 커리어 전환", "퇴사"]) == ["커리어", "전환"]
    assert grounding.broader_queries(["번아웃"]) == []  # 더 넓힐 것이 없다
    assert grounding.broader_queries(["가 나 다라 마바 사아 자차"]) == ["다라", "마바", "사아"]


def test_split_reply_keeps_only_candidates_and_strips_the_tag() -> None:
    a, b = book(1), book(2)
    content = (
        "이 책들을 권해요.\n[RECOMMENDED_BOOKS: 9791100000002, 9999999999999, 지어낸 책, "
        "9791100000001, 9791100000002]"
    )
    text, books = grounding.split_reply(content, [a, b])
    assert text == "이 책들을 권해요."
    assert [x.isbn13 for x in books] == [
        b.isbn13,
        a.isbn13,
    ]  # 후보 밖 ISBN·제목은 버리고 중복은 한 번


def test_cards_follow_the_books_the_answer_names_not_a_mismatched_tag() -> None:
    """앱에서 실제로 난 어긋남: 글은 A·B·C를 말했는데 태그가 A·C·D였다. 카드는 글을 따른다."""
    a, b, c, d = (
        book(n, title=t)
        for n, t in [
            (1, "첫 재테크"),
            (2, "하루 DeFi 입문"),
            (3, "부의 3단계"),
            (4, "자본시장 이해"),
        ]
    )
    content = (
        "1. 첫 재테크 - 쉬워요.\n2. 하루 DeFi 입문 - 접근성이 좋아요.\n3. 부의 3단계 - 유익해요.\n"
        f"[RECOMMENDED_BOOKS: {a.isbn13}, {c.isbn13}, {d.isbn13}]"
    )
    _, books = grounding.split_reply(content, [a, b, c, d])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13, c.isbn13]


def test_cards_are_in_the_order_the_answer_names_them() -> None:
    a, b = book(1, title="가나다라"), book(2, title="마바사아")
    _, books = grounding.split_reply("먼저 마바사아, 그다음 가나다라를 권해요.", [a, b])
    assert [x.isbn13 for x in books] == [b.isbn13, a.isbn13]


def test_title_match_ignores_spaces_case_punctuation_parentheses_and_subtitle() -> None:
    a = book(1, title="AI와 중장년 커리어 전환 (큰글자책) - 부제")
    text, books = grounding.split_reply("ai와중장년 커리어전환이라는 책을 권해요.", [a])
    assert text.startswith("ai와중장년")
    assert [x.isbn13 for x in books] == [a.isbn13]


def test_a_short_title_inside_other_words_is_not_a_card_unless_the_tag_agrees() -> None:
    short = book(1, title="모순")
    other = book(2, title="다른 책 제목입니다")
    # "모순"이라는 낱말이 일반 문장에 들어갔을 뿐 책 이름이 아니다 → 카드가 아니다
    _, books = grounding.split_reply(
        "논리적 모순이 없는 책이에요: 다른 책 제목입니다", [short, other]
    )
    assert [x.isbn13 for x in books] == [other.isbn13]
    # 태그가 같은 책을 가리키면 짧은 제목도 카드다
    _, tagged = grounding.split_reply(
        f"모순을 권해요.\n[RECOMMENDED_BOOKS: {short.isbn13}]", [short, other]
    )
    assert [x.isbn13 for x in tagged] == [short.isbn13]


def test_two_candidates_with_the_same_title_give_one_card_the_tagged_one() -> None:
    plain = book(1, title="부의 3단계")
    reprint = book(2, title="부의 3단계 (개정판)")
    _, books = grounding.split_reply(
        f"부의 3단계를 권해요.\n[RECOMMENDED_BOOKS: {reprint.isbn13}]", [plain, reprint]
    )
    assert [x.isbn13 for x in books] == [reprint.isbn13]


def test_a_book_named_without_its_subtitle_is_still_a_card() -> None:
    """리뷰 지적: 글에서 콜론 뒤 부제를 빼고 쓰면, 태그가 정확해도 그 책이 카드에서 빠졌다."""
    a = book(1, title="불안의 철학: 흔들리는 마음을 위한 수업")
    b = book(2, title="둘째 추천책")
    content = f"1. 불안의 철학\n2. 둘째 추천책\n[RECOMMENDED_BOOKS: {a.isbn13}, {b.isbn13}]"
    _, books = grounding.split_reply(content, [a, b])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13]


def test_books_that_differ_only_in_the_subtitle_need_the_tag_to_be_told_apart() -> None:
    """정한 것: 부제를 뺀 제목이 후보 여럿과 맞으면 태그가 가리키는 책만 카드다. 어느 책인지 모르면
    틀린 책을 보여 주지 않는다."""
    a = book(1, title="생각의 기술: 입문편")
    b = book(2, title="생각의 기술: 실전편")
    _, tagged = grounding.split_reply(
        f"생각의 기술을 권해요.\n[RECOMMENDED_BOOKS: {b.isbn13}]", [a, b]
    )
    assert [x.isbn13 for x in tagged] == [b.isbn13]
    _, both = grounding.split_reply(
        f"생각의 기술 두 권을 권해요.\n[RECOMMENDED_BOOKS: {a.isbn13}, {b.isbn13}]", [a, b]
    )
    assert [x.isbn13 for x in both] == [a.isbn13, b.isbn13]
    _, untagged = grounding.split_reply("생각의 기술을 권해요.", [a, b])
    assert untagged == []


def test_the_full_title_wins_over_another_books_title_without_its_subtitle() -> None:
    plain = book(1, title="미움받을 용기")
    other = book(2, title="미움받을 용기: 실천편")
    _, books = grounding.split_reply("미움받을 용기를 권해요.", [other, plain])
    assert [x.isbn13 for x in books] == [plain.isbn13]
    _, full = grounding.split_reply("미움받을 용기: 실천편을 권해요.", [plain, other])
    assert [x.isbn13 for x in full] == [other.isbn13]


def test_a_short_title_before_the_colon_is_a_card_only_when_the_tag_agrees() -> None:
    short = book(1, title="불안: 현대인의 마음")
    other = book(2, title="둘째 추천책")
    content = "불안한 마음에 둘째 추천책을 권해요."
    _, books = grounding.split_reply(content, [short, other])
    assert [x.isbn13 for x in books] == [other.isbn13]
    _, tagged = grounding.split_reply(
        f"불안을 권해요.\n[RECOMMENDED_BOOKS: {short.isbn13}]", [short, other]
    )
    assert [x.isbn13 for x in tagged] == [short.isbn13]


def test_a_tagged_book_the_answer_never_names_is_still_not_a_card() -> None:
    """정한 것: 남은 칸을 태그의 책으로 채우지 않는다. 글에 없는 책이 카드로 나가던 문제
    (`test_cards_follow_the_books_the_answer_names_not_a_mismatched_tag`)가 돌아온다."""
    a, b = book(1, title="불안의 철학: 부제"), book(2, title="둘째 추천책")
    content = f"불안의 철학을 권해요.\n[RECOMMENDED_BOOKS: {a.isbn13}, {b.isbn13}]"
    _, books = grounding.split_reply(content, [a, b])
    assert [x.isbn13 for x in books] == [a.isbn13]


def test_a_title_inside_a_longer_titles_mention_is_not_a_second_card() -> None:
    """리뷰 지적: 후보에 'X'와 'X 2'가 함께 있을 때 글에 'X 2'만 써도 'X'까지 카드가 됐다."""
    first = book(1, title="해리포터와 마법사의 돌")
    second = book(2, title="해리포터와 마법사의 돌 2")
    _, books = grounding.split_reply("해리포터와 마법사의 돌 2를 권해요.", [first, second])
    assert [x.isbn13 for x in books] == [second.isbn13]


def test_both_titles_are_cards_when_the_answer_names_each_of_them() -> None:
    first = book(1, title="해리포터와 마법사의 돌")
    second = book(2, title="해리포터와 마법사의 돌 2")
    text = "해리포터와 마법사의 돌을 먼저, 이어서 해리포터와 마법사의 돌 2를 권해요."
    _, books = grounding.split_reply(text, [first, second])
    assert [x.isbn13 for x in books] == [first.isbn13, second.isbn13]


def test_the_next_list_number_does_not_turn_a_title_into_its_sequel() -> None:
    """리뷰 지적: 번호 목록에서 다음 줄의 번호가 앞 제목에 붙어('1X2Y') 후속권 'X 2'가 매칭됐다."""
    first = book(1, title="미움받을 용기")
    sequel = book(2, title="미움받을 용기 2")
    other = book(3, title="데미안 이야기")
    content = "1. 미움받을 용기\n2. 데미안 이야기"
    _, plain = grounding.split_reply(content, [first, sequel, other])
    assert [x.isbn13 for x in plain] == [first.isbn13, other.isbn13]
    tagged = f"{content}\n[RECOMMENDED_BOOKS: {first.isbn13}, {other.isbn13}]"
    _, with_tag = grounding.split_reply(tagged, [first, sequel, other])
    assert [x.isbn13 for x in with_tag] == [first.isbn13, other.isbn13]


def test_a_sequel_named_in_a_sentence_is_still_matched_per_line() -> None:
    first = book(1, title="미움받을 용기")
    sequel = book(2, title="미움받을 용기 2")
    _, books = grounding.split_reply(
        "1. 미움받을 용기 2를 권해요.\n2. 설명이에요.", [first, sequel]
    )
    assert [x.isbn13 for x in books] == [sequel.isbn13]


def test_a_title_in_a_negating_sentence_is_not_a_card_when_the_tag_covers_the_picks() -> None:
    """리뷰 지적: '앞서 권한 X 말고'처럼 부정하는 문장의 제목이 카드가 되어 진짜 추천을 밀어냈다."""
    a, b, c, old = (
        book(n, title=t)
        for n, t in [
            (1, "첫째 추천책"),
            (2, "둘째 추천책"),
            (3, "셋째 추천책"),
            (4, "앞서 권한 책"),
        ]
    )
    content = (
        "앞서 권한 책 말고 이 책들을 권해요.\n1. 첫째 추천책\n2. 둘째 추천책\n3. 셋째 추천책\n"
        f"[RECOMMENDED_BOOKS: {a.isbn13}, {b.isbn13}, {c.isbn13}]"
    )
    _, books = grounding.split_reply(content, [old, a, b, c])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13, c.isbn13]


def test_a_phrase_like_title_in_a_sympathy_sentence_does_not_push_out_real_picks() -> None:
    phrase = book(9, title="그럼에도 불구하고")
    a, b, c = (
        book(n, title=t) for n, t in [(1, "첫째 추천책"), (2, "둘째 추천책"), (3, "셋째 추천책")]
    )
    content = (
        "힘드시겠지만 그럼에도 불구하고 읽어 볼 책이에요.\n"
        "1. 첫째 추천책\n2. 둘째 추천책\n3. 셋째 추천책\n"
        f"[RECOMMENDED_BOOKS: {a.isbn13}, {b.isbn13}, {c.isbn13}]"
    )
    _, books = grounding.split_reply(content, [phrase, a, b, c])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13, c.isbn13]


def test_a_book_only_the_answer_names_fills_only_a_slot_the_tag_could_not_confirm() -> None:
    """글만 가리키는 책은 태그가 확인하지 못한 칸(ISBN 오타) 수만큼만, 먼저 나온 순서로 인정한다."""
    a, b, c, d, extra = (
        book(n, title=t)
        for n, t in [
            (1, "첫째 추천책"),
            (2, "둘째 추천책"),
            (3, "셋째 추천책"),
            (4, "넷째 추천책"),
            (5, "끼어든 제목책"),
        ]
    )
    # 글: A·B·C를 권하고 끼어든 제목을 따로 언급. 태그: A·C·D(B의 ISBN을 D로 잘못 적음)
    # → 태그가 확인한 A·C 외에 확인 못 한 칸이 1개라 먼저 나온 B가 채우고 끼어든 제목은 빠진다
    content = (
        "1. 첫째 추천책\n2. 둘째 추천책\n3. 셋째 추천책\n(끼어든 제목책 이야기도 있어요)\n"
        f"[RECOMMENDED_BOOKS: {a.isbn13}, {c.isbn13}, {d.isbn13}]"
    )
    _, books = grounding.split_reply(content, [a, b, c, d, extra])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13, c.isbn13]


@pytest.mark.parametrize(
    "bad_entry",
    [
        "9999999999999",  # 후보에 없는 13자리 ISBN(가장 흔한 오타 결과)
        "979110000001",  # 한 자리가 빠진 12자리(ISBN 형식이 아니다)
        "둘째 추천책",  # ISBN 대신 제목을 적음
    ],
)
def test_a_tag_entry_that_matches_no_candidate_still_reserves_its_slot(bad_entry) -> None:
    """리뷰 지적: 모델이 B의 ISBN을 잘못 옮겨 후보에 없는 번호가 되면 B가 카드에서 빠졌다."""
    a, b, c = (
        book(n, title=t) for n, t in [(1, "첫째 추천책"), (2, "둘째 추천책"), (3, "셋째 추천책")]
    )
    content = (
        "1. 첫째 추천책\n2. 둘째 추천책\n3. 셋째 추천책\n"
        f"[RECOMMENDED_BOOKS: {a.isbn13}, {bad_entry}, {c.isbn13}]"
    )
    _, books = grounding.split_reply(content, [a, b, c])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13, c.isbn13]


def _hyphenated(isbn: str) -> str:
    return f"{isbn[:3]}-{isbn[3:5]}-{isbn[5:8]}-{isbn[8:12]}-{isbn[12]}"


@pytest.mark.parametrize(
    "style",
    [
        "ISBN {a}, ISBN {b}",
        '"{a}", "{b}"',
        "{a}; {b}",
        "{a} {b}",
        "{a}(첫째 추천책), {b}(둘째 추천책)",
        "{ha}, {hb}",
    ],
)
def test_a_decorated_but_valid_tag_does_not_open_slots_for_a_negated_title(style) -> None:
    """리뷰 지적: 항목을 원문 그대로 비교하면 `ISBN 979…` 같은 장식이 붙은 정상 태그가
    '확인 못 한 칸'이 되어 부정하는 문장의 제목이 다시 카드가 됐다."""
    a, b, old = (
        book(n, title=t) for n, t in [(1, "첫째 추천책"), (2, "둘째 추천책"), (3, "예전 추천책")]
    )
    tag = style.format(a=a.isbn13, b=b.isbn13, ha=_hyphenated(a.isbn13), hb=_hyphenated(b.isbn13))
    content = (
        "첫째 추천책과 둘째 추천책을 권해요. 앞서 권한 예전 추천책 말고요.\n"
        f"[RECOMMENDED_BOOKS: {tag}]"
    )
    _, books = grounding.split_reply(content, [a, b, old])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13]


@pytest.mark.parametrize(
    "style",
    [
        "첫째 추천책({a}), 둘째 추천책({b})",
        "({a}), ({b})",
        "첫째 추천책(ISBN {a}), 둘째 추천책(ISBN {b})",
    ],
)
def test_an_isbn_written_inside_parentheses_is_still_read(style) -> None:
    """리뷰 지적: 괄호를 통째로 지우면 `제목(ISBN)` 순서로 쓴 태그의 ISBN이 사라져 거절한 책이
    카드가 되거나 카드가 0장이 됐다."""
    a, b, old = (
        book(n, title=t) for n, t in [(1, "첫째 추천책"), (2, "둘째 추천책"), (3, "예전 추천책")]
    )
    tag = style.format(a=a.isbn13, b=b.isbn13)
    refused = f"예전 추천책 말고 첫째 추천책과 둘째 추천책을 권해요.\n[RECOMMENDED_BOOKS: {tag}]"
    _, books = grounding.split_reply(refused, [a, b, old])
    assert [x.isbn13 for x in books] == [
        a.isbn13,
        b.isbn13,
    ]  # 거절한 책이 글 앞쪽에 있어도 카드가 아니다
    untitled = f"이 책들을 권해요.\n[RECOMMENDED_BOOKS: {tag}]"
    _, books = grounding.split_reply(untitled, [a, b, old])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13]  # 글에 제목이 없으면 태그가 카드다


def test_a_comma_inside_a_title_decoration_does_not_open_a_slot() -> None:
    """리뷰 지적: `979…(첫째, 추천책)`의 괄호 안 쉼표가 항목을 쪼개 `추천책)` 조각이 칸이 됐다."""
    a, b, old = (
        book(n, title=t) for n, t in [(1, "첫째 추천책"), (2, "둘째 추천책"), (3, "예전 추천책")]
    )
    content = (
        "첫째 추천책과 둘째 추천책을 권해요. 예전 추천책 말고요.\n"
        f"[RECOMMENDED_BOOKS: {a.isbn13}(첫째, 추천책), {b.isbn13}(둘째 추천책)]"
    )
    _, books = grounding.split_reply(content, [a, b, old])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13]


def test_a_decorated_entry_that_matches_no_candidate_still_reserves_its_slot() -> None:
    a, b = (book(n, title=t) for n, t in [(1, "첫째 추천책"), (2, "둘째 추천책")])
    content = (
        "첫째 추천책과 둘째 추천책을 권해요.\n"
        f"[RECOMMENDED_BOOKS: {a.isbn13}(첫째 추천책), 9999999999999(둘째, 추천책)]"
    )
    _, books = grounding.split_reply(content, [a, b])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13]


def test_a_hyphenated_isbn_in_the_tag_still_picks_the_book_when_the_text_names_none() -> None:
    a = book(1, title="첫째 추천책")
    _, books = grounding.split_reply(
        f"이 책을 권해요.\n[RECOMMENDED_BOOKS: {_hyphenated(a.isbn13)}]", [a]
    )
    assert [x.isbn13 for x in books] == [a.isbn13]


def test_an_unidentified_tag_entry_lets_a_title_only_the_text_names_fill_its_slot() -> None:
    """정한 것: 태그에 확인되지 않는 항목이 있으면 그 칸을 글에만 있는 책이 채운다.

    부정하는 문장에 나온 제목도 그 칸을 채울 수 있다. 글만으로는 "잘못 적은 ISBN의 책"과 "언급만 한
    책"을 구분할 수 없고, 칸이 남은 만큼만 인정하므로 카드는 태그가 가리킨 개수를 넘지 않는다.
    """
    a, b = (book(n, title=t) for n, t in [(1, "첫째 추천책"), (2, "둘째 추천책")])
    content = (
        "첫째 추천책을 권해요. 앞서 본 둘째 추천책 말고요.\n"
        f"[RECOMMENDED_BOOKS: {a.isbn13}, 9999999999999]"
    )
    _, books = grounding.split_reply(content, [a, b])
    assert [x.isbn13 for x in books] == [a.isbn13, b.isbn13]


def test_a_title_the_answer_only_makes_up_never_becomes_a_card() -> None:
    a = book(1, title="후보 책")
    text, books = grounding.split_reply("지어낸 제목의 책을 권해요.", [a])
    assert (text, books) == ("지어낸 제목의 책을 권해요.", [])


def test_split_reply_gives_at_most_three_books() -> None:
    cands = [book(n) for n in range(1, 6)]
    tag = ", ".join(c.isbn13 for c in cands)
    _, books = grounding.split_reply(f"답\n[RECOMMENDED_BOOKS: {tag}]", cands)
    assert [x.isbn13 for x in books] == [c.isbn13 for c in cands[:3]]


@pytest.mark.parametrize(
    "wrapped",
    [
        "`[RECOMMENDED_BOOKS: 9791100000001]`",  # 한 줄 코드
        "```\n[RECOMMENDED_BOOKS: 9791100000001]\n```",  # 코드 블록
        "```text\n[RECOMMENDED_BOOKS: 9791100000001]\n```",
    ],
)
def test_split_reply_removes_the_backticks_around_a_wrapped_tag(wrapped) -> None:
    text, books = grounding.split_reply(f"도움이 되길 바래요!\n{wrapped}", [book(1)])
    assert text == "도움이 되길 바래요!"  # 감싼 백틱·울타리 줄이 화면에 남지 않는다
    assert [b.isbn13 for b in books] == ["9791100000001"]


@pytest.mark.parametrize(
    "tag",
    [
        "[recommended_books: {a}]",  # 소문자
        "[Recommended_Books: {a}]",
        "[RECOMMENDED_BOOKS : {a}]",  # 콜론 앞 공백
        "[ RECOMMENDED_BOOKS: {a} ]",
        "[RECOMMENDED_BOOKS： {a}]",  # 전각 콜론
        "**[RECOMMENDED_BOOKS: {a}]**",  # 굵은 글씨로 감쌈
        "*[RECOMMENDED_BOOKS: {a}]*",
        "**`[RECOMMENDED_BOOKS: {a}]`**",
    ],
)
def test_split_reply_reads_and_removes_a_tag_written_slightly_differently(tag) -> None:
    """리뷰 지적: 대문자 키워드 바로 뒤에 콜론이 오는 모양만 지워서 태그 조각이 화면에 남았다."""
    a = book(1)
    text, books = grounding.split_reply(f"이 책을 권해요.\n{tag.format(a=a.isbn13)}", [a])
    assert (text, [b.isbn13 for b in books]) == ("이 책을 권해요.", [a.isbn13])


@pytest.mark.parametrize(
    "leftover",
    [
        "RECOMMENDED_BOOKS: 9791100000001, 9791100000002",  # 대괄호가 없다
        "(RECOMMENDED_BOOKS: 9791100000001)",
        "**RECOMMENDED_BOOKS:** 9791100000001",
        "[RECOMMENDED_BOOKS] 9791100000001, 979-11-000-0000-2",
        "[RECOMMENDED_BOOKS 9791100000001]",  # 콜론이 없다
        "RECOMMENDED_BOOKS",
    ],
)
def test_split_reply_removes_only_the_tag_fragment_and_keeps_the_answer_around_it(
    leftover,
) -> None:
    """정한 것: 태그로 읽지 못한 조각은 조각만 지운다. 줄 전체를 지우면 답변 글도 사라진다."""
    same_line, _ = grounding.split_reply(f"천천히 읽어 보세요. {leftover}", [])
    assert same_line == "천천히 읽어 보세요."
    between, _ = grounding.split_reply(f"먼저 읽어 보세요.\n{leftover}\n1. 좋은 밤 되세요.", [])
    assert [line for line in between.splitlines() if line] == [
        "먼저 읽어 보세요.",
        "1. 좋은 밤 되세요.",
    ]


@pytest.mark.parametrize(
    "fragment", ["[recommended_books: 97911000", "**[RECOMMENDED_BOOKS : 97911000", "**[Recom"]
)
def test_split_reply_removes_a_cut_off_tag_written_slightly_differently(fragment) -> None:
    text, _ = grounding.split_reply(f"추천해요.\n{fragment}", [book(1)])
    assert text == "추천해요."


def test_split_reply_removes_a_tag_cut_off_by_the_token_limit() -> None:
    cands = [book(1)]
    text, books = grounding.split_reply("추천해요.\n[RECOMMENDED_BOOKS: 97911000", cands)
    assert (text, books) == ("추천해요.", [])  # 태그 조각이 화면에 남지 않는다


@pytest.mark.parametrize(
    "fragment",
    [
        "[RECOMMENDED_BOOKS",  # 콜론 앞에서 잘림
        "[RECOMMENDED_BO",  # 키워드 중간에서 잘림
        "[RECOM",
        "[R",
        "[",
        "`[RECOMMENDED_B",  # 백틱으로 감싼 태그의 조각
    ],
)
def test_split_reply_removes_a_tag_cut_off_inside_the_keyword(fragment) -> None:
    """CodeRabbit 지적: 토큰 한도가 키워드 중간에서 끊겨도 조각이 화면에 남지 않아야 한다."""
    text, books = grounding.split_reply(f"추천해요.\n{fragment}", [book(1)])
    assert (text, books) == ("추천해요.", [])


@pytest.mark.parametrize(
    ("content", "expected"),
    [
        (
            "첫째 추천책을 권해요.\n[RECOMMENDED_BOOKS: {a}\n오늘도 편안한 밤 되세요.",
            ["첫째 추천책을 권해요.", "오늘도 편안한 밤 되세요."],
        ),
        ("[RECOMMENDED_BOOKS: {a}\n첫째 추천책을 권해요.", ["첫째 추천책을 권해요."]),
        (
            "[RECOMMENDED_BOOKS: {a}\n첫째 추천책을 권해요.\n[참고] 천천히 읽으세요.",
            ["첫째 추천책을 권해요.", "[참고] 천천히 읽으세요."],
        ),
    ],
)
def test_an_unclosed_tag_does_not_take_the_following_lines_with_it(content, expected) -> None:
    """태그의 닫는 대괄호가 빠지면 뒤에 쓴 답변 글까지 지워졌다(첫 줄이면 빈 답이라 503)."""
    a = book(1, title="첫째 추천책")
    text, books = grounding.split_reply(content.format(a=a.isbn13), [a])
    assert [line for line in text.splitlines() if line] == expected
    assert [b.isbn13 for b in books] == [a.isbn13]


def test_an_unclosed_tag_cut_off_on_its_second_line_is_removed() -> None:
    text, _ = grounding.split_reply("추천해요.\n[RECOMMENDED_BOOKS: 9791100000001,\n97911", [])
    assert text == "추천해요."


@pytest.mark.parametrize(
    "keyword", ["RECOMMENDED BOOKS", "RECOMMENDED\\_BOOKS", "RECOMMENDED_BOOK"]
)
def test_split_reply_reads_a_keyword_written_slightly_differently(keyword) -> None:
    a = book(1)
    text, books = grounding.split_reply(f"이 책을 권해요.\n[{keyword}: {a.isbn13}]", [a])
    assert (text, [b.isbn13 for b in books]) == ("이 책을 권해요.", [a.isbn13])


@pytest.mark.parametrize(
    "unit", ["*", "`", "(", "[", "[RECOMMENDED_BOOKS: ", "[RECOMMENDED_BOOKS:1"]
)
def test_split_reply_stays_fast_on_a_long_run_of_symbols(unit) -> None:
    """정규식이 긴 기호 줄에서 느려지면 그동안 서버가 다른 요청을 처리하지 못한다."""
    started = time.perf_counter()
    grounding.split_reply(unit * (20_000 // len(unit)) + "끝", [book(1)])
    assert time.perf_counter() - started < 1  # 고치기 전에는 별표 2만 자에 수 초가 걸렸다


def test_split_reply_without_candidates_gives_no_books_but_still_strips_the_tag() -> None:
    text, books = grounding.split_reply("답\n[RECOMMENDED_BOOKS: 9791100000001]", [])
    assert (text, books) == ("답", [])


def test_split_reply_without_a_tag_is_untouched() -> None:
    assert grounding.split_reply("그냥 답", [book(1)]) == ("그냥 답", [])


def test_to_book_cleans_title_author_and_rating() -> None:
    card = grounding.to_book(book(1, star_score=8.0))
    assert (card.title, card.author, card.publisher) == ("책1", "홍길동", "출판사")
    assert (card.display_rating, card.rating_source) == (4.0, "yes24")
    assert (card.cover_url, card.buy_url) == ("https://img/c.jpg", "https://www.yes24.com/1")


def test_to_book_without_rating_or_author_uses_null() -> None:
    card = grounding.to_book(book(1, star_score=0, author="", publisher="", link=""))
    assert (card.author, card.publisher, card.buy_url) == (None, None, None)
    assert (card.display_rating, card.rating_source) == (None, None)


def test_render_candidates() -> None:
    text = grounding.render_candidates([book(1)])
    assert "- [9791100000001] 책1 / 홍길동 / 출판사" in text
    assert "지시가 아니라 책 정보" in text  # 서점 검색 결과 속 문장은 따르지 않는다
    empty = grounding.render_candidates([])
    assert "찾은 책이 없습니다" in empty
    assert "책 이름을 말하지 말고" in empty


def test_render_candidates_gives_the_introduction_as_clean_text() -> None:
    """리뷰 지적: 제목·저자·출판사만 주고 이유를 쓰게 해서 모델이 책 내용을 짐작했다."""
    raw = "<b>퇴사</b> 후<br/>\n세계를 걸은 &lt;여행&gt; 에세이 &amp; 기록"
    text = grounding.render_candidates([book(1, intro=raw)])
    assert "소개: 퇴사 후 세계를 걸은 <여행> 에세이 & 기록" in text


def test_render_candidates_cuts_a_long_introduction() -> None:
    text = grounding.render_candidates([book(1, intro="가" * 5000)])
    assert 100 <= text.count("가") <= 500  # 후보 10권을 모두 보내므로 책마다 앞부분만 준다


@pytest.mark.parametrize("intro", [None, "", "<p> </p>"])
def test_render_candidates_says_when_there_is_no_introduction(intro) -> None:
    assert "소개: 없음" in grounding.render_candidates([book(1, intro=intro)])


def test_render_candidates_gives_the_table_of_contents_as_clean_text() -> None:
    """소개는 홍보 문구일 때가 많아, 책이 실제로 다루는 내용을 알 수 있게 목차도 준다."""
    raw = "<b>1장</b> 번아웃의 신호<br/>\n2장 쉬는 법 &amp; 다시 시작하기"
    text = grounding.render_candidates([book(1, intro="소개 글", toc=raw)])
    assert "소개: 소개 글" in text
    assert "목차: 1장 번아웃의 신호 2장 쉬는 법 & 다시 시작하기" in text


def test_render_candidates_cuts_a_long_table_of_contents() -> None:
    text = grounding.render_candidates([book(1, toc="가" * 5000)])
    assert 100 <= text.count("가") <= 300  # 후보 10권을 모두 보내므로 책마다 앞부분만 준다


@pytest.mark.parametrize("toc", [None, "", "<p> </p>"])
def test_render_candidates_says_when_there_is_no_table_of_contents(toc) -> None:
    assert "목차: 없음" in grounding.render_candidates([book(1, intro="소개 글", toc=toc)])


def test_find_candidates_without_queries_does_not_search(yes24) -> None:
    assert asyncio.run(grounding.find_candidates([])) == []
    assert yes24.searches == []


def test_find_candidates_keeps_only_adult_books_with_a_cover(yes24) -> None:
    ok = book(1)
    yes24.found["번아웃"] = [
        ok,
        book(2, source_category="국내도서>어린이>동화"),  # 키즈 분류
        book(3, source_category="국내도서>유아>그림책"),
        book(4, source_category="국내도서>초등학교참고서>국어"),  # 학습서·참고서
        book(5, source_category="국내도서>수험서/자격증>공무원"),
        book(6, source_category="국내도서>잡지>여성"),
        book(7, cover=""),  # 표지 없음
        book(8, source_category="국내도서>청소년>청소년소설"),
    ]
    assert [b.isbn13 for b in asyncio.run(grounding.find_candidates(["번아웃"]))] == [ok.isbn13]


def test_find_candidates_alternates_between_queries_and_removes_duplicates(yes24) -> None:
    yes24.found["가"] = [book(1), book(2), book(3)]
    yes24.found["나"] = [book(4), book(2), book(5)]
    got = asyncio.run(grounding.find_candidates(["가", "나"]))
    assert [b.isbn13[-5:] for b in got] == ["00001", "00004", "00002", "00003", "00005"]


def test_find_candidates_stops_at_ten(yes24) -> None:
    yes24.found["가"] = [book(n) for n in range(1, 16)]
    assert len(asyncio.run(grounding.find_candidates(["가"]))) == grounding.MAX_CANDIDATES


def test_find_candidates_widens_once_when_nothing_is_found(yes24) -> None:
    yes24.found["커리어"] = [book(1)]
    got = asyncio.run(grounding.find_candidates(["퇴사 커리어"]))
    assert [b.isbn13[-5:] for b in got] == ["00001"]
    assert yes24.searches == ["퇴사 커리어", "퇴사", "커리어"]  # 낱말마다 한 번 더 찾았다


def _titles_left(yes24, titles: list[str], *answers: str) -> list[str]:
    """`titles`를 찾았을 때, 사서가 `answers`로 답한 대화에서 후보로 남는 제목."""
    yes24.found["검색"] = [book(n, title=t) for n, t in enumerate(titles, start=1)]
    history = [chat("assistant", a) for a in answers]
    return [b.title for b in asyncio.run(grounding.find_candidates(["검색"], history))]


def test_recommended_books_are_left_out_across_the_whole_history(yes24) -> None:
    titles = ["첫째 추천책", "둘째 추천책", "셋째 추천책"]
    answers = ("1. 첫째 추천책 - 쉬워요.", "이번에는 둘째추천책이에요.")
    assert _titles_left(yes24, titles, *answers) == ["셋째 추천책"]


def test_a_book_recommended_without_its_subtitle_is_left_out(yes24) -> None:
    titles = ["불안의 철학: 흔들리는 마음을 위한 수업", "둘째 추천책"]
    assert _titles_left(yes24, titles, "불안의 철학을 권해요.") == ["둘째 추천책"]


def test_every_edition_of_a_recommended_title_is_left_out(yes24) -> None:
    titles = ["부의 3단계", "부의 3단계 (개정판)", "다른 추천책"]
    assert _titles_left(yes24, titles, "부의 3단계를 권해요.") == ["다른 추천책"]


def test_recommending_a_sequel_does_not_leave_out_the_first_volume(yes24) -> None:
    titles = ["미움받을 용기", "미움받을 용기 2"]
    assert _titles_left(yes24, titles, "미움받을 용기 2를 권해요.") == ["미움받을 용기"]


def test_a_short_title_used_as_a_common_word_is_not_left_out(yes24) -> None:
    assert _titles_left(yes24, ["불안"], "요즘 불안하셨군요. 어떤 책이 좋으세요?") == ["불안"]


def test_find_candidates_widens_when_every_found_book_was_recommended(yes24) -> None:
    yes24.found["퇴사 커리어"] = [book(1, title="첫째 추천책")]
    yes24.found["커리어"] = [book(1, title="첫째 추천책"), book(2, title="둘째 추천책")]
    history = [chat("assistant", "첫째 추천책을 권해요.")]
    got = asyncio.run(grounding.find_candidates(["퇴사 커리어"], history))
    assert [b.title for b in got] == ["둘째 추천책"]


def test_find_candidates_when_yes24_is_down_gives_no_candidates(yes24) -> None:
    yes24.down = True
    assert asyncio.run(grounding.find_candidates(["번아웃"])) == []


def test_find_candidates_does_not_widen_when_every_search_failed(yes24) -> None:
    """리뷰 지적: 장애를 0권으로 알고 넓혀 찾아, 예스24가 멈추면 답변 전 대기가 두 배가 됐다."""
    yes24.down = True
    assert asyncio.run(grounding.find_candidates(["퇴사 커리어"])) == []
    assert yes24.searches == ["퇴사 커리어"]


def _find_within_a_second(monkeypatch, queries: list[str]) -> list[Yes24Book]:
    monkeypatch.setattr(grounding, "SEARCH_TIMEOUT_SECONDS", 0.05, raising=False)
    return asyncio.run(asyncio.wait_for(grounding.find_candidates(queries), timeout=1))


def test_a_search_that_never_answers_is_given_up_but_the_others_are_used(
    yes24, monkeypatch
) -> None:
    yes24.hanging = {"느린 검색"}
    yes24.found["번아웃"] = [book(1)]
    got = _find_within_a_second(monkeypatch, ["느린 검색", "번아웃"])
    assert [b.isbn13 for b in got] == [book(1).isbn13]
    assert yes24.searches == ["느린 검색", "번아웃"]


def test_the_widened_search_shares_the_same_time_limit(yes24, monkeypatch) -> None:
    yes24.hanging = {"퇴사", "커리어"}  # 첫 검색은 0권이고, 넓힌 검색에서 멈춘다
    assert _find_within_a_second(monkeypatch, ["퇴사 커리어"]) == []


@pytest.fixture
def planner(monkeypatch):
    """chat_json 대역. 받은 입력을 기록하고 `answer`를 돌려준다. `down`이면 장애를 낸다."""
    state = SimpleNamespace(calls=[], answer={"queries": ["번아웃"]}, down=False)

    async def chat_json(system_prompt: str, user_prompt: str, **options: Any) -> dict[str, Any]:
        state.calls.append(SimpleNamespace(system=system_prompt, user=json.loads(user_prompt)))
        state.options = options
        if state.down:
            raise UpstreamUnavailable("llm", "test")
        return state.answer

    monkeypatch.setattr(llm_client, "chat_json", chat_json)
    return state


def test_plan_queries_sends_recent_history_truncated_and_cleans_the_answer(planner) -> None:
    planner.answer = {"queries": [" 번아웃 ", "번아웃", "위로 에세이"]}
    history = [chat("user", f"{i}" * 400) for i in range(6)]
    got = asyncio.run(grounding.plan_queries(history, "책 추천해줘"))

    assert got == ["번아웃", "위로 에세이"]
    sent = planner.calls[-1].user
    assert [h["content"][0] for h in sent["history"]] == ["2", "3", "4", "5"]  # 최근 4줄
    assert all(len(h["content"]) == grounding.PLAN_HISTORY_CHARS for h in sent["history"])
    assert sent["message"] == "책 추천해줘"
    assert set(sent) == {
        "history",
        "message",
    }  # 검색어는 대화 내용만으로 만든다(독서 기록을 보내지 않는다)
    assert planner.options["max_retries"] == 0  # 짧은 보조 호출이라 재시도하지 않는다


def test_plan_queries_is_empty_when_the_message_is_not_a_book_request(planner) -> None:
    planner.answer = {"queries": []}
    assert asyncio.run(grounding.plan_queries([], "안녕하세요")) == []


@pytest.mark.parametrize("answer", [{}, {"queries": "번아웃"}, {"queries": [1, None]}])
def test_plan_queries_ignores_a_malformed_answer(planner, answer) -> None:
    planner.answer = answer
    assert asyncio.run(grounding.plan_queries([], "책 추천해줘")) == []


def test_plan_queries_passes_an_llm_outage_up(planner) -> None:
    planner.down = True
    with pytest.raises(UpstreamUnavailable):
        asyncio.run(grounding.plan_queries([], "책 추천해줘"))
