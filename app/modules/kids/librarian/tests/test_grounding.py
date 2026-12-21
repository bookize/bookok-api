"""후보 검색어·태그 처리·나이 계산(외부 호출 없음)."""

from datetime import date

import pytest

from app.integrations.yes24.catalog import Yes24Book
from app.modules.kids.librarian import grounding, service
from app.modules.kids.profile import child_age

A = Yes24Book(isbn13="9791100000301", title="공룡 대탐험 - 부제", author="홍길동 글", cover="c")
B = Yes24Book(isbn13="9791100000302", title="둘째 책", cover="c")


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("공룡 책 추천해줘!", "공룡"),
        ("7살 아이가 좋아할 우주 도서 알려주세요?", "7살 가 좋아할 우주"),
        ("책", "책"),
        ("추천", "추천"),
        ("", "어린이 베스트셀러"),
    ],
)
def test_search_query(message, expected):
    assert grounding.search_query(message) == expected


def test_split_reply_keeps_only_candidates_and_strips_tag():
    content = (
        "이 책을 추천해요.\n[RECOMMENDED_BOOKS: 9791100000302, 9999999999999, 지어낸 책, "
        "9791100000301, 9791100000302]"
    )
    text, books = grounding.split_reply(content, [A, B])
    assert text == "이 책을 추천해요."
    assert [b.isbn13 for b in books] == [B.isbn13, A.isbn13]
    assert (books[1].title, books[1].author) == ("공룡 대탐험", "홍길동")


def test_split_reply_without_tag():
    assert grounding.split_reply("그냥 답", [A]) == ("그냥 답", [])


def test_render_candidates():
    assert "[9791100000301] 공룡 대탐험 / 홍길동" in grounding.render_candidates([A])
    assert "책 이름을 말하지 마세요" in grounding.render_candidates([])


@pytest.mark.parametrize(
    ("birthdate", "group", "expected"),
    [
        (date(2019, 12, 21), None, 7),
        (date(2019, 12, 22), None, 6),  # 생일 전
        (None, "초등고학년", 11),
        (None, None, None),
    ],
)
def test_child_age(birthdate, group, expected):
    assert child_age(birthdate, group, date(2026, 12, 21)) == expected


def test_age_query():
    assert service.age_query(5) == "유아 인기 그림책"
    assert service.age_query(None) == "초등 저학년 추천 동화"
    assert service.age_query(11) == "초등 고학년 추천 도서"
