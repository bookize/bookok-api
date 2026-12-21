"""예스24 도서를 화면에 보여줄 때의 정리 규칙. 성인·키즈 도서 검색과 독서 기록이 같은 규칙을 쓴다.

제목·저자는 키즈 서비스와 같은 규칙이다(저자는 첫 번째 사람의 이름만, 역할 접미어 제거).
"""

import math
import re

UNKNOWN_AUTHOR = "저자 미상"
NO_TITLE = "제목 없음"

_ROLE_SUFFIX = re.compile(r"\s+(원저|글그림|글|그림|저|지음|지은이|옮김|역)$")
_PARENTHESES = re.compile(r"\(.*?\)")


def clean_author(author: str) -> str:
    """'홍길동 지음 / 김철수 옮김' → '홍길동'. 비어 있으면 '저자 미상'."""
    if not author:
        return UNKNOWN_AUTHOR
    first = _PARENTHESES.sub("", author.split("/")[0].split(",")[0]).strip()
    previous = None
    while previous != first:
        previous = first
        first = _ROLE_SUFFIX.sub("", first).strip()
    return first or author


def display_title(title: str) -> str:
    """'제목 - 부제'에서 제목만. 비어 있으면 '제목 없음'."""
    return title.split(" - ")[0].strip() or title or NO_TITLE


def isbn10_to_13(isbn10: str) -> str:
    core = "978" + isbn10[:9]
    total = sum(int(d) * (1 if i % 2 == 0 else 3) for i, d in enumerate(core))
    return core + str((10 - total % 10) % 10)


def to_rating(star_score: float | None) -> float | None:
    """예스24 starScore(0~10, 0이면 평점 없음) → 0.5 단위 5점 만점."""
    if star_score is None or not star_score > 0:
        return None
    return min(5.0, max(0.5, math.floor(star_score + 0.5) / 2))


def pub_date(value: str) -> str:
    """YYYYMMDD → YYYY-MM-DD. 다른 모양은 그대로."""
    return f"{value[:4]}-{value[4:6]}-{value[6:]}" if re.fullmatch(r"\d{8}", value) else value
