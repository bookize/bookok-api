"""평가 케이스별 후보 풀 나누기.

추천은 이제 고민만 받지만, 오프라인 평가 세트(cases.json)는 예전처럼 분량 구간으로 픽스처 30권 중
후보 풀을 나눠 순위·이유를 비교한다(케이스·기대 ISBN을 그대로 쓰기 위해). 연령은 라벨로만 쓴다.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from app.modules.web.recommendations.schemas import Book

AGE_GROUPS = ("8", "14", "20", "30", "40", "50", "60")

# 분량 구간(경계 포함). "any"는 쪽수와 상관없이 모두 통과한다.
_PAGE_BOUNDS: dict[str, tuple[int, int | None]] = {
    "0-200": (0, 200),
    "201-350": (201, 350),
    "351+": (351, None),
}


def filter_pages(books: list[Book], page_range: str) -> list[Book]:
    """구간 밖의 책을 뺀다. 쪽수가 없으면 page_range가 "any"일 때만 남긴다."""
    if page_range == "any":
        return list(books)
    if page_range not in _PAGE_BOUNDS:
        raise ValueError(f"unknown page_range: {page_range}")
    low, high = _PAGE_BOUNDS[page_range]
    return [
        b
        for b in books
        if b.pages is not None and b.pages >= low and (high is None or b.pages <= high)
    ]
