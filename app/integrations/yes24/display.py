"""예스24 도서를 화면에 보여줄 때의 제목·저자 정리. 도서 검색과 독서 기록이 같은 규칙을 쓴다.

키즈 서비스와 같은 규칙이다(저자는 첫 번째 사람의 이름만, 역할 접미어 제거).
"""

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
