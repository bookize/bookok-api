"""북콕 표준 카테고리 15개. 순서가 화면 노출 순서다.

여러 기능(카테고리 목록·도서·독서 기록·통계)과 예스24 분류 매핑이 같은 코드표를 쓰므로
features가 아니라 core에 둔다(기능끼리 import 금지). DB 테이블(#47)은 외래키용 사본이다.
"""

from typing import NamedTuple


class Category(NamedTuple):
    code: str
    name: str


CATEGORIES: tuple[Category, ...] = (
    Category("NOVEL", "소설"),
    Category("POEM_ESSAY", "시·에세이"),
    Category("HUMANITIES", "인문"),
    Category("SOCIETY", "사회·정치"),
    Category("ECON_BIZ", "경제·경영"),
    Category("SELF_DEV", "자기계발"),
    Category("SCIENCE", "과학"),
    Category("HISTORY", "역사"),
    Category("ART", "예술·대중문화"),
    Category("IT", "IT·컴퓨터"),
    Category("TRAVEL_HOBBY", "여행·취미·건강"),
    Category("RELIGION", "종교"),
    Category("COMICS", "만화"),
    Category("CHILD_YA", "어린이·청소년"),
    Category("ETC", "기타"),
)

CATEGORY_CODES: frozenset[str] = frozenset(c.code for c in CATEGORIES)
CATEGORY_NAMES: dict[str, str] = {c.code: c.name for c in CATEGORIES}
DEFAULT_CATEGORY = "ETC"
