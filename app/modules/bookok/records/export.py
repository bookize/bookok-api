"""독서 기록 CSV(`GET /api/v1/reading-records/export`). DB·예스24와 무관한 순수 함수.

엑셀이 UTF-8로 읽도록 BOM을 붙인다. 엑셀은 `=`, `+` 등으로 시작하는 셀을 수식으로 실행하므로
앞에 `'`를 붙인다(CSV 수식 인젝션). 제목·저자·출판사·후기처럼 밖에서 들어온 글이 대상이다.
"""

import csv
import io
from collections.abc import Iterable

from app.core.categories import CATEGORY_NAMES

from .schemas import RecordItem

FILENAME = "bookok-reading-records.csv"
HEADER = ("읽은날짜", "제목", "저자", "출판사", "ISBN13", "카테고리", "평점", "후기")
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _cell(value: str | None) -> str:
    text = value or ""
    return f"'{text}" if text.startswith(_FORMULA_PREFIXES) else text


def to_csv(items: Iterable[RecordItem]) -> bytes:
    out = io.StringIO()
    writer = csv.writer(out)
    writer.writerow(HEADER)
    for item in items:
        writer.writerow(
            _cell(value)
            for value in (
                item.read_date.isoformat(),
                item.book.title,
                ", ".join(item.book.authors),
                item.book.publisher,
                item.book.isbn13,
                CATEGORY_NAMES.get(item.category, item.category),
                f"{item.rating:.1f}",
                item.review,
            )
        )
    return out.getvalue().encode("utf-8-sig")
