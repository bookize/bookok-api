"""추천 도서의 근거: 예스24 키즈 분류 후보를 찾아 LLM에 주고, 답의 태그에서 후보만 골라낸다.

- 검색어는 질문에서 '추천해줘·책·아이' 같은 말을 뺀 것이다(키즈 Edge `chat`과 같은 규칙)
- 후보는 키즈 분류(어린이·유아·초등·청소년)이고 표지가 있는 책만, 최대 10권이다
- 답의 마지막 줄 `[RECOMMENDED_BOOKS: ISBN, ...]`에서 후보에 있는 ISBN만 책으로 내린다. 후보에
  없는 ISBN이나 제목은 버린다(지어낸 책을 책 정보로 보내지 않는다). 태그는 답에서 지운다
- 예스24 장애면 후보 없이 답한다(이때 AI는 책 이름을 말하지 않는다)
- 예스24 데이터는 저장하지 않는다
"""

import asyncio
import re
from collections.abc import Sequence

from app.core.errors import UpstreamUnavailable
from app.integrations.yes24 import catalog
from app.integrations.yes24.catalog import Yes24Book
from app.integrations.yes24.categories import is_kids_category
from app.integrations.yes24.display import UNKNOWN_AUTHOR, clean_author, display_title, to_rating

from .schemas import KidsRecommendedBook

SEARCH_PAGE_SIZE = 20
MAX_CANDIDATES = 10
MAX_BOOKS = 3
DEFAULT_QUERY = "어린이 베스트셀러"

_PUNCT = re.compile(r"[?.,!~]")
_FILLER = re.compile(
    r"추천해줘|추천해주세요|추천|알려줘|알려주세요|알고싶어|있을까|도서|책|아이|어린이|유아"
)
_SPACES = re.compile(r"\s+")
_TAG = re.compile(r"\[RECOMMENDED_BOOKS:\s*([^\]]*)\]")
_ISBN = re.compile(r"\d{13}")


def search_query(message: str) -> str:
    keyword = _SPACES.sub(" ", _FILLER.sub(" ", _PUNCT.sub(" ", message))).strip()
    if len(keyword) >= 2:
        return keyword[:50]
    return message[:30].strip() or DEFAULT_QUERY


async def _search(query: str) -> list[Yes24Book]:
    try:
        return (await catalog.search(query, 1, SEARCH_PAGE_SIZE)).items
    except UpstreamUnavailable:
        return []


async def find_candidates(queries: Sequence[str]) -> list[Yes24Book]:
    """검색어 순서대로 키즈 분류·표지 있는 책을 모은다(ISBN 중복 제거, 최대 10권)."""
    results = await asyncio.gather(*(_search(q) for q in queries))
    picked: dict[str, Yes24Book] = {}
    for book in (b for items in results for b in items):
        if len(picked) >= MAX_CANDIDATES:
            break
        if book.isbn13 not in picked and book.cover and is_kids_category(book.source_category):
            picked[book.isbn13] = book
    return list(picked.values())


def render_candidates(candidates: Sequence[Yes24Book]) -> str:
    if not candidates:
        return "[후보 도서 목록]\n(찾은 책이 없습니다. 이번 답에서는 책 이름을 말하지 마세요.)"
    lines = [
        f"- [{b.isbn13}] {display_title(b.title)} / {clean_author(b.author)} / {b.publisher or '-'}"
        for b in candidates
    ]
    return "[후보 도서 목록]\n" + "\n".join(lines)


def to_book(book: Yes24Book) -> KidsRecommendedBook:
    author = clean_author(book.author)
    return KidsRecommendedBook(
        isbn13=book.isbn13,
        title=display_title(book.title),
        author=None if author == UNKNOWN_AUTHOR else author,
        publisher=book.publisher or None,
        cover_url=book.cover or None,
        rating=to_rating(book.star_score),
        buy_url=book.link or None,
    )


def split_reply(
    content: str, candidates: Sequence[Yes24Book]
) -> tuple[str, list[KidsRecommendedBook]]:
    """(태그를 지운 답, 태그에서 고른 후보 책 최대 3권)."""
    by_isbn = {b.isbn13: b for b in candidates}
    books: list[KidsRecommendedBook] = []
    for match in _TAG.finditer(content):
        for isbn in _ISBN.findall(match.group(1)):
            if isbn in by_isbn and all(b.isbn13 != isbn for b in books) and len(books) < MAX_BOOKS:
                books.append(to_book(by_isbn[isbn]))
    return _TAG.sub("", content).strip(), books
