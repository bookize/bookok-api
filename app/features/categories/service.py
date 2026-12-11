"""표준 카테고리 목록. 15개는 코드 상수가 기준이고, DB 테이블(#47)은 외래키용 사본이다."""

from .schemas import CategoriesResponse, Category, CategoryItem

# 순서가 화면 노출 순서다. DB 시드(sort_order 1~15)도 이 순서를 따른다.
CATEGORIES: tuple[Category, ...] = (
    Category(code="NOVEL", name="소설"),
    Category(code="POEM_ESSAY", name="시·에세이"),
    Category(code="HUMANITIES", name="인문"),
    Category(code="SOCIETY", name="사회·정치"),
    Category(code="ECON_BIZ", name="경제·경영"),
    Category(code="SELF_DEV", name="자기계발"),
    Category(code="SCIENCE", name="과학"),
    Category(code="HISTORY", name="역사"),
    Category(code="ART", name="예술·대중문화"),
    Category(code="IT", name="IT·컴퓨터"),
    Category(code="TRAVEL_HOBBY", name="여행·취미·건강"),
    Category(code="RELIGION", name="종교"),
    Category(code="COMICS", name="만화"),
    Category(code="CHILD_YA", name="어린이·청소년"),
    Category(code="ETC", name="기타"),
)

CATEGORY_CODES: frozenset[str] = frozenset(c.code for c in CATEGORIES)


def list_categories() -> CategoriesResponse:
    return CategoriesResponse(items=[CategoryItem(code=c.code, name=c.name) for c in CATEGORIES])
