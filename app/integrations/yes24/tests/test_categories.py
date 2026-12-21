"""예스24 분류 → 표준 카테고리 매핑. Hono `books.test.ts`의 사례에 실측 표기(`-` 구분)를 더했다."""

import pytest

from app.core.categories import CATEGORY_CODES
from app.integrations.yes24.categories import is_kids_category, map_category

CASES = [
    # 문서의 경로 표기(>)
    ("국내도서>소설/시/희곡>한국소설", "NOVEL"),
    ("국내도서>소설/시/희곡>시", "POEM_ESSAY"),
    ("국내도서>에세이>명사에세이", "POEM_ESSAY"),
    ("국내도서>경제 경영>마케팅/세일즈", "ECON_BIZ"),
    ("국내도서>자기계발>성공/처세", "SELF_DEV"),
    ("국내도서>컴퓨터/모바일>프로그래밍 언어", "IT"),
    ("국내도서>역사>한국사", "HISTORY"),
    ("국내도서>어린이>동화/명작/고전", "CHILD_YA"),
    ("국내도서>만화>드라마 웹툰", "COMICS"),
    ("국내도서>건강 취미>요리", "TRAVEL_HOBBY"),
    ("국내도서>종교/역학>불교", "RELIGION"),
    ("", "ETC"),
    ("국내도서>알 수 없는 분류", "ETC"),
    # 실측한 goodsSortNm(- 구분)
    ("국내도서-소설/시/희곡", "NOVEL"),
    ("국내도서-인문", "HUMANITIES"),
    ("국내도서-에세이", "POEM_ESSAY"),
    ("국내도서-어린이", "CHILD_YA"),
    ("국내도서-수험서 자격증", "ETC"),
]


@pytest.mark.parametrize(("source", "expected"), CASES)
def test_map_category(source: str, expected: str) -> None:
    assert map_category(source) == expected


def test_none_is_etc() -> None:
    assert map_category(None) == "ETC"


def test_every_rule_returns_a_standard_code() -> None:
    assert {code for _, code in CASES} <= CATEGORY_CODES


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("국내도서-어린이", True),
        ("국내도서>유아>그림책", True),
        ("국내도서>어린이>초등학습", True),
        ("국내도서-청소년", True),
        ("국내도서-소설/시/희곡", False),
        ("국내도서>외국어>학습", False),  # CHILD_YA와 달리 '학습'만으로는 키즈가 아니다
        ("", False),
        (None, False),
    ],
)
def test_is_kids_category(source: str | None, expected: bool) -> None:
    assert is_kids_category(source) is expected
